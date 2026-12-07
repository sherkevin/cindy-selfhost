"""Offline contract tests for the runner's image-understanding boundary.

All network calls go to a synthetic loopback interface created by this test.
No provider credential, real model or private media store is used.  The live
model check is a separate opt-in test (media_understanding_live.py).
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = Path(__file__).resolve().parent
RUNNER = HERE.parent / "runner"
if str(RUNNER) not in sys.path:
    sys.path.insert(0, str(RUNNER))

from media_understanding import (
    MediaUnderstandingConfig,
    MediaUnderstandingError,
    _sniff_image_mime,
    describe_images,
    download_image,
    image_descriptors,
    load_config,
    understand_message_images,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic-image-bytes"
JPEG = b"\xff\xd8\xff" + b"synthetic-jpeg"
GIF = b"GIF89a" + b"synthetic-gif"
WEBP = b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"synthetic-webp"
QUESTION = "What does the image say?"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:
        return

    def _send(self, status: int, body: bytes, content_type: str = "application/json", **headers) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for key, value in headers.items():
                self.send_header(key.replace("_", "-"), value)
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass

    def do_GET(self) -> None:  # noqa: N802
        self.server.requests.append({"method": "GET", "path": self.path,
                                     "headers": dict(self.headers)})
        mode = self.server.mode
        if mode == "redirect":
            self._send(302, b"", Location="http://example.invalid/elsewhere")
            return
        if mode == "forbidden":
            self._send(403, b'{"error":{"code":"MEDIA_NOT_AVAILABLE"}}')
            return
        if mode == "missing":
            self._send(404, b'{"error":{"code":"MEDIA_NOT_FOUND"}}')
            return
        if mode == "unavailable":
            self._send(503, b'{"error":{"code":"OBJECT_STORE_UNAVAILABLE"}}')
            return
        if mode == "too_large":
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(10**9))
            self.end_headers()
            self.wfile.write(PNG)
            return
        if mode == "empty":
            self._send(200, b"", "image/png")
            return
        if mode == "wrong_type":
            self._send(200, PNG, "text/plain")
            return
        body = getattr(self.server, "body", PNG)
        self._send(200, body, "image/png")

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b""
        self.server.requests.append({"method": "POST", "path": self.path,
                                     "headers": dict(self.headers), "body": raw})
        if self.path != "/v1/chat/completions":
            self._send(404, b'{"error":{"code":"NOT_FOUND"}}')
            return
        mode = self.server.mode
        if mode == "unauthorized":
            self._send(401, b'{"error":{"code":"AUTH"}}')
            return
        if mode == "server_error":
            self._send(500, b'{"error":{"code":"UPSTREAM"}}')
            return
        if mode == "malformed":
            self._send(200, b"not-json")
            return
        if mode == "empty":
            self._send(200, b'{"choices":[{"message":{"content":""}}]}')
            return
        if mode == "no_model":
            self._send(200, b'{"choices":[{"message":{"content":"recognized"}}]}')
            return
        self._send(200, json.dumps({
            "model": "media-model",
            "choices": [{"message": {"content": "The image says: AINDY-D12-01"}}],
        }).encode())


class Loopback:
    def __init__(self, mode: str = "ok") -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.mode = mode
        self.server.requests = []
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    def __enter__(self) -> "Loopback":
        self.thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self.server.shutdown()
        self.server.server_close()

    @property
    def requests(self) -> list[dict]:
        return self.server.requests


def config(url: str, *, token: str | None = None) -> MediaUnderstandingConfig:
    return MediaUnderstandingConfig(endpoint=url.rstrip("/") + "/v1", model="media-model",
                                    token=token, timeout_seconds=5, max_bytes=1024 * 1024)


class ConfigTests(unittest.TestCase):
    def test_environment_config_and_validation(self) -> None:
        env = {
            "OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL": "http://127.0.0.1:9999/v1",
            "OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL": "vision-a",
            "OPEN_CINDY_MEDIA_UNDERSTANDING_TOKEN": "synthetic-token",
        }
        parsed = load_config({}, environ=env)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual((parsed.endpoint, parsed.model, parsed.token),
                         ("http://127.0.0.1:9999/v1", "vision-a", "synthetic-token"))
        self.assertNotIn("synthetic-token", repr(parsed))
        self.assertNotIn("synthetic-token", json.dumps(parsed.describe()))

    def test_missing_pair_and_private_endpoint_refusals(self) -> None:
        with self.assertRaises(MediaUnderstandingError) as error:
            load_config({}, environ={"OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL": "https://x.example"})
        self.assertEqual(error.exception.code, "MEDIA_UNDERSTANDING_CONFIG_INVALID")
        for url in ("http://192.168.1.10/v1", "http://example.com/v1", "https://user:pass@example.com/v1"):
            with self.assertRaises(MediaUnderstandingError):
                load_config({"media_understanding": {"base_url": url, "model": "vision"}}, environ={})

    def test_section_env_references_and_structure_validation(self) -> None:
        section = {
            "media_understanding": {
                "base_url_env": "VISION_BASE",
                "model_env": "VISION_MODEL",
                "credential_env": "VISION_TOKEN",
                "timeout_seconds": 17,
                "max_bytes": 2048,
            }
        }
        env = {"VISION_BASE": "https://vision.example/v1", "VISION_MODEL": "vision-b",
               "VISION_TOKEN": "synthetic"}
        parsed = load_config(section, environ=env)
        assert parsed is not None
        self.assertEqual((parsed.endpoint, parsed.model, parsed.timeout_seconds, parsed.max_bytes),
                         ("https://vision.example/v1", "vision-b", 17, 2048))
        check_only = load_config(section, environ={}, resolve_environment=False)
        assert check_only is not None
        self.assertEqual(check_only.model, "")
        for broken in (
            {"base_url": "https://vision.example", "model": "m", "extra": 1},
            {"base_url": "https://vision.example"},
            {"base_url": "https://vision.example", "model": "m", "timeout_seconds": 1},
            {"base_url": "https://vision.example", "model": "m", "max_bytes": 2},
            {"base_url": "https://vision.example", "model": "m", "base_url_env": "X"},
        ):
            with self.assertRaises(MediaUnderstandingError):
                load_config({"media_understanding": broken}, environ={})


class ImageBoundaryTests(unittest.TestCase):
    def test_image_descriptors_preserve_order_and_unavailable_items(self) -> None:
        message = {
            "content": [
                {"type": "text", "text": "look"},
                {"type": "media", "mediaId": "11111111-1111-4111-8111-111111111111", "caption": "one"},
                {"type": "media", "mediaId": "22222222-2222-4222-8222-222222222222"},
            ],
            "media": [{
                "mediaId": "11111111-1111-4111-8111-111111111111",
                "type": "image/png", "name": "one.png", "url": "http://127.0.0.1/x",
            }],
        }
        rows = image_descriptors(message)
        self.assertEqual([row["mediaId"] for row in rows],
                         ["11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"])
        self.assertEqual(rows[1]["error"], "MEDIA_UNAVAILABLE")

    def test_supported_signatures_and_type_mismatch(self) -> None:
        for body, declared in ((PNG, "image/png"), (JPEG, "image/jpeg"),
                               (GIF, "image/gif"), (WEBP, "image/webp")):
            self.assertEqual(_sniff_image_mime(body, declared), declared)
        with self.assertRaises(MediaUnderstandingError):
            _sniff_image_mime(JPEG, "image/png")
        with self.assertRaises(MediaUnderstandingError):
            _sniff_image_mime(PNG, "image/svg+xml")
        with Loopback("wrong_type") as server:
            with self.assertRaises(MediaUnderstandingError) as error:
                download_image(server.base_url + "/selfhost/media/room/id", config(server.base_url))
            self.assertEqual(error.exception.code, "MEDIA_UNSUPPORTED")

    def test_download_failures_are_categorized(self) -> None:
        for mode, code in (("forbidden", "MEDIA_FORBIDDEN"), ("missing", "MEDIA_NOT_FOUND"),
                           ("unavailable", "MEDIA_UNAVAILABLE"), ("redirect", "MEDIA_DOWNLOAD_FAILED")):
            with Loopback(mode) as server:
                with self.assertRaises(MediaUnderstandingError) as error:
                    download_image(server.base_url + "/selfhost/media/room/id", config(server.base_url))
                self.assertEqual(error.exception.code, code, mode)
        with Loopback("too_large") as server:
            with self.assertRaises(MediaUnderstandingError) as error:
                download_image(server.base_url + "/selfhost/media/room/id", config(server.base_url))
            self.assertEqual(error.exception.code, "MEDIA_TOO_LARGE")

    def test_describe_sends_image_data_and_returns_text(self) -> None:
        with Loopback("ok") as server:
            result = describe_images([{"data": PNG, "mime_type": "image/png", "name": "screen.png"}],
                                     QUESTION, config(server.base_url, token="synthetic-token"))
            self.assertEqual(result.text, "The image says: AINDY-D12-01")
            self.assertEqual(result.model, "media-model")
            request = server.requests[-1]
            self.assertEqual(request["headers"].get("Authorization"), "Bearer synthetic-token")
            payload = json.loads(request["body"])
            self.assertEqual(payload["model"], "media-model")
            text = payload["messages"][1]["content"][0]["text"]
            self.assertIn(QUESTION, text)
            self.assertIn("screen.png", text)
            self.assertEqual(payload["messages"][1]["content"][1]["type"], "image_url")
            self.assertTrue(payload["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,"))

    def test_describe_failures_are_safe(self) -> None:
        for mode, code in (("unauthorized", "MEDIA_UNDERSTANDING_AUTH"),
                           ("server_error", "MEDIA_UNDERSTANDING_UNAVAILABLE"),
                           ("malformed", "MEDIA_UNDERSTANDING_FAILED"),
                           ("empty", "MEDIA_UNDERSTANDING_EMPTY")):
            with Loopback(mode) as server:
                with self.assertRaises(MediaUnderstandingError) as error:
                    describe_images([{"data": PNG, "mime_type": "image/png", "name": "x.png"}],
                                    QUESTION, config(server.base_url, token="synthetic-token"))
                self.assertEqual(error.exception.code, code, mode)
                self.assertNotIn("synthetic-token", str(error.exception))

    def test_understand_message_requires_config_and_uses_grant(self) -> None:
        message = {
            "content": [{"type": "media", "mediaId": "11111111-1111-4111-8111-111111111111"}],
            "media": [{
                "mediaId": "11111111-1111-4111-8111-111111111111",
                "type": "image/png", "name": "one.png",
                "url": "http://127.0.0.1:1/selfhost/media/room/id",
            }],
        }
        with self.assertRaises(MediaUnderstandingError) as error:
            understand_message_images(message, QUESTION, None)
        self.assertEqual(error.exception.code, "MEDIA_UNDERSTANDING_UNAVAILABLE")
        with Loopback("unavailable") as server:
            message["media"][0]["url"] = server.base_url + "/selfhost/media/room/id"
            with self.assertRaises(MediaUnderstandingError) as error:
                understand_message_images(message, QUESTION, config(server.base_url))
            self.assertEqual(error.exception.code, "MEDIA_UNAVAILABLE")

    def test_understand_image_success_and_text_only(self) -> None:
        with Loopback("ok") as server:
            message = {
                "content": [{"type": "media", "mediaId": "11111111-1111-4111-8111-111111111111"}],
                "media": [{
                    "mediaId": "11111111-1111-4111-8111-111111111111",
                    "type": "image/png", "name": "one.png",
                    "url": server.base_url + "/selfhost/media/room/id",
                }],
            }
            result = understand_message_images(message, QUESTION, config(server.base_url))
            assert result is not None
            self.assertIn("AINDY-D12-01", result["text"])
            self.assertEqual(result["imageCount"], 1)
            self.assertEqual(result["images"][0]["name"], "one.png")
        text_only = {"content": [{"type": "text", "text": "hello"}]}
        self.assertIsNone(understand_message_images(text_only, "", None))


if __name__ == "__main__":
    unittest.main()
