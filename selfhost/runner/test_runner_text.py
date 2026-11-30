"""Check the output boundary before an event can reach a native Codex process."""
import json
import unittest
from model_adapters import structured_reply
from text_only_proxy import validate_stream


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

    def test_structured_group_reply(self):
        expected = {"text":"Review ready","mentions":["Review engineer"]}
        self.assertEqual(structured_reply(json.dumps(expected)), expected)
        self.assertEqual(structured_reply("```json\n" + json.dumps(expected) + "\n```"), expected)
        with self.assertRaises(ValueError):
            structured_reply(json.dumps({**expected, "command":"unexpected"}))


if __name__ == "__main__":
    unittest.main()
