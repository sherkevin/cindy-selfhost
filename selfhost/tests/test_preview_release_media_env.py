"""Regression for the runner-only media environment boundary.

S1-1: the preview launcher must pass the four media interface variables to
runner processes and must not pass their credentials to administrative
subprocesses.  This test parses the real launcher module, no server needed.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
for part in ("runner", "chat"):
    path = str(ROOT / "selfhost" / part)
    if path not in sys.path:
        sys.path.insert(0, path)

from media_understanding import load_config  # noqa: E402

LAUNCHER = ROOT / "selfhost" / "deploy" / "preview-release.py"
spec = importlib.util.spec_from_file_location("preview_release_media_env", LAUNCHER)
assert spec and spec.loader
preview = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preview)

MEDIA = {
    "OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL": "http://127.0.0.1:17691/v1",
    "OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL": "approved-vision-model",
    "OPEN_CINDY_MEDIA_UNDERSTANDING_TOKEN": "synthetic-media-token",
    "OPEN_CINDY_MEDIA_UNDERSTANDING_API_KEY": "synthetic-media-api-key",
}
MODEL = {
    "ANTHROPIC_BASE_URL": "http://127.0.0.1:1",
    "ANTHROPIC_AUTH_TOKEN": "synthetic-model-token",
}


class PreviewMediaEnvironment(unittest.TestCase):
    def test_media_values_reach_only_the_runner_environment(self) -> None:
        with mock.patch.dict(os.environ, {**MEDIA, **MODEL}, clear=False):
            admin = preview.admin_env()
            runner = preview.runner_env(MODEL)
            self.assertFalse(any(name in admin for name in MEDIA))
            self.assertTrue(all(runner[name] == value for name, value in MEDIA.items()))
            self.assertEqual(runner["ANTHROPIC_BASE_URL"], MODEL["ANTHROPIC_BASE_URL"])
            self.assertEqual(runner["ANTHROPIC_AUTH_TOKEN"], MODEL["ANTHROPIC_AUTH_TOKEN"])

            config = load_config({}, environ=runner)
            self.assertIsNotNone(config)
            assert config is not None
            self.assertEqual(config.endpoint, MEDIA["OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL"])
            self.assertEqual(config.model, MEDIA["OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL"])
            self.assertEqual(config.token, MEDIA["OPEN_CINDY_MEDIA_UNDERSTANDING_TOKEN"])

    def test_runner_still_receives_no_media_values_when_operator_did_not_set_them(self) -> None:
        with mock.patch.dict(os.environ, MODEL, clear=True):
            runner = preview.runner_env(MODEL)
            self.assertFalse(any(name in runner for name in MEDIA))
            self.assertIsNone(load_config({}, environ=runner))


if __name__ == "__main__":
    unittest.main()
