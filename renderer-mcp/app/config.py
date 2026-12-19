"""All configuration comes from environment variables (nothing secret is ever written to disk or logged)."""
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent


def _int(name: str, default: int) -> int:
    v = os.environ.get(name, "").strip()
    return int(v) if v else default


@dataclass(frozen=True)
class Config:
    port: int = field(default_factory=lambda: _int("PORT", 3000))
    public_base_url: str = field(default_factory=lambda: os.environ.get("PUBLIC_BASE_URL", "").rstrip("/") or f"http://localhost:{_int('PORT', 3000)}")
    auth_token: str = field(default_factory=lambda: os.environ.get("MCP_AUTH_TOKEN", ""))
    allow_no_auth: bool = field(default_factory=lambda: os.environ.get("ALLOW_NO_AUTH", "") == "1")
    signing_secret: str = field(default_factory=lambda: os.environ.get("SIGNING_SECRET", ""))
    download_ttl: int = field(default_factory=lambda: _int("DOWNLOAD_TTL_SECONDS", 604800))  # 7 days; needs GCS_BUCKET to survive restarts/scale-to-zero
    gcs_bucket: str = field(default_factory=lambda: os.environ.get("GCS_BUCKET", "").strip())  # empty = local-only (tests/dev)
    visual_reuse_enabled: bool = field(default_factory=lambda: os.environ.get("VISUAL_REUSE_ENABLED") == "1")
    job_retention: int = field(default_factory=lambda: _int("JOB_RETENTION_SECONDS", 3600))
    render_timeout: int = field(default_factory=lambda: _int("RENDER_TIMEOUT_SECONDS", 600))
    render_jobs: int = field(default_factory=lambda: _int("RENDER_JOBS", min(4, os.cpu_count() or 2)))
    jobs_dir: Path = field(default_factory=lambda: Path(os.environ.get("JOBS_DIR", "/tmp/renderer-jobs")))
    fixture_audio: str = field(default_factory=lambda: os.environ.get("FIXTURE_AUDIO", "xai"))  # xai | daniel
    renderer_dir: Path = field(default_factory=lambda: Path(os.environ.get("RENDERER_DIR", str(ROOT / "renderer"))))
    fixture_dir: Path = field(default_factory=lambda: Path(os.environ.get("FIXTURE_DIR", str(ROOT / "fixtures" / "benson"))))
    elevenlabs_key_set: bool = field(default_factory=lambda: bool(os.environ.get("ELEVENLABS_API_KEY")))  # reserved for step 2; never exposed
    # OAuth 2.1 resource-server mode (optional, additive to the static bearer token)
    oauth_auth_server: str = field(default_factory=lambda: os.environ.get("OAUTH_AUTHORIZATION_SERVER", "").rstrip("/"))
    oauth_audience: str = field(default_factory=lambda: os.environ.get("OAUTH_AUDIENCE", ""))
    oauth_jwks_url: str = field(default_factory=lambda: os.environ.get("OAUTH_JWKS_URL", ""))
    oauth_public_key_pem: str = field(default_factory=lambda: os.environ.get("OAUTH_PUBLIC_KEY_PEM", ""))
    oauth_scope: str = field(default_factory=lambda: os.environ.get("OAUTH_REQUIRED_SCOPE", ""))
    # Built-in OAuth 2.1 authorization server (for ChatGPT custom MCP connectors); enabled when set (>= 32 chars)
    oauth_signing_key: str = field(default_factory=lambda: os.environ.get("OAUTH_SIGNING_KEY", ""))
    extra_hosts: str = field(default_factory=lambda: os.environ.get("EXTRA_ALLOWED_HOSTS", ""))

    @property
    def public_host(self) -> str:
        return urlparse(self.public_base_url).netloc

    @property
    def oauth_enabled(self) -> bool:
        return bool(self.oauth_auth_server and (self.oauth_jwks_url or self.oauth_public_key_pem))

    @property
    def builtin_oauth(self) -> bool:
        return bool(self.oauth_signing_key)

    def validate(self) -> None:
        if self.oauth_signing_key and len(self.oauth_signing_key) < 32:
            raise SystemExit("OAUTH_SIGNING_KEY must be at least 32 characters.")
        if self.oauth_signing_key and not self.auth_token:
            raise SystemExit("The built-in OAuth server needs MCP_AUTH_TOKEN (it is the access key typed on the authorize page).")
        if not self.auth_token and not self.oauth_enabled and not self.allow_no_auth:
            raise SystemExit("Refusing to start: set MCP_AUTH_TOKEN (or OAuth settings), or ALLOW_NO_AUTH=1 for local testing only.")
        if self.auth_token and len(self.auth_token) < 24:
            raise SystemExit("MCP_AUTH_TOKEN must be at least 24 characters (generate one with: openssl rand -hex 32).")
        if self.fixture_audio not in ("xai", "daniel"):
            raise SystemExit("FIXTURE_AUDIO must be 'xai' or 'daniel'.")
