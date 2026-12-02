#!/usr/bin/env python3
"""Live end-to-end test of the reusable models interface.

The test uses the already-authorized ambient BYOK gateway.  It creates a
private profile directory outside Git, calls the stable ``model_cli.py``
interface for list/show/resolve/start/resume, verifies a real ``Write`` tool
action and same-session resume, then checks explicit configuration rejection
and credential redaction against a loopback 401 mock.

Skipped when no authorized provider is configured.  Run from the repository
root:

    CINDY_MODEL_PREVIEW_MODEL='<model>' \
    CINDY_MODEL_PREVIEW_TMP=<data3-tmp> \
    CINDY_MODEL_PREVIEW_EVIDENCE=selfhost/tests/model_preview_interface_20261202.json \
    python selfhost/tests/model_preview_interface.py -v
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "selfhost" / "models" / "model_cli.py"
sys.path.insert(0, str(ROOT))

from selfhost.models.model_config import contains_secret  # noqa: E402

PROFILE_ID = "deepseek-preview"


def _temp_parent() -> Path:
    configured = os.environ.get("CINDY_MODEL_PREVIEW_TMP")
    if configured:
        parent = Path(configured)
        parent.mkdir(parents=True, exist_ok=True)
        return parent
    return Path(tempfile.gettempdir())


def _ambient_credentials() -> list[str]:
    return [
        value
        for value in (os.environ.get("ANTHROPIC_AUTH_TOKEN"), os.environ.get("ANTHROPIC_API_KEY"))
        if value
    ]


def _discover() -> dict[str, str] | None:
    base_url = os.environ.get("ANTHROPIC_BASE_URL")
    credentials = _ambient_credentials()
    model = os.environ.get("CINDY_MODEL_PREVIEW_MODEL") or os.environ.get("ANTHROPIC_MODEL")
    if not base_url or not credentials or not model:
        return None
    binary = os.environ.get("CINDY_MODEL_PREVIEW_BINARY") or shutil.which("claude")
    if not binary:
        raise unittest.SkipTest("native Claude Code binary not found")
    return {
        "baseUrl": base_url,
        "model": model,
        "binary": os.path.abspath(os.path.expanduser(binary)),
    }


def _clean_answer(text: str) -> str:
    value = (text or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'`":
        value = value[1:-1].strip()
    if value.endswith("."):
        value = value[:-1].strip()
    return value


def _write_profile(config_dir: Path, profile_id: str, document: dict[str, Any], *, mode: int = 0o600) -> Path:
    path = config_dir / f"{profile_id}.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    os.chmod(path, mode)
    return path


def _base_profile(model: str) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "id": PROFILE_ID,
        "name": "Authorized DeepSeek preview",
        "engine": "claude-code",
        "providerId": "deepseek-authorized",
        "providerName": "Authorized DeepSeek gateway",
        "model": model,
        "allowedModels": [model],
        "env": {
            "ANTHROPIC_BASE_URL": os.environ["ANTHROPIC_BASE_URL"],
            "ANTHROPIC_AUTH_TOKEN": "${ANTHROPIC_AUTH_TOKEN}",
        },
    }


class _401Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args: Any) -> None:
        return

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        try:
            length = int(self.headers.get("Content-Length", 0))
        except (TypeError, ValueError):
            length = 0
        if length > 0:
            self.rfile.read(min(length, 1_000_000))
        self.server.requests += 1
        payload = json.dumps(
            {
                "type": "error",
                "error": {"type": "authentication_error", "message": "invalid api key"},
            }
        ).encode("utf-8")
        self.send_response(401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class ModelInterfaceLiveTest(unittest.TestCase):
    info: dict[str, str]
    root: Path
    config_dir: Path
    state_dir: Path
    first: dict[str, Any]
    second: dict[str, Any]
    nonce: str
    checks: dict[str, Any]

    @classmethod
    def setUpClass(cls) -> None:
        discovered = _discover()
        if discovered is None:
            raise unittest.SkipTest(
                "no authorized provider configured (need ANTHROPIC_BASE_URL, a credential and a model)"
            )
        cls.info = discovered
        cls.root = Path(tempfile.mkdtemp(prefix="model-interface-", dir=_temp_parent()))
        os.chmod(cls.root, 0o700)
        cls.config_dir = cls.root / "profiles"
        cls.config_dir.mkdir(mode=0o700)
        os.chmod(cls.config_dir, 0o700)
        _write_profile(cls.config_dir, PROFILE_ID, _base_profile(discovered["model"]))
        cls.state_dir = cls.root / "state"
        cls.checks = {}
        cls.nonce = "INTERFACE_" + uuid.uuid4().hex.upper()
        try:
            cls._run_flow()
        except BaseException:
            # Keep no private profile behind on failure; evidence is only written
            # from the sanitized check payload.
            shutil.rmtree(cls.root, ignore_errors=True)
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(getattr(cls, "root", Path("/nonexistent")), ignore_errors=True)

    @classmethod
    def _env(cls, *, with_credential: bool = True) -> dict[str, str]:
        env = dict(os.environ)
        if not with_credential:
            for key in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"):
                env.pop(key, None)
        return env

    @classmethod
    def _cli(
        cls,
        args: list[str],
        *,
        env: dict[str, str] | None = None,
        stdin: str | None = None,
        timeout: float = 300,
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            cwd=str(ROOT),
            env=env or cls._env(),
            input=stdin,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    @classmethod
    def _run_flow(cls) -> None:
        model = cls.info["model"]
        common = ["--config-dir", str(cls.config_dir), "--binary", cls.info["binary"]]
        forbidden = list(_ambient_credentials())
        parsed = urllib.parse.urlsplit(cls.info["baseUrl"])
        endpoint_origin = f"{parsed.scheme}://{parsed.netloc}"

        def assert_clean(text: str) -> None:
            for secret in forbidden:
                assert secret not in text, "credential leaked to interface output"
            assert endpoint_origin not in text, "endpoint origin leaked to interface output"

        listed = cls._cli(["list", *common])
        assert listed.returncode == 0, listed.stderr[-500:]
        listing = json.loads(listed.stdout)
        assert listing["profiles"][0]["id"] == PROFILE_ID
        assert_clean(listed.stdout + listed.stderr)
        cls.checks["list"] = {"ok": True, "profiles": [PROFILE_ID]}

        shown = cls._cli(["show", "--profile", PROFILE_ID, *common])
        assert shown.returncode == 0, shown.stderr[-500:]
        assert json.loads(shown.stdout)["profile"]["model"] == model
        assert_clean(shown.stdout + shown.stderr)

        resolved = cls._cli(["resolve", "--profile", PROFILE_ID, "--model", model, *common])
        assert resolved.returncode == 0, resolved.stderr[-500:]
        selection = json.loads(resolved.stdout)["selection"]
        assert selection["model"] == model and selection["engine"] == "claude-code"
        assert_clean(resolved.stdout + resolved.stderr)
        cls.checks["resolve"] = {"ok": True, "model": model}

        start_prompt = (
            f"Use the Write tool exactly once to create the file note.txt in the current "
            f"working directory. The file content must be exactly {cls.nonce} (no newline). "
            "After the file is written, reply with exactly TOOL_OK."
        )
        started = cls._cli(
            [
                "start",
                "--profile",
                PROFILE_ID,
                "--state-dir",
                str(cls.state_dir),
                "--prompt-file",
                "-",
                "--tools",
                "Write",
                "--model",
                model,
                *common,
            ],
            stdin=start_prompt,
        )
        assert started.returncode == 0, started.stderr[-1000:]
        cls.first = json.loads(started.stdout)
        assert_clean(started.stdout + started.stderr)
        first_result = cls.first["result"]
        session_id = first_result["sessionId"]
        uuid.UUID(session_id)
        assert first_result["modelIdentity"]["match"] in {"exact", "base"}
        assert any(call.get("name") == "Write" for call in first_result["toolCalls"])
        note = cls.state_dir / "workspace" / "note.txt"
        assert note.is_file(), "real Write tool action did not create note.txt"
        assert note.read_text(encoding="utf-8").strip() == cls.nonce
        cls.checks["start"] = {
            "ok": True,
            "sessionId": session_id,
            "modelIdentity": first_result["modelIdentity"]["match"],
            "toolCalls": [call.get("name") for call in first_result["toolCalls"]],
            "fileContentMatches": True,
            "fileSha256": hashlib.sha256(note.read_bytes()).hexdigest(),
            "transcriptFound": bool(first_result.get("transcriptFound")),
        }

        resumed = cls._cli(
            [
                "resume",
                "--profile",
                PROFILE_ID,
                "--session-id",
                session_id,
                "--state-dir",
                str(cls.state_dir),
                "--prompt-file",
                "-",
                "--model",
                model,
                *common,
            ],
            stdin="Reply with the exact text that was written to note.txt, and nothing else.",
        )
        assert resumed.returncode == 0, resumed.stderr[-1000:]
        cls.second = json.loads(resumed.stdout)
        assert_clean(resumed.stdout + resumed.stderr)
        second_result = cls.second["result"]
        assert second_result["sessionId"] == session_id
        recalled = _clean_answer(second_result["text"]) == cls.nonce
        assert recalled
        assert second_result["modelIdentity"]["match"] in {"exact", "base"}
        cls.checks["resume"] = {
            "ok": True,
            "sameSession": second_result["sessionId"] == session_id,
            "nonceRecalled": recalled,
            "modelIdentity": second_result["modelIdentity"]["match"],
            "transcriptSha256": second_result.get("transcriptSha256"),
        }

        rejected = cls._cli(
            [
                "resolve",
                "--profile",
                PROFILE_ID,
                "--model",
                "not-an-allowed-model",
                *common,
            ]
        )
        assert rejected.returncode == 2, rejected.stderr[-500:]
        rejected_error = json.loads(rejected.stderr)["error"]
        assert rejected_error["code"] == "MODEL_NOT_ALLOWED"
        assert_clean(rejected.stdout + rejected.stderr)
        cls.checks["modelNotAllowed"] = {"ok": True, "code": rejected_error["code"]}

        insecure = cls.config_dir / "insecure-profile.json"
        insecure_document = _base_profile(model)
        insecure_document["id"] = "insecure-profile"
        _write_profile(cls.config_dir, "insecure-profile", insecure_document, mode=0o644)
        insecure_result = cls._cli(
            ["show", "--profile", "insecure-profile", *common]
        )
        assert insecure_result.returncode == 2, insecure_result.stderr[-500:]
        insecure_error = json.loads(insecure_result.stderr)["error"]
        assert insecure_error["code"] == "PROFILE_INSECURE"
        assert_clean(insecure_result.stdout + insecure_result.stderr)
        cls.checks["insecureProfile"] = {"ok": True, "code": insecure_error["code"]}

        missing = cls._cli(
            ["resolve", "--profile", PROFILE_ID, *common], env=cls._env(with_credential=False)
        )
        assert missing.returncode == 2, missing.stderr[-500:]
        missing_error = json.loads(missing.stderr)["error"]
        assert missing_error["code"] == "CREDENTIAL_MISSING"
        assert_clean(missing.stdout + missing.stderr)
        cls.checks["missingCredential"] = {"ok": True, "code": missing_error["code"]}

        # Credential-redaction check: a literal fake key and a loopback 401.
        fake_secret = "preview-literal-secret-" + uuid.uuid4().hex
        mock = ThreadingHTTPServer(("127.0.0.1", 0), _401Handler)
        mock.requests = 0
        thread = threading.Thread(target=mock.serve_forever, daemon=True)
        thread.start()
        try:
            bad_document = _base_profile(model)
            bad_document["id"] = "bad-credential"
            bad_document["name"] = "Loopback rejected credential"
            bad_document["env"] = {
                "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{mock.server_port}",
                "ANTHROPIC_AUTH_TOKEN": "${PREVIEW_SYNTHETIC_KEY}",
            }
            _write_profile(cls.config_dir, "bad-credential", bad_document)
            bad_env = cls._env()
            bad_env["PREVIEW_SYNTHETIC_KEY"] = fake_secret
            bad = cls._cli(
                [
                    "start",
                    "--profile",
                    "bad-credential",
                    "--state-dir",
                    str(cls.root / "bad-state"),
                    "--prompt-file",
                    "-",
                    "--max-retries",
                    "0",
                    *common,
                ],
                stdin="Say hello.",
                timeout=60,
                env=bad_env,
            )
            assert bad.returncode == 3, bad.stderr[-1000:]
            bad_error = json.loads(bad.stderr)["error"]
            assert bad_error["code"] == "AUTH_REJECTED", bad_error
            assert fake_secret not in bad.stdout + bad.stderr
            assert mock.requests >= 1
            cls.checks["authRejectedRedaction"] = {
                "ok": True,
                "code": bad_error["code"],
                "status": bad_error["status"],
                "credentialAbsent": True,
                "mockRequests": mock.requests,
            }
        finally:
            mock.shutdown()
            mock.server_close()

        cls._write_evidence()

    @classmethod
    def _write_evidence(cls) -> None:
        target = os.environ.get("CINDY_MODEL_PREVIEW_EVIDENCE")
        if not target:
            return
        path = Path(target).expanduser()
        try:
            base_commit = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True, timeout=10
            ).strip()
        except (OSError, subprocess.SubprocessError):
            base_commit = None
        evidence = {
            "schemaVersion": 1,
            "test": "selfhost/tests/model_preview_interface.py",
            "observedDate": time.strftime("%Y-%m-%d", time.gmtime()),
            "baseCommit": base_commit,
            "interfaceVersion": 1,
            "configSource": "ambient-env",
            "model": cls.info["model"],
            "scope": (
                "One configured model through the stable model_cli.py interface on Linux: "
                "list/show/resolve, one real Write tool action, same-session resume, model "
                "identity, explicit configuration rejection and loopback credential redaction. "
                "Not a UI/desktop/mobile run and not a provider-side identity attestation."
            ),
            "command": (
                "CINDY_MODEL_PREVIEW_MODEL=<model> CINDY_MODEL_PREVIEW_TMP=<data3-tmp> "
                "CINDY_MODEL_PREVIEW_EVIDENCE=<evidence.json> "
                "python selfhost/tests/model_preview_interface.py -v"
            ),
            "checks": cls.checks,
        }
        serialized = json.dumps(evidence, ensure_ascii=False, indent=2) + "\n"
        # The evidence file is versioned: refuse to write a credential or the
        # private endpoint origin into it.
        for secret in _ambient_credentials():
            if secret in serialized:
                raise AssertionError("refusing to write a credential to evidence")
        parsed = urllib.parse.urlsplit(cls.info["baseUrl"])
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin in serialized:
            raise AssertionError("refusing to write the private endpoint origin to evidence")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(serialized, encoding="utf-8")
        os.chmod(path, 0o600)

    def test_interface_checks_recorded(self) -> None:
        expected = {
            "list",
            "resolve",
            "start",
            "resume",
            "modelNotAllowed",
            "insecureProfile",
            "missingCredential",
            "authRejectedRedaction",
        }
        self.assertEqual(set(self.checks), expected)
        self.assertTrue(all(item.get("ok") for item in self.checks.values()))

    def test_real_tool_and_resume(self) -> None:
        self.assertEqual(self.first["schemaVersion"], 1)
        self.assertEqual(self.first["interfaceVersion"], 1)
        self.assertEqual(self.checks["start"]["modelIdentity"], "exact")
        self.assertIn("Write", self.checks["start"]["toolCalls"])
        self.assertTrue(self.checks["resume"]["sameSession"])
        self.assertTrue(self.checks["resume"]["nonceRecalled"])
        self.assertIn(self.checks["resume"]["modelIdentity"], {"exact", "base"})

    def test_no_credentials_or_endpoint_in_outputs(self) -> None:
        for payload in (self.first, self.second):
            text = json.dumps(payload)
            for secret in _ambient_credentials():
                self.assertNotIn(secret, text)
        self.assertTrue(self.checks["authRejectedRedaction"]["credentialAbsent"])

    def test_config_rejections_are_explicit(self) -> None:
        self.assertEqual(self.checks["modelNotAllowed"]["code"], "MODEL_NOT_ALLOWED")
        self.assertEqual(self.checks["insecureProfile"]["code"], "PROFILE_INSECURE")
        self.assertEqual(self.checks["missingCredential"]["code"], "CREDENTIAL_MISSING")


if __name__ == "__main__":
    unittest.main(verbosity=2)
