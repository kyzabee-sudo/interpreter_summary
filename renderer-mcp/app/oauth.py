"""Self-contained OAuth 2.1 authorization server for ChatGPT custom MCP connectors.

Stateless by design (Cloud Run scales to zero): client_ids, auth codes, access and refresh tokens are all HMAC-signed blobs / HS256 JWTs
derived from OAUTH_SIGNING_KEY. The human gate is the access key (MCP_AUTH_TOKEN) typed into the /authorize page.
Every OAuth token also carries a fingerprint of MCP_AUTH_TOKEN, so rotating that key revokes every issued token.

Endpoints: /.well-known/oauth-protected-resource[/mcp], /.well-known/oauth-authorization-server[/mcp], /.well-known/openid-configuration,
POST /register (DCR), GET+POST /authorize, POST /token. Also accepts the ChatGPT CIMD client_id (https://chatgpt.com/oauth/.../client.json).
"""
import asyncio, base64, collections, hashlib, hmac, html, json, logging, re, secrets, time, uuid
from urllib.parse import parse_qsl, urlencode, urlparse
import httpx, jwt
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from .config import Config

log = logging.getLogger("renderer-mcp.oauth")
SCOPE = "renderer"
ACCESS_TTL = 3600
REFRESH_TTL = 90 * 86400
CODE_TTL = 300
ALLOWED_REDIRECT_HOSTS = {"chatgpt.com", "chat.openai.com"}
CIMD_RE = re.compile(r"^https://chatgpt\.com/oauth/(?:[A-Za-z0-9_-]{1,128}/)?client\.json$")
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def redirect_allowed(uri: str) -> bool:
    try:
        u = urlparse(uri)
    except ValueError:
        return False
    if u.fragment or not u.hostname:
        return False
    if u.scheme == "https" and u.hostname in ALLOWED_REDIRECT_HOSTS and u.port in (None, 443) and not u.username:
        return True
    return u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1") and not u.username  # local tests / CLI clients


class OAuthServer:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.base = cfg.public_base_url
        self.issuer = self.base
        self.resource = self.base + "/mcp"
        self.audiences = {self.base, self.base + "/", self.resource}
        root = cfg.oauth_signing_key.encode()
        self.k_client = hmac.new(root, b"client", hashlib.sha256).digest()
        self.k_jwt = hmac.new(root, b"jwt", hashlib.sha256).digest()
        self.kv = hashlib.sha256(b"kv/" + cfg.auth_token.encode()).hexdigest()[:16]  # access-key fingerprint
        self.used = {}  # jti -> exp (single-use codes / rotated refresh tokens; best effort, per instance)
        self.fails = collections.defaultdict(collections.deque); self.all_fails = collections.deque()
        self.cimd_cache = {}

    # ---------- metadata ----------
    def prm(self) -> dict:
        return {"resource": self.resource, "authorization_servers": [self.issuer], "scopes_supported": [SCOPE, "offline_access"],
                "bearer_methods_supported": ["header"], "resource_name": "Interpreter Renderer"}

    def asm(self) -> dict:
        b = self.base
        return {"issuer": self.issuer, "authorization_endpoint": f"{b}/authorize", "token_endpoint": f"{b}/token",
                "registration_endpoint": f"{b}/register", "response_types_supported": ["code"], "response_modes_supported": ["query"],
                "grant_types_supported": ["authorization_code", "refresh_token"], "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none"], "scopes_supported": [SCOPE, "offline_access"],
                "client_id_metadata_document_supported": True, "authorization_response_iss_parameter_supported": True,
                "subject_types_supported": ["public"], "id_token_signing_alg_values_supported": ["HS256"]}

    # ---------- clients ----------
    def make_client_id(self, redirect_uris: list[str], name: str) -> str:
        body = _b64e(json.dumps({"r": redirect_uris, "n": name[:80], "t": int(time.time())}, separators=(",", ":")).encode())
        return "rmc_" + body + "." + _b64e(hmac.new(self.k_client, body.encode(), hashlib.sha256).digest()[:18])

    async def client(self, client_id: str) -> dict | None:
        """Returns {'id','name','redirect_uris'} or None."""
        if client_id.startswith("rmc_") and client_id.count(".") == 1:
            body, sig = client_id[4:].split(".")
            if not hmac.compare_digest(_b64e(hmac.new(self.k_client, body.encode(), hashlib.sha256).digest()[:18]), sig):
                return None
            try:
                d = json.loads(_b64d(body))
                return {"id": client_id, "name": d.get("n") or "client", "redirect_uris": [u for u in d["r"] if redirect_allowed(u)]}
            except Exception:
                return None
        if CIMD_RE.match(client_id):
            doc = await self._cimd(client_id)
            uris = [u for u in (doc or {}).get("redirect_uris", []) if redirect_allowed(u)] if doc else None
            return {"id": client_id, "name": (doc or {}).get("client_name") or "ChatGPT", "redirect_uris": uris}  # None = any allowed host
        return None

    async def _cimd(self, url: str) -> dict | None:
        hit = self.cimd_cache.get(url)
        if hit and hit[0] > time.time():
            return hit[1]
        doc = None
        try:
            async with httpx.AsyncClient(timeout=5, follow_redirects=False) as c:
                r = await c.get(url, headers={"Accept": "application/json"})
            if r.status_code == 200 and len(r.content) < 20000:
                d = r.json()
                if d.get("client_id") == url:
                    doc = d
        except Exception as e:
            log.warning("CIMD fetch failed for %s: %s", url, type(e).__name__)
        self.cimd_cache[url] = (time.time() + (3600 if doc else 60), doc)
        return doc

    @staticmethod
    def redirect_ok(client: dict, uri: str) -> bool:
        if not redirect_allowed(uri):
            return False
        return client["redirect_uris"] is None or uri in client["redirect_uris"]

    # ---------- tokens ----------
    def _sign(self, claims: dict) -> str:
        return jwt.encode(claims, self.k_jwt, algorithm="HS256")

    def _read(self, token: str, typ: str, verify_exp=True) -> dict | None:
        try:
            c = jwt.decode(token, self.k_jwt, algorithms=["HS256"], issuer=self.issuer, options={"verify_aud": False, "verify_exp": verify_exp,
                           "require": ["exp", "iss", "typ"]})
        except Exception:
            return None
        if c.get("typ") != typ or c.get("kv") != self.kv:
            return None
        return c

    def _single_use(self, jti: str, exp: int) -> bool:
        now = time.time()
        for k in [k for k, e in self.used.items() if e < now]:
            self.used.pop(k, None)
        if jti in self.used:
            return False
        self.used[jti] = exp; return True

    @staticmethod
    def _cid_hash(client_id: str) -> str:
        return hashlib.sha256(client_id.encode()).hexdigest()[:32]

    def issue(self, client_id: str, scope: str, aud: str) -> dict:
        now = int(time.time())
        at = self._sign({"typ": "at", "iss": self.issuer, "aud": aud, "sub": "owner", "cid": self._cid_hash(client_id), "scope": scope,
                         "iat": now, "exp": now + ACCESS_TTL, "jti": uuid.uuid4().hex, "kv": self.kv})
        rt = self._sign({"typ": "rt", "iss": self.issuer, "aud": aud, "cid": self._cid_hash(client_id), "scope": scope,
                         "iat": now, "exp": now + REFRESH_TTL, "jti": uuid.uuid4().hex, "kv": self.kv})
        return {"access_token": at, "token_type": "Bearer", "expires_in": ACCESS_TTL, "refresh_token": rt, "scope": scope}

    def access_ok(self, token: str) -> bool:
        c = self._read(token, "at")
        return bool(c and c.get("aud") in self.audiences and SCOPE in str(c.get("scope", "")).split())

    def _resource(self, value: str | None) -> str | None:
        """Requested resource -> audience, or None if it isn't us. Missing resource -> canonical."""
        if not value:
            return self.resource
        return value if value in self.audiences else None

    @staticmethod
    def _scope(requested: str | None) -> str:
        req = set((requested or "").split())
        return " ".join([SCOPE] + (["offline_access"] if "offline_access" in req else []))

    # ---------- brute-force guard ----------
    def _blocked(self, ip: str) -> bool:
        now = time.time()
        for q in (self.fails[ip], self.all_fails):
            while q and q[0] < now - 900:
                q.popleft()
        return len(self.fails[ip]) >= 10 or len(self.all_fails) >= 100

    def _fail(self, ip: str):
        now = time.time(); self.fails[ip].append(now); self.all_fails.append(now)

    # ---------- HTTP handlers ----------
    async def h_prm(self, _: Request) -> Response:
        return JSONResponse(self.prm())

    async def h_asm(self, _: Request) -> Response:
        return JSONResponse(self.asm())

    async def h_register(self, request: Request) -> Response:
        try:
            body = await request.json()
            assert isinstance(body, dict)
        except Exception:
            return JSONResponse({"error": "invalid_client_metadata", "error_description": "JSON body required"}, 400)
        uris = body.get("redirect_uris")
        if not isinstance(uris, list) or not uris or len(uris) > 5 or not all(isinstance(u, str) for u in uris):
            return JSONResponse({"error": "invalid_redirect_uri", "error_description": "redirect_uris required"}, 400)
        bad = [u for u in uris if not redirect_allowed(u)]
        if bad:
            return JSONResponse({"error": "invalid_redirect_uri", "error_description": "redirect_uris must be on https://chatgpt.com or https://chat.openai.com"}, 400)
        for g in body.get("grant_types") or []:
            if g not in ("authorization_code", "refresh_token"):
                return JSONResponse({"error": "invalid_client_metadata", "error_description": f"unsupported grant_type {g}"}, 400)
        name = str(body.get("client_name") or "client")
        cid = self.make_client_id(uris, name)
        return JSONResponse({"client_id": cid, "client_id_issued_at": int(time.time()), "client_name": name[:80], "redirect_uris": uris,
                             "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
                             "token_endpoint_auth_method": "none", "scope": f"{SCOPE} offline_access"}, 201, headers=NO_STORE)

    def _err_redirect(self, redirect_uri: str, state: str | None, error: str, desc: str) -> Response:
        q = {"error": error, "error_description": desc, "iss": self.issuer}
        if state is not None:
            q["state"] = state
        return RedirectResponse(redirect_uri + ("&" if "?" in redirect_uri else "?") + urlencode(q), 303)

    def _page(self, title: str, body: str, status=200) -> HTMLResponse:
        csp = ("default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; "
               "form-action 'self' https://chatgpt.com https://chat.openai.com http://localhost:* http://127.0.0.1:*")
        doc = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>{html.escape(title)}</title><style>
body{{font:16px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#f4f4f5;color:#18181b;margin:0;display:flex;min-height:100vh;align-items:center;justify-content:center}}
main{{background:#fff;max-width:420px;width:100%;margin:16px;padding:28px;border-radius:12px;box-shadow:0 1px 4px #0002}}
h1{{font-size:20px;margin:0 0 12px}} p{{margin:0 0 14px;color:#3f3f46}} .err{{color:#b91c1c}}
input[type=password]{{width:100%;box-sizing:border-box;padding:10px;font:inherit;border:1px solid #a1a1aa;border-radius:8px}}
button{{margin-top:14px;width:100%;padding:10px;font:inherit;border:0;border-radius:8px;background:#18181b;color:#fff;cursor:pointer}}
small{{color:#71717a}}</style></head><body><main>{body}</main></body></html>"""
        return HTMLResponse(doc, status, headers={"Content-Security-Policy": csp, "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer", **NO_STORE})

    async def _authz_params(self, p: dict):
        """Validate an authorization request. Returns (client, params, None) or (None, None, Response)."""
        title = "Interpreter Renderer: authorize ChatGPT"
        cid, ru = p.get("client_id", ""), p.get("redirect_uri", "")
        client = await self.client(cid) if cid else None
        if not client:
            return None, None, self._page(title, "<h1>Authorization error</h1><p class=err>Unknown client.</p>", 400)
        if not ru and client["redirect_uris"] and len(client["redirect_uris"]) == 1:
            ru = client["redirect_uris"][0]
        if not ru or not self.redirect_ok(client, ru):
            return None, None, self._page(title, "<h1>Authorization error</h1><p class=err>That redirect address is not allowed.</p>", 400)
        state = p.get("state")
        if p.get("response_type") != "code":
            return None, None, self._err_redirect(ru, state, "unsupported_response_type", "only response_type=code is supported")
        ch, m = p.get("code_challenge", ""), p.get("code_challenge_method", "")
        if m != "S256" or not re.fullmatch(r"[A-Za-z0-9_-]{43}", ch):
            return None, None, self._err_redirect(ru, state, "invalid_request", "PKCE with code_challenge_method=S256 is required")
        aud = self._resource(p.get("resource"))
        if not aud:
            return None, None, self._err_redirect(ru, state, "invalid_target", "unknown resource")
        return client, {"client_id": cid, "redirect_uri": ru, "state": state, "code_challenge": ch, "resource": aud,
                        "scope": self._scope(p.get("scope"))}, None

    def _form(self, client: dict, a: dict, error: str = "") -> HTMLResponse:
        hidden = "".join(f'<input type="hidden" name="{k}" value="{html.escape(v)}">' for k, v in
                         [("client_id", a["client_id"]), ("redirect_uri", a["redirect_uri"]), ("response_type", "code"),
                          ("code_challenge", a["code_challenge"]), ("code_challenge_method", "S256"), ("resource", a["resource"]),
                          ("scope", a["scope"])] + ([("state", a["state"])] if a["state"] is not None else []))
        host = urlparse(a["redirect_uri"]).hostname
        body = (f"<h1>Interpreter Renderer: authorize ChatGPT</h1>"
                f"<p><b>{html.escape(client['name'])}</b> wants to use the renderer tools. You'll be returned to <b>{html.escape(host or '')}</b>.</p>"
                + (f"<p class=err>{html.escape(error)}</p>" if error else "")
                + f'<form method="post" action="/authorize" autocomplete="off">{hidden}<label for=k>Access key</label>'
                  f'<input id=k type="password" name="access_key" required autofocus autocomplete="current-password">'
                  f"<button type=submit>Authorize</button></form><p><small>Only approve this if you started connecting ChatGPT just now.</small></p>")
        return self._page("Interpreter Renderer: authorize ChatGPT", body, 401 if error else 200)

    async def h_authorize(self, request: Request) -> Response:
        if request.method == "GET":
            client, a, err = await self._authz_params(dict(request.query_params))
            return err or self._form(client, a)
        raw = (await request.body())[:20000].decode("utf-8", "replace")
        p = dict(parse_qsl(raw, keep_blank_values=True))
        client, a, err = await self._authz_params(p)
        if err:
            return err
        ip = request.client.host if request.client else "?"
        if self._blocked(ip):
            await asyncio.sleep(2)
            return self._page("Interpreter Renderer: authorize ChatGPT", "<h1>Too many attempts</h1><p class=err>Try again in 15 minutes.</p>", 429)
        key = p.get("access_key", "").strip()
        if not (key and hmac.compare_digest(hashlib.sha256(key.encode()).digest(), hashlib.sha256(self.cfg.auth_token.encode()).digest())):
            self._fail(ip); log.warning("authorize: wrong access key from %s", ip)
            await asyncio.sleep(1.5)
            return self._form(client, a, "That access key is not right.")
        now = int(time.time())
        code = self._sign({"typ": "code", "iss": self.issuer, "cid": self._cid_hash(a["client_id"]), "ru": a["redirect_uri"],
                           "pkce": a["code_challenge"], "aud": a["resource"], "scope": a["scope"], "iat": now, "exp": now + CODE_TTL,
                           "jti": uuid.uuid4().hex, "kv": self.kv})
        q = {"code": code, "iss": self.issuer}
        if a["state"] is not None:
            q["state"] = a["state"]
        log.info("authorize: issued code for client %s", client["name"])
        ru = a["redirect_uri"]
        return RedirectResponse(ru + ("&" if "?" in ru else "?") + urlencode(q), 303, headers=NO_STORE)

    @staticmethod
    def _terr(error: str, desc: str, status=400) -> Response:
        return JSONResponse({"error": error, "error_description": desc}, status, headers=NO_STORE)

    async def h_token(self, request: Request) -> Response:
        raw = (await request.body())[:40000].decode("utf-8", "replace")
        p = dict(parse_qsl(raw, keep_blank_values=True))
        cid = p.get("client_id", "")
        ah = request.headers.get("authorization", "")
        if ah.lower().startswith("basic "):
            try:
                cid = base64.b64decode(ah[6:]).decode().split(":", 1)[0]
            except Exception:
                return self._terr("invalid_client", "bad basic auth", 401)
        if p.get("client_assertion") or p.get("client_secret"):
            return self._terr("invalid_client", "only token_endpoint_auth_method=none is supported", 401)
        client = await self.client(cid) if cid else None
        if not client:
            return self._terr("invalid_client", "unknown client_id", 401)
        gt = p.get("grant_type")
        if gt == "authorization_code":
            c = self._read(p.get("code", ""), "code")
            if not c:
                return self._terr("invalid_grant", "code invalid or expired")
            if c["cid"] != self._cid_hash(cid):
                return self._terr("invalid_grant", "code was issued to another client")
            if p.get("redirect_uri") and p["redirect_uri"] != c["ru"]:
                return self._terr("invalid_grant", "redirect_uri mismatch")
            v = p.get("code_verifier", "")
            if not re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", v) or not hmac.compare_digest(_b64e(hashlib.sha256(v.encode()).digest()), c["pkce"]):
                return self._terr("invalid_grant", "PKCE verification failed")
            if p.get("resource") and self._resource(p["resource"]) != c["aud"]:
                return self._terr("invalid_target", "resource does not match the authorization request")
            if not self._single_use(c["jti"], c["exp"]):
                return self._terr("invalid_grant", "code already used")
            return JSONResponse(self.issue(cid, c["scope"], c["aud"]), headers=NO_STORE)
        if gt == "refresh_token":
            c = self._read(p.get("refresh_token", ""), "rt")
            if not c or c["cid"] != self._cid_hash(cid):
                return self._terr("invalid_grant", "refresh token invalid or expired")
            aud = c["aud"]
            if p.get("resource"):
                aud = self._resource(p["resource"])
                if not aud:
                    return self._terr("invalid_target", "unknown resource")
            scope = c["scope"]
            if p.get("scope"):
                want = set(p["scope"].split()); have = set(scope.split())
                if not want <= have:
                    return self._terr("invalid_scope", "cannot widen scope on refresh")
                scope = self._scope(p["scope"])
            if not self._single_use(c["jti"], c["exp"]):
                return self._terr("invalid_grant", "refresh token already used")
            return JSONResponse(self.issue(cid, scope, aud), headers=NO_STORE)
        return self._terr("unsupported_grant_type", "use authorization_code or refresh_token")

    def mount(self, mcp):
        r = mcp.custom_route
        for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
            r(path, methods=["GET"])(self.h_prm)
        for path in ("/.well-known/oauth-authorization-server", "/.well-known/oauth-authorization-server/mcp",
                     "/.well-known/openid-configuration", "/.well-known/openid-configuration/mcp"):
            r(path, methods=["GET"])(self.h_asm)
        r("/register", methods=["POST"])(self.h_register)
        r("/authorize", methods=["GET", "POST"])(self.h_authorize)
        r("/token", methods=["POST"])(self.h_token)
