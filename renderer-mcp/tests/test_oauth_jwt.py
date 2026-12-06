"""Unit test for the OAuth-JWT path (local RSA key, no IdP needed). Run: .venv/bin/python tests/test_oauth_jwt.py"""
import os, time, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization as s
k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
pem = k.public_key().public_bytes(s.Encoding.PEM, s.PublicFormat.SubjectPublicKeyInfo).decode()
os.environ.update(PUBLIC_BASE_URL="https://r.example.com", OAUTH_AUTHORIZATION_SERVER="https://auth.example.com", OAUTH_PUBLIC_KEY_PEM=pem,
                  OAUTH_AUDIENCE="https://r.example.com", OAUTH_REQUIRED_SCOPE="render")
from app.config import Config; from app.security import TokenChecker
c = TokenChecker(Config())
def tok(**o):
    claims = dict(iss="https://auth.example.com", aud="https://r.example.com", exp=int(time.time()) + 60, scope="render"); claims.update(o)
    return jwt.encode(claims, k, algorithm="RS256")
tests = {"valid": (tok(), True), "expired": (tok(exp=int(time.time()) - 5), False), "wrong aud": (tok(aud="x"), False),
         "wrong iss": (tok(iss="x"), False), "missing scope": (tok(scope="other"), False), "garbage": ("a.b.c", False), "static not set": ("nope", False)}
bad = 0
for n, (t, want) in tests.items():
    got = c.ok(t); print(("PASS " if got == want else "FAIL ") + n); bad += got != want
sys.exit(bad)
