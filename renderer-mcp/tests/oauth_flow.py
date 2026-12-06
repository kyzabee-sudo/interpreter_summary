"""OAuth 2.1 flow test (DCR + CIMD + authorize + PKCE token + refresh + /mcp). Never prints keys, codes or tokens.
Local:  .venv/bin/python tests/oauth_flow.py            (starts its own server with random secrets)
Remote: MCP_TOKEN=... BASE=https://host .venv/bin/python tests/oauth_flow.py"""
import asyncio, base64, hashlib, os, re, secrets, subprocess, sys, time
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

ROOT = Path(__file__).resolve().parent.parent
REMOTE = bool(os.environ.get("BASE"))
PORT = int(os.environ.get("TEST_PORT", "3918"))
BASE = os.environ.get("BASE", f"http://127.0.0.1:{PORT}").rstrip("/")
KEY = os.environ.get("MCP_TOKEN") or secrets.token_hex(32)
results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond))); print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)


def pkce():
    v = secrets.token_urlsafe(48); return v, base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()


def start():
    env = {**os.environ, "PORT": str(PORT), "PUBLIC_BASE_URL": BASE, "MCP_AUTH_TOKEN": KEY, "OAUTH_SIGNING_KEY": secrets.token_hex(32),
           "JOBS_DIR": str(ROOT / ".test-jobs")}
    env.pop("ALLOW_NO_AUTH", None)
    p = subprocess.Popen([sys.executable, "-m", "app.server"], cwd=ROOT, env=env, stdout=open(ROOT / ".server.log", "w"), stderr=subprocess.STDOUT)
    for _ in range(50):
        try:
            if httpx.get(BASE + "/health", timeout=1).status_code == 200: return p
        except Exception: time.sleep(0.3)
    p.kill(); raise SystemExit("server did not start")


def authorize(c, client_id, redirect_uri, challenge, key, state="st-123", resource=None):
    q = dict(client_id=client_id, redirect_uri=redirect_uri, response_type="code", code_challenge=challenge, code_challenge_method="S256",
             state=state, scope="renderer offline_access", resource=resource or BASE + "/mcp")
    g = c.get(BASE + "/authorize", params=q)
    if g.status_code != 200: return g, None
    return c.post(BASE + "/authorize", data={**q, "access_key": key}), g


async def main():
    p = None if REMOTE else start()
    c = httpx.Client(timeout=30, follow_redirects=False)
    try:
        # --- discovery ---
        r = c.post(BASE + "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers={"Accept": "application/json, text/event-stream"})
        wa = r.headers.get("www-authenticate", "")
        check("unauth /mcp -> 401 + resource_metadata", r.status_code == 401 and wa.startswith(f'Bearer resource_metadata="{BASE}/.well-known/oauth-protected-resource"'), wa)
        prm = c.get(BASE + "/.well-known/oauth-protected-resource").json()
        check("PRM lists this AS", prm["authorization_servers"] == [BASE] and prm["resource"] == BASE + "/mcp", prm)
        asm = c.get(BASE + "/.well-known/oauth-authorization-server").json()
        check("AS metadata", asm["issuer"] == BASE and asm["code_challenge_methods_supported"] == ["S256"] and "none" in asm["token_endpoint_auth_methods_supported"]
              and {"authorization_code", "refresh_token"} <= set(asm["grant_types_supported"]) and asm["registration_endpoint"] == BASE + "/register")
        check("openid-configuration alias", c.get(BASE + "/.well-known/openid-configuration").json()["token_endpoint"] == BASE + "/token")
        # --- DCR ---
        RU = "https://chatgpt.com/connector_platform_oauth_redirect"
        reg = c.post(BASE + "/register", json={"client_name": "ChatGPT", "redirect_uris": [RU], "token_endpoint_auth_method": "none",
                                               "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]})
        check("register -> 201", reg.status_code == 201, reg.status_code); cid = reg.json()["client_id"]
        bad = c.post(BASE + "/register", json={"redirect_uris": ["https://evil.example.com/cb"]})
        check("register disallowed redirect -> 400", bad.status_code == 400, bad.json().get("error"))
        check("register localhost redirect ok", c.post(BASE + "/register", json={"redirect_uris": ["http://localhost:8765/cb"]}).status_code == 201)
        tampered = cid[:-3] + ("AAA" if not cid.endswith("AAA") else "BBB")
        check("tampered client_id rejected at /authorize", c.get(BASE + "/authorize", params=dict(client_id=tampered, redirect_uri=RU, response_type="code",
              code_challenge="x" * 43, code_challenge_method="S256")).status_code == 400)
        v, ch = pkce()
        r = c.get(BASE + "/authorize", params=dict(client_id=cid, redirect_uri="https://evil.example.com/cb", response_type="code", code_challenge=ch, code_challenge_method="S256"))
        check("authorize with unregistered redirect -> 400 page (no redirect)", r.status_code == 400 and "location" not in r.headers)
        r = c.get(BASE + "/authorize", params=dict(client_id=cid, redirect_uri=RU, response_type="code", code_challenge=ch, code_challenge_method="plain", state="s"))
        loc = r.headers.get("location", "")
        check("plain PKCE refused via error redirect w/ iss+state", r.status_code == 303 and "error=invalid_request" in loc and "state=s" in loc and "iss=" in loc)
        # --- authorize: wrong key, right key ---
        bad, page = authorize(c, cid, RU, ch, "definitely-not-the-key")
        check("authorize page title", page is not None and "<title>Interpreter Renderer: authorize ChatGPT</title>" in page.text and 'type="password"' in page.text)
        check("wrong key -> 401 page, no redirect", bad.status_code == 401 and "location" not in bad.headers and "not right" in bad.text)
        ok, _ = authorize(c, cid, RU, ch, KEY)
        loc = urlparse(ok.headers.get("location", "")); q = parse_qs(loc.query)
        check("right key -> 303 to redirect_uri with code, state, iss", ok.status_code == 303 and f"{loc.scheme}://{loc.netloc}{loc.path}" == RU
              and q.get("state") == ["st-123"] and q.get("iss") == [BASE] and "code" in q)
        code = q["code"][0]
        tok = lambda **d: c.post(BASE + "/token", data=d)
        r = tok(grant_type="authorization_code", code=code, redirect_uri=RU, client_id=cid, code_verifier=pkce()[0], resource=BASE + "/mcp")
        check("wrong verifier -> invalid_grant", r.status_code == 400 and r.json()["error"] == "invalid_grant")
        r = tok(grant_type="authorization_code", code=code, redirect_uri=RU, client_id=reg.json()["client_id"][:-2] + "zz", code_verifier=v)
        check("wrong client -> 401", r.status_code == 401)
        r = tok(grant_type="authorization_code", code=code, redirect_uri=RU, client_id=cid, code_verifier=v, resource="https://other.example.com")
        check("wrong resource -> invalid_target", r.status_code == 400 and r.json()["error"] == "invalid_target")
        r = tok(grant_type="authorization_code", code=code, redirect_uri=RU, client_id=cid, code_verifier=v, resource=BASE + "/mcp")
        t = r.json()
        check("code exchange -> tokens", r.status_code == 200 and t.get("token_type") == "Bearer" and t.get("expires_in") == 3600 and t.get("refresh_token")
              and "offline_access" in t.get("scope", "") and r.headers.get("cache-control") == "no-store", t.get("scope"))
        r = tok(grant_type="authorization_code", code=code, redirect_uri=RU, client_id=cid, code_verifier=v)
        check("code reuse rejected", r.status_code == 400)
        # --- refresh (rotating) ---
        r = tok(grant_type="refresh_token", refresh_token=t["refresh_token"], client_id=cid, resource=BASE + "/mcp"); t2 = r.json()
        check("refresh -> new tokens, rotated", r.status_code == 200 and t2["refresh_token"] != t["refresh_token"] and t2["access_token"] != t["access_token"])
        check("old refresh token rejected", tok(grant_type="refresh_token", refresh_token=t["refresh_token"], client_id=cid).status_code == 400)
        check("refresh with other client rejected", tok(grant_type="refresh_token", refresh_token=t2["refresh_token"], client_id=c.post(BASE + "/register", json={"redirect_uris": [RU]}).json()["client_id"]).status_code == 400)
        # --- /mcp with OAuth token, garbage token, static key ---
        for label, at in (("OAuth access token", t2["access_token"]), ("static key", KEY)):
            async with streamablehttp_client(BASE + "/mcp", headers={"Authorization": f"Bearer {at}"}) as (rd, wr, _):
                async with ClientSession(rd, wr) as s:
                    await s.initialize(); names = sorted(x.name for x in (await s.list_tools()).tools)
                    st = (await s.call_tool("renderer_status", {})).structuredContent
            check(f"/mcp with {label}: tools + renderer_status ok", {"render_benson_row_one", "renderer_status", "render_package", "render_job_status"} <= set(names) and st["ok"])
        r = c.post(BASE + "/mcp", json={}, headers={"Authorization": "Bearer " + t2["access_token"][:-4] + "AAAA", "Accept": "application/json, text/event-stream"})
        check("tampered JWT -> 401 invalid_token", r.status_code == 401 and 'error="invalid_token"' in r.headers.get("www-authenticate", ""))
        # --- CIMD client (ChatGPT's stable client.json) ---
        CIMD = "https://chatgpt.com/oauth/client.json"; v3, ch3 = pkce()
        ok3, _ = authorize(c, CIMD, RU, ch3, KEY); q3 = parse_qs(urlparse(ok3.headers.get("location", "")).query)
        r = tok(grant_type="authorization_code", code=q3.get("code", [""])[0], redirect_uri=RU, client_id=CIMD, code_verifier=v3, resource=BASE + "/mcp")
        check("CIMD client flow", ok3.status_code == 303 and r.status_code == 200 and r.json().get("access_token"))
        check("CIMD with non-ChatGPT redirect -> 400", c.get(BASE + "/authorize", params=dict(client_id=CIMD, redirect_uri="https://evil.example.com/cb",
              response_type="code", code_challenge=ch3, code_challenge_method="S256")).status_code == 400)
        check("downloads still require a signature", c.get(BASE + "/downloads/" + "0" * 32).status_code == 403)
    finally:
        c.close()
        if p: p.terminate(); p.wait(10)
    bad = [n for n, ok in results if not ok]; print(f"\n{len(results)-len(bad)}/{len(results)} checks passed"); sys.exit(1 if bad else 0)

asyncio.run(main())
