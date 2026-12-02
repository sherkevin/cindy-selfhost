"""Check the output boundary before an event can reach a native Codex process."""
import json
from pathlib import Path
import tempfile
import unittest
from model_adapters import is_usage_limit_text, structured_reply
from platform_runtime import private_dir, state_lock, verify_access
from text_only_proxy import provider_input, provider_output, validate_stream


def encode(*events):
    return "".join("data: " + json.dumps(e) + "\n\n" for e in events).encode()


class TextBoundary(unittest.TestCase):
    def test_normal_completed_text_only(self):
        item = {"type":"message","role":"assistant","content":[{"type":"output_text","text":"hello"}]}
        frames = encode({"type":"response.output_item.done","item":item},
                        {"type":"response.completed","response":{"output":[item]}})
        self.assertIn(b"response.completed", validate_stream(frames))

    def test_output_actions_are_filtered_before_delivery(self):
        item = {"type":"function_call","name":"synthetic_test_only","arguments":"{}"}
        with self.assertRaises(ValueError):
            validate_stream(encode({"type":"response.completed","response":{"output":[item]}}))

    def test_unknown_event_or_partial_stream_fails(self):
        with self.assertRaises(ValueError):
            validate_stream(encode({"type":"response.output_text.delta","delta":"partial"}))
        with self.assertRaises(ValueError):
            validate_stream(encode({"type":"unsupported.custom.event"}))

    def test_usage_limit_text_is_recognized(self):
        self.assertTrue(is_usage_limit_text("Rate limit exceeded"))
        self.assertTrue(is_usage_limit_text("429 Too Many Requests"))
        self.assertTrue(is_usage_limit_text("账号额度已用尽"))
        self.assertFalse(is_usage_limit_text("unexpected syntax error"))
        self.assertFalse(is_usage_limit_text(None))

    def test_structured_group_reply(self):
        expected = {"text":"Review ready","mentions":["Review engineer"]}
        self.assertEqual(structured_reply(json.dumps(expected)), expected)
        self.assertEqual(structured_reply("```json\n" + json.dumps(expected) + "\n```"), expected)
        with self.assertRaises(ValueError):
            structured_reply(json.dumps({**expected, "command":"unexpected"}))

    def test_provider_uses_pinned_model_and_plain_messages(self):
        received = {"input":[{"type":"message","role":"user","content":[{"type":"input_text","text":"sample"}]}],
                    "model":"ignored","tools":[{"type":"synthetic"}],"store":True}
        forward = provider_input(received, "approved-model")
        self.assertEqual(forward["model"], "approved-model")
        self.assertEqual(forward["input"], [{"role":"user","content":"sample"}])
        self.assertEqual(forward["tools"], [])
        self.assertFalse(forward["store"])

    def test_real_provider_output_is_reframed_without_changing_the_text(self):
        item = {"type":"message","id":"msg_sample","role":"assistant",
                "content":[{"type":"output_text","text":"Real text"}]}
        raw = {"id":"resp_sample","object":"response","status":"completed","output":[item]}
        self.assertIn(b'"text": "Real text"', validate_stream(provider_output(raw)))
        with self.assertRaises(ValueError):
            provider_output({**raw,"output":[item,{"type":"function_call"}]})

    def test_private_state_excludes_second_process_lock(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "private"
            private_dir(folder)
            verify_access(folder, True)
            lock = folder / "worker.lock"
            with state_lock(lock):
                with self.assertRaises(OSError):
                    with state_lock(lock):
                        self.fail("Second exclusive lock was granted")


if __name__ == "__main__":
    unittest.main()
