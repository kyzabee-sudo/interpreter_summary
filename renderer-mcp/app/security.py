"""Bearer / OAuth-JWT auth for /mcp and HMAC-signed, time-limited download links."""
import hashlib, hmac, json, os, secrets, time
from urllib.parse import urlencode
from .config import Config


def sign(secret: bytes, job_id: str, exp: int) -> str:
    return hmac.new(secret, f"{job_id}.{exp}".encode(), hashlib.sha256).hexdigest()


def signed_url(cfg: Config, secret: bytes, job_id: str) -> tuple[str, int]:
    exp = int(time.time()) + cfg.download_ttl
    return f"{cfg.public_base_url}/downloads/{job_id}?" + urlencode({"exp": exp, "sig": sign(secret, job_id, exp)}), exp


def verify_signed(secret: bytes, job_id: str, exp: str, sig: str) -> bool:
    try:
        e = int(exp)
    except (TypeError, ValueError):
        return False
    return e >= time.time() and hmac.compare_digest(sign(secret, job_id, e), sig or "")


def signing_secret(cfg: Config) -> bytes:
    if cfg.signing_secret:
        return cfg.signing_secret.encode()
    if cfg.auth_token:  # derive, so links survive restarts and need no extra secret
        return hashlib.sha256(b"renderer-mcp/download/" + cfg.auth_token.encode()).digest()
    return secrets.token_bytes(32)


class TokenChecker:
    def __init__(self, cfg: Config, builtin=None):
        self.cfg = cfg; self._jwks = None; self.builtin = builtin
        if cfg.oauth_enabled and cfg.oauth_jwks_url:
            import jwt
            self._jwks = jwt.PyJWKClient(cfg.oauth_jwks_url)

    def ok(self, token: str) -> bool:
        c = self.cfg
        if c.allow_no_auth and not c.auth_token and not c.oauth_enabled:
            return True
        if c.auth_token and token and hmac.compare_digest(token.encode(), c.auth_token.encode()):
            return True
        if token.count(".") == 2:
            if self.builtin and self.builtin.access_ok(token):
                return True
            if c.oauth_enabled:
                return self._jwt_ok(token)
        return False

    def _jwt_ok(self, token: str) -> bool:
        import jwt
        c = self.cfg
        try:
            key = self._jwks.get_signing_key_from_jwt(token).key if self._jwks else c.oauth_public_key_pem
            claims = jwt.decode(token, key, algorithms=["RS256", "ES256"], issuer=c.oauth_auth_server,
                                audience=c.oauth_audience or c.public_base_url, options={"require": ["exp", "iss", "aud"]})
            if c.oauth_scope and c.oauth_scope not in str(claims.get("scope", "")).split():
                return False
            return True
        except Exception:
            return False


class AuthMiddleware:
    """Pure ASGI: only /mcp is protected. /healthz, /.well-known/*, and signed /downloads/* stay reachable."""
    def __init__(self, app, cfg: Config, builtin=None):
        self.app = app; self.cfg = cfg; self.checker = TokenChecker(cfg, builtin); self.builtin = builtin

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not (scope["path"] == "/mcp" or scope["path"].startswith("/mcp/")):
            return await self.app(scope, receive, send)
        hdrs = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        auth = hdrs.get("authorization", ""); token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if scope["method"] == "OPTIONS" or self.checker.ok(token):
            return await self.app(scope, receive, send)
        base = self.cfg.public_base_url
        if self.builtin or self.cfg.oauth_enabled:
            ch = f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource"'
            sc = "renderer" if self.builtin else self.cfg.oauth_scope
            if sc:
                ch += f', scope="{sc}"'
            if token:
                ch += ', error="invalid_token", error_description="token invalid or expired"'
        else:
            ch = 'Bearer realm="renderer-mcp"'
        body = json.dumps({"error": "unauthorized", "error_description": "valid bearer token required"}).encode()
        await send({"type": "http.response.start", "status": 401, "headers": [(b"content-type", b"application/json"),
                    (b"www-authenticate", ch.encode()), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
