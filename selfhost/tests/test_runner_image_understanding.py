"""Runner integration for one image attachment without a native model call.

The test uses the real ``text_runner.Worker``, its real media download and the
synthetic loopback media interface.  A fake runner API supplies the same
context shape as the chat service; the native CLI is replaced at its module
boundary so this test can run without Claude/Codex or provider credentials.
"""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "runner"))

from test_media_understanding import Loopback, PNG  # noqa: E402
import text_runner  # noqa: E402

USER = "11111111-1111-4111-8111-111111111111"
BOT = "22222222-2222-4222-8222-222222222222"
ROOM = "33333333-3333-4333-8333-333333333333"
MESSAGE = "44444444-4444-4444-8444-444444444444"
MEDIA = "55555555-5555-4555-8555-555555555555"
JOB = "66666666-6666-4666-8666-666666666666"


class FakeApi:
    def __init__(self, context):
        self.context = context
        self.calls = []

    def request(self, method, route, payload=None):
        self.calls.append((method, route, payload))
        if route == "claim":
            return {"execution": self.context["execution"]}
        if method == "GET" and route.startswith("executions/"):
            return self.context
        return {}


def source(*, media=True, error=None):
    content = [{"type": "text", "text": "Read the attached image and reply with the exact text."}]
    descriptors = []
    if media:
        content.append({"type": "media", "mediaId": MEDIA, "caption": "synthetic.png"})
        descriptors.append({
            "mediaId": MEDIA, "name": "synthetic.png", "type": "image/png", "size": len(PNG),
            "url": "http://127.0.0.1:1/selfhost/media/room/media",
            **({"error": error} if error else {}),
        })
    return {
        "id": MESSAGE, "authorId": USER, "content": content, "threadRootId": None,
        **({"media": descriptors} if descriptors else {}),
    }


def context(message):
    return {
        "execution": {"id": JOB, "conversation_id": ROOM, "bot_id": BOT,
                      "source_message_id": MESSAGE, "epoch": 1, "status": "running"},
        "room": {"id": ROOM}, "members": [{"id": BOT, "kind": "bot", "name": "Vision engineer"}],
        "message": message, "history": [],
    }


def config(vision_url=None, *, media=True):
    value = {
        "base_url": "http://127.0.0.1:9999",
        "actor_id": BOT,
        "role": "Vision engineer",
        "harness": "claude",
        "binary": "/bin/true",
        "model": "text-model",
        "instructions": "Answer the group task.",
        "members": {},
    }
    if vision_url is not None:
        value["media_understanding"] = {"base_url": vision_url, "model": "media-model"}
    return value


class RunnerImageUnderstanding(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.state = Path(self.folder.name) / "state"
        self.state.mkdir()

    def run_once(self, runner_config, message, native):
        worker = text_runner.Worker(runner_config, self.state, "rnr_synthetic")
        api = FakeApi(context(message))
        worker.api = api
        with patch("text_runner.native_turn", side_effect=native):
            active = worker.once()
        worker.db.close()
        return active, api, native

    def test_image_description_reaches_the_text_prompt_and_posts_a_reply(self) -> None:
        captured = {}
        with Loopback("ok") as server:
            message = source()
            message["media"][0]["url"] = server.base_url + "/selfhost/media/room/media"
            calls = []

            def native(_config, _lane, _current, prompt, _pulse):
                captured["prompt"] = prompt
                return "native-session", {"text": "AINDY-D12-01", "mentions": []}

            active, api, _ = self.run_once(config(server.base_url + "/v1"), message, native)
            self.assertTrue(active)
            self.assertIn("AINDY-D12-01", captured["prompt"])
            self.assertIn("imageUnderstanding", captured["prompt"])
            self.assertNotIn(server.base_url, captured["prompt"])
            methods = [call["method"] for call in server.requests]
            self.assertEqual(methods, ["GET", "POST"])
            self.assertEqual(server.requests[1]["path"], "/v1/chat/completions")
            self.assertEqual([call[0] for call in api.calls], ["POST", "GET", "POST", "POST", "POST", "POST"])
            self.assertEqual(api.calls[-1][2]["action"], "complete")

    def test_missing_media_configuration_fails_closed_without_native_call(self) -> None:
        called = []

        def native(*_args):
            called.append(True)
            return "native-session", {"text": "should not happen", "mentions": []}

        active, api, _ = self.run_once(config(), source(), native)
        self.assertTrue(active)
        self.assertEqual(called, [])
        failures = [call[2] for call in api.calls if call[0] == "POST" and call[2].get("action") == "fail"]
        self.assertEqual(failures[0]["failure"], "media_understanding_unavailable")

    def test_permission_error_in_the_grant_fails_closed(self) -> None:
        called = []

        def native(*_args):
            called.append(True)
            return "native-session", {"text": "should not happen", "mentions": []}

        active, api, _ = self.run_once(config("http://127.0.0.1:1/v1"),
                                       source(error="MEDIA_NOT_AVAILABLE"), native)
        self.assertTrue(active)
        self.assertEqual(called, [])
        failures = [call[2] for call in api.calls if call[0] == "POST" and call[2].get("action") == "fail"]
        self.assertEqual(failures[0]["failure"], "media_unavailable")

    def test_text_only_task_does_not_require_or_call_media(self) -> None:
        captured = {}
        with Loopback("ok") as server:
            def native(_config, _lane, _current, prompt, _pulse):
                captured["prompt"] = prompt
                return "native-session", {"text": "plain reply", "mentions": []}

            active, api, _ = self.run_once(config(), source(media=False), native)
            self.assertTrue(active)
            self.assertIn("plain reply", [call[2].get("content", [{}])[0].get("text")
                                          for call in api.calls if call[0] == "POST" and call[2].get("action") == "complete"])
            self.assertNotIn("imageUnderstanding", captured["prompt"])
            self.assertEqual([method for method, *_ in server.requests], [])


if __name__ == "__main__":
    unittest.main()
