#!/usr/bin/env python3
"""Opt-in real media-interface check for P0 image understanding.

Set the operator-approved endpoint and model before running:

    OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL=https://.../v1 \
    OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL=<vision-model> \
    OPEN_CINDY_MEDIA_UNDERSTANDING_TOKEN=<credential> \
    python -m unittest selfhost/tests/media_understanding_live.py -v

The fixture is synthetic and contains only the fixed words below.  The test
does not read the chat database, S3, a user's attachment or any native model
profile.  The optional evidence report contains the endpoint host/path and the
model reply, never a credential or query string.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "selfhost" / "runner"))

from media_understanding import (  # noqa: E402
    ImageContent,
    MediaUnderstandingError,
    describe_images,
    load_config,
)

FIXTURE = HERE / "fixtures" / "d12-image-understanding.png"
FIXTURE_SHA256 = "9b99be548588f77d2de2fa39cad5cfdc04d14c17b96dfa287bca3e0714bb3387"
EXPECTED_LINES = ("AINDY-D12-01", "VISION OK 742")


class LiveMediaUnderstanding(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.config = load_config({})
        if cls.config is None:
            raise unittest.SkipTest(
                "set OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL and "
                "OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL to run the real media check"
            )
        if not FIXTURE.is_file():
            raise unittest.SkipTest(f"synthetic fixture is missing: {FIXTURE}")
        cls.bytes = FIXTURE.read_bytes()
        if hashlib.sha256(cls.bytes).hexdigest() != FIXTURE_SHA256:
            raise AssertionError("synthetic fixture changed; update the pinned SHA-256 and expected words")
        cls.evidence = {}

    def test_synthetic_image_is_understood_by_the_approved_interface(self) -> None:
        result = describe_images(
            [ImageContent(data=self.bytes, mime_type="image/png", name=FIXTURE.name)],
            "Read the image and transcribe every visible line exactly.",
            self.config,
        )
        self.assertEqual(result.image_count, 1)
        for line in EXPECTED_LINES:
            self.assertIn(line, result.text)
        self.assertTrue(result.model)
        self.__class__.evidence["media"] = result.as_dict()

    def test_runner_prompt_uses_the_verified_description_without_a_url(self) -> None:
        from test_media_understanding import Loopback
        from test_runner_image_understanding import FakeApi, context, source, config
        import text_runner

        with Loopback("ok") as server:
            server.server.body = self.bytes
            message = source()
            message["media"][0]["url"] = server.base_url + "/selfhost/media/room/media"
            message["media"][0]["size"] = len(self.bytes)
            captured = {}

            def native(_config, _lane, _current, prompt, _pulse):
                captured["prompt"] = prompt
                return "native-session", {"text": "AINDY-D12-01 / VISION OK 742", "mentions": []}

            with tempfile.TemporaryDirectory() as root:
                state = Path(root) / "state"
                state.mkdir()
                worker = text_runner.Worker(config(), state, "rnr_synthetic")
                api = FakeApi(context(message))
                worker.api = api
                with patch("text_runner.native_turn", side_effect=native):
                    self.assertTrue(worker.once())
                worker.db.close()

        self.assertTrue(all(line in captured["prompt"] for line in EXPECTED_LINES))
        self.assertIn("imageUnderstanding", captured["prompt"])
        self.assertNotIn(server.base_url, captured["prompt"])
        self.assertFalse([call for call in api.calls
                          if call[0] == "POST" and isinstance(call[2], dict)
                          and call[2].get("action") == "fail"])
        complete = [call[2] for call in api.calls
                    if call[0] == "POST" and isinstance(call[2], dict)
                    and call[2].get("action") == "complete"]
        self.assertEqual(len(complete), 1)
        final_text = "\n".join(block.get("text", "") for block in complete[0].get("content", [])
                                if isinstance(block, dict) and block.get("type") == "text")
        self.assertTrue(all(line in final_text for line in EXPECTED_LINES))
        self.__class__.evidence["runner"] = {
            "promptHasExpectedLines": True,
            "promptHasImageUnderstanding": True,
            "promptContainsMediaUrl": False,
            "finalMessageText": final_text,
            "finalMessageContainsExpectedLines": True,
            "visionPaths": [row["path"] for row in server.requests],
            "failureCalls": [],
        }

    @classmethod
    def tearDownClass(cls) -> None:
        if not getattr(cls, "evidence", None):
            return
        evidence = os.environ.get("CINDY_MEDIA_UNDERSTANDING_EVIDENCE")
        if not evidence:
            return
        path = Path(evidence).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "schemaVersion": 1,
            "test": "selfhost/tests/media_understanding_live.py",
            "observedDate": time.strftime("%Y-%m-%d", time.gmtime()),
            "scope": "Synthetic PNG through one operator-approved OpenAI-compatible image endpoint and the real text-runner prompt boundary; not a product browser/HTTP attachment journey.",
            "fixture": {
                "name": FIXTURE.name,
                "sha256": FIXTURE_SHA256,
                "expectedLines": list(EXPECTED_LINES),
            },
            "interface": cls.config.describe(),
            "media": cls.evidence.get("media"),
            "runner": cls.evidence.get("runner"),
            "ok": "media" in cls.evidence and "runner" in cls.evidence,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.chmod(path, 0o600)


if __name__ == "__main__":
    unittest.main()
