"""Offline assertions for the tagged staging synthetic harness."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError

import renderer_visual_smoke as s

ORIGIN = "https://visual-smoke-82-3---renderer-mcp-smoke-590702571129.us-central1.run.app"
LEGACY = "https://visual-smoke-82-3---renderer-mcp-smoke-ah34gh66-uc.a.run.app"
JOB0 = "0" * 32
JOB1 = "1" * 32


class Harness(unittest.TestCase):
    def test_origin_and_signed_route(self):
        self.assertEqual(s.staging_origin(ORIGIN), ORIGIN)
        self.assertEqual(s.staging_origin(LEGACY), LEGACY)
        for bad in (ORIGIN + "/", ORIGIN + "/mcp", ORIGIN + ".example.com", ORIGIN + ":443",
                    ORIGIN.replace("https://", "http://"), ORIGIN.replace("mcp-smoke", "mcp-stage"),
                    ORIGIN.replace("visual-smoke-82-3---", ""), ORIGIN.replace("590702571129", "111222333444")):
            with self.subTest(bad=bad), self.assertRaises(s.SmokeError):
                s.staging_origin(bad)
        route = f"/downloads/{JOB0}?exp=1820300123&sig={'a' * 64}"
        self.assertEqual(s.download_path(ORIGIN + route, JOB0, ORIGIN), route)
        for bad in (LEGACY + route, ORIGIN + route + "&sig=x", ORIGIN + route.replace(JOB0, JOB1)):
            with self.assertRaises(s.SmokeError):
                s.download_path(bad, JOB0, ORIGIN)

    def test_auth_refused_and_redirect_not_followed(self):
        c = s.Client(ORIGIN, "a" * 40)
        for code in (401, 302):
            class Reply:
                def open(self, request, timeout):
                    if request.get_header("Authorization"):
                        raise AssertionError("Bearer sent to unauthenticated probe")
                    raise HTTPError(request.full_url, code, "sensitive metadata", {}, io.BytesIO())
            c.opener = Reply()
            if code == 401:
                c.check_auth()
            else:
                with self.assertRaisesRegex(s.SmokeError, "did not return 401"):
                    c.check_auth()
        self.assertIsNone(s.NoRedirect().redirect_request(None))

    def test_status_stage_text_parsing(self):
        c = s.Client(ORIGIN, "a" * 40)
        c.rpc = lambda *_: {"content": [{"type": "text", "text": '{"state":"staged"}'}]}
        self.assertEqual(c.tool("stage_visual_revision")["state"], "staged")

    def test_real_synthetic_assets(self):
        a, b, audio = s.fixtures()
        self.assertTrue(a.startswith("data:image/jpeg;base64,"))
        self.assertNotEqual(a, b)
        self.assertTrue(audio.startswith("data:audio/mp3;base64,"))

    def test_flow_with_mock_transport_rejects_fallback_and_does_not_restart(self):
        class Fake:
            def __init__(self):
                self.calls = []
            def check_auth(self):
                self.calls.append("auth")
            def rpc(self, method, *_):
                if method == "initialize":
                    return {"protocolVersion": "2025-03-26"}
                return {"tools": [{"name": n} for n in ("renderer_status", "render_package", "render_job_status",
                                                       "stage_visual_revision", "start_render")]}
            def tool(self, name, **kwargs):
                self.calls.append(name)
                if name == "renderer_status":
                    return {"render_busy": False, "elevenlabs_key_configured": False}
                if name == "render_package":
                    assert kwargs["package"]["rows"][0]["audio"].startswith("data:audio/mp3;")
                    return {"job_id": JOB0, "state": "queued"}
                if name == "stage_visual_revision":
                    assert kwargs["revision"]["source_job_id"] == JOB0
                    return {"job_id": JOB1, "source_job_id": JOB0, "state": "staged", "voice_characters": 0}
                return {"job_id": JOB1, "state": "queued"}
            def job(self, jid):
                return {"job_id": jid, "visual_reuse_available": True, "voice_characters_used": 0,
                        "tts_cache_hits": 0, "tts_cache_misses": 0, "duration_seconds": 4.9,
                        "visual_source_job_id": JOB0, "visual_shots": [{"source_type": "cover", "move": "zoom_in"}]}
            def video(self, *_):
                raise AssertionError("Must not download after failed motion check")
        c = Fake()
        with tempfile.TemporaryDirectory() as d, self.assertRaisesRegex(s.SmokeError, "lateral pan"):
            s.smoke_revision(c, Path(d))
        self.assertEqual(c.calls, ["auth", "renderer_status", "render_package", "stage_visual_revision", "start_render"])


if __name__ == "__main__":
    unittest.main()

