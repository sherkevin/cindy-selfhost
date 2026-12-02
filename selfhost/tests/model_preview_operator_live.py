#!/usr/bin/env python3
"""Live operator launch/restart test on the already-authorized gateway.

Creates a private, environment-reference-only profile under a data3 temp
directory (never the operator's real config), launches a native Claude Code
session with a real Write action, restarts it in a fresh CLI process, and
checks missing environment handling, exact model pinning, profile isolation,
credential redaction and secret-free generated artifacts.

Skipped when no authorized provider is configured.  Run from repo root:

    CINDY_MODEL_PREVIEW_MODEL='<model>' \
    CINDY_MODEL_PREVIEW_TMP=<data3-tmp> \
    CINDY_MODEL_PREVIEW_EVIDENCE=selfhost/tests/model_preview_operator_20261202.json \
    python selfhost/tests/model_preview_operator_live.py -v
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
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

PROFILE_ID = "deepseek-operator-preview"
OTHER_PROFILE_ID = "deepseek-other-preview"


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
    model = os.environ.get("CINDY_MODEL_PREVIEW_MODEL") or os.environ.get("ANTHROPIC_MODEL")
    if not base_url or not _ambient_credentials() or not model:
        return None
    binary = os.environ.get("CINDY_MODEL_PREVIEW_BINARY") or shutil.which("claude")
    if not binary:
        raise unittest.SkipTest("native Claude Code binary not found")
    return {"baseUrl": base_url, "model": model, "binary": os.path.abspath(os.path.expanduser(binary))}


def _clean_answer(text: str) -> str:
    value = (text or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'`":
        value = value[1:-1].strip()
    if value.endswith("."):
        value = value[:-1].strip()
    return value


def _profile_document(
    profile_id: str,
    *,
    base_url: str,
    model: str,
    credential: str = "${ANTHROPIC_AUTH_TOKEN}",
    name: str,
) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "id": profile_id,
        "name": name,
        "engine": "claude-code",
        "providerId": "deepseek-authorized",
        "providerName": "Authorized DeepSeek gateway",
        "model": model,
        "modelMatch": "exact",
        "allowedModels": [model],
        "env": {
            "ANTHROPIC_BASE_URL": base_url,
            "ANTHROPIC_AUTH_TOKEN": credential,
        },
    }


def _write_profile(config_dir: Path, profile_id: str, document: dict[str, Any], *, mode: int = 0o600) -> Path:
    path = config_dir / f"{profile_id}.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    os.chmod(path, mode)
    return path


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


class OperatorLiveTest(unittest.TestCase):
    info: dict[str, str]
    root: Path
    config_dir: Path
    state_dir: Path
    checks: dict[str, Any]
    nonce: str

    @classmethod
    def setUpClass(cls) -> None:
        discovered = _discover()
        if discovered is None:
            raise unittest.SkipTest(
                "no authorized provider configured (need ANTHROPIC_BASE_URL, a credential and a model)"
            )
        cls.info = discovered
        cls.root = Path(tempfile.mkdtemp(prefix="operator-live-", dir=_temp_parent()))
        os.chmod(cls.root, 0o700)
        cls.config_dir = cls.root / "profiles"
        cls.config_dir.mkdir(mode=0o700)
        os.chmod(cls.config_dir, 0o700)
        _write_profile(
            cls.config_dir,
            PROFILE_ID,
            _profile_document(
                PROFILE_ID,
                base_url=discovered["baseUrl"],
                model=discovered["model"],
                name="Authorized DeepSeek operator preview",
            ),
        )
        cls.state_dir = cls.root / "state"
        cls.checks = {}
        cls.nonce = "OPERATOR_" + uuid.uuid4().hex.upper()
        try:
            cls._run_flow()
        except BaseException:
            shutil.rmtree(cls.root, ignore_errors=True)
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(getattr(cls, "root", Path("/nonexistent")), ignore_errors=True)

    @classmethod
    def _env(cls, *, with_credential: bool = True, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = dict(os.environ)
        if not with_credential:
            for key in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"):
                env.pop(key, None)
        if extra:
            env.update(extra)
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
        credentials = list(_ambient_credentials())
        parsed = urllib.parse.urlsplit(cls.info["baseUrl"])
        endpoint_origin = f"{parsed.scheme}://{parsed.netloc}"

        def assert_clean(text: str) -> None:
            for secret in credentials:
                assert secret not in text, "credential leaked to interface output"
            assert endpoint_origin not in text, "endpoint origin leaked to interface output"

        profile_text = (cls.config_dir / f"{PROFILE_ID}.json").read_text(encoding="utf-8")
        assert "${ANTHROPIC_AUTH_TOKEN}" in profile_text
        for secret in credentials:
            assert secret not in profile_text
        cls.checks["profileEnvRefOnly"] = {"ok": True, "literalCredentialPresent": False}

        listed = cls._cli(["list", *common])
        assert listed.returncode == 0, listed.stderr[-500:]
        listing = json.loads(listed.stdout)
        assert listing["profiles"][0]["modelMatch"] == "exact"
        assert listing["profiles"][0]["allowedModels"] == [model]
        assert_clean(listed.stdout + listed.stderr)
        cls.checks["list"] = {"ok": True, "modelMatch": "exact"}

        resolved = cls._cli(["resolve", "--profile", PROFILE_ID, "--model", model, *common])
        assert resolved.returncode == 0, resolved.stderr[-500:]
        assert json.loads(resolved.stdout)["selection"]["model"] == model
        assert_clean(resolved.stdout + resolved.stderr)
        cls.checks["resolveExact"] = {"ok": True}

        suffixless = cls._cli(
            ["resolve", "--profile", PROFILE_ID, "--model", model.removesuffix("[1m]"), *common]
        )
        assert suffixless.returncode == 2, suffixless.stderr[-500:]
        suffixless_error = json.loads(suffixless.stderr)["error"]
        assert suffixless_error["code"] == "MODEL_NOT_ALLOWED", suffixless_error
        assert_clean(suffixless.stdout + suffixless.stderr)
        cls.checks["exactPinRejectsSuffixless"] = {"ok": True, "code": suffixless_error["code"]}

        launch_prompt = (
            f"Use the Write tool exactly once to create the file note.txt in the current "
            f"working directory. The file content must be exactly {cls.nonce} (no newline). "
            "After the file is written, reply with exactly TOOL_OK."
        )
        launched = cls._cli(
            [
                "launch",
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
            stdin=launch_prompt,
        )
        assert launched.returncode == 0, launched.stderr[-1000:]
        assert_clean(launched.stdout + launched.stderr)
        launch_payload = json.loads(launched.stdout)
        first = launch_payload["result"]
        session_id = first["sessionId"]
        uuid.UUID(session_id)
        assert first["modelIdentity"]["match"] == "exact"
        assert any(call.get("name") == "Write" for call in first["toolCalls"])
        note = cls.state_dir / "workspace" / "note.txt"
        assert note.is_file() and note.read_text(encoding="utf-8").strip() == cls.nonce
        record_path = cls.state_dir / "launch.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        assert record["sessionId"] == session_id
        assert record["operationCount"] == 1 and record["lastOperation"] == "launch"
        assert stat_mode(record_path) == 0o600
        cls._scan_artifacts(credentials, endpoint_origin)
        cls.checks["launch"] = {
            "ok": True,
            "sessionId": session_id,
            "modelIdentity": first["modelIdentity"]["match"],
            "toolCalls": [call.get("name") for call in first["toolCalls"]],
            "fileContentMatches": True,
            "fileSha256": hashlib.sha256(note.read_bytes()).hexdigest(),
            "artifactCredentialOccurrences": first["artifacts"]["credentialOccurrences"],
            "recordOperationCount": record["operationCount"],
            "recordMode0600": stat_mode(record_path) == 0o600,
        }

        restarted = cls._cli(
            [
                "restart",
                "--profile",
                PROFILE_ID,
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
        assert restarted.returncode == 0, restarted.stderr[-1000:]
        assert_clean(restarted.stdout + restarted.stderr)
        restart_payload = json.loads(restarted.stdout)
        second = restart_payload["result"]
        recalled = _clean_answer(second["text"]) == cls.nonce
        assert second["sessionId"] == session_id
        assert recalled
        assert second["modelIdentity"]["match"] == "exact"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        assert record["sessionId"] == session_id
        assert record["operationCount"] == 2 and record["lastOperation"] == "restart"
        cls._scan_artifacts(credentials, endpoint_origin)
        cls.checks["restart"] = {
            "ok": True,
            "sameSession": second["sessionId"] == session_id,
            "nonceRecalled": recalled,
            "modelIdentity": second["modelIdentity"]["match"],
            "recordOperationCount": record["operationCount"],
            "transcriptSha256": second.get("transcriptSha256"),
        }

        missing_state = cls.root / "missing-env-state"
        missing = cls._cli(
            [
                "launch",
                "--profile",
                PROFILE_ID,
                "--state-dir",
                str(missing_state),
                "--prompt-file",
                "-",
                *common,
            ],
            stdin="hello",
            env=cls._env(with_credential=False),
        )
        assert missing.returncode == 2, missing.stderr[-500:]
        missing_error = json.loads(missing.stderr)["error"]
        assert missing_error["code"] == "CREDENTIAL_MISSING", missing_error
        assert not (missing_state / "launch.json").exists()
        assert not (missing_state / "route.json").exists()
        cls.checks["missingEnv"] = {"ok": True, "code": missing_error["code"], "noStateArtifacts": True}

        literal_secret = "preview-literal-secret-" + uuid.uuid4().hex
        literal_doc = _profile_document(
            "literal-preview",
            base_url=cls.info["baseUrl"],
            model=model,
            credential=literal_secret,
            name="Literal credential rejection",
        )
        _write_profile(cls.config_dir, "literal-preview", literal_doc)
        literal = cls._cli(["show", "--profile", "literal-preview", *common])
        assert literal.returncode == 2, literal.stderr[-500:]
        literal_error = json.loads(literal.stderr)["error"]
        assert literal_error["code"] == "PROFILE_INSECURE", literal_error
        assert literal_secret not in literal.stdout + literal.stderr
        cls.checks["literalProfileRejected"] = {
            "ok": True,
            "code": literal_error["code"],
            "credentialAbsent": True,
        }

        _write_profile(
            cls.config_dir,
            OTHER_PROFILE_ID,
            _profile_document(
                OTHER_PROFILE_ID,
                base_url=cls.info["baseUrl"],
                model=model,
                name="Different profile id",
            ),
        )
        isolated = cls._cli(
            [
                "restart",
                "--profile",
                OTHER_PROFILE_ID,
                "--state-dir",
                str(cls.state_dir),
                "--prompt-file",
                "-",
                *common,
            ],
            stdin="continue",
        )
        assert isolated.returncode == 3, isolated.stderr[-500:]
        isolated_error = json.loads(isolated.stderr)["error"]
        assert isolated_error["code"] == "LAUNCH_PROFILE_MISMATCH", isolated_error
        assert_clean(isolated.stdout + isolated.stderr)
        cls.checks["profileIsolation"] = {"ok": True, "code": isolated_error["code"]}

        synthetic_secret = "preview-synthetic-" + uuid.uuid4().hex
        mock = ThreadingHTTPServer(("127.0.0.1", 0), _401Handler)
        mock.requests = 0
        thread = threading.Thread(target=mock.serve_forever, daemon=True)
        thread.start()
        try:
            _write_profile(
                cls.config_dir,
                "loopback-401",
                {
                    "schemaVersion": 1,
                    "id": "loopback-401",
                    "name": "Loopback rejected credential",
                    "engine": "claude-code",
                    "model": model,
                    "modelMatch": "exact",
                    "allowedModels": [model],
                    "env": {
                        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{mock.server_port}",
                        "ANTHROPIC_AUTH_TOKEN": "${PREVIEW_SYNTHETIC_KEY}",
                    },
                },
            )
            rejected = cls._cli(
                [
                    "launch",
                    "--profile",
                    "loopback-401",
                    "--state-dir",
                    str(cls.root / "loopback-state"),
                    "--prompt-file",
                    "-",
                    "--max-retries",
                    "0",
                    *common,
                ],
                stdin="Say hello.",
                timeout=60,
                env=cls._env(extra={"PREVIEW_SYNTHETIC_KEY": synthetic_secret}),
            )
            assert rejected.returncode == 3, rejected.stderr[-1000:]
            rejected_error = json.loads(rejected.stderr)["error"]
            assert rejected_error["code"] == "AUTH_REJECTED", rejected_error
            assert synthetic_secret not in rejected.stdout + rejected.stderr
            assert mock.requests >= 1
            cls.checks["authRejectedRedaction"] = {
                "ok": True,
                "code": rejected_error["code"],
                "status": rejected_error["status"],
                "credentialAbsent": True,
                "mockRequests": mock.requests,
            }
        finally:
            mock.shutdown()
            mock.server_close()

        cls._write_evidence()

    @classmethod
    def _scan_artifacts(cls, credentials: list[str], endpoint_origin: str) -> None:
        for path in cls.state_dir.rglob("*"):
            if not path.is_file() or path.is_symlink():
                continue
            data = path.read_bytes()
            for secret in credentials:
                assert secret.encode() not in data, f"credential found in artifact {path.name}"
            assert endpoint_origin.encode() not in data, f"endpoint found in artifact {path.name}"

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
            "test": "selfhost/tests/model_preview_operator_live.py",
            "observedDate": time.strftime("%Y-%m-%d", time.gmtime()),
            "baseCommit": base_commit,
            "interfaceVersion": 1,
            "configSource": "ambient-env",
            "credentialMode": "environment-reference-only",
            "model": cls.info["model"],
            "scope": (
                "One authorized gateway model through the operator launch/restart CLI on Linux: "
                "real Write action, same-session restart in a fresh process, exact model pin, "
                "missing environment, profile isolation, literal-profile rejection and loopback "
                "credential redaction. The profile contains only ${ANTHROPIC_AUTH_TOKEN}; no "
                "credential or endpoint origin is written to evidence or state artifacts."
            ),
            "command": (
                "CINDY_MODEL_PREVIEW_MODEL=<model> CINDY_MODEL_PREVIEW_TMP=<data3-tmp> "
                "CINDY_MODEL_PREVIEW_EVIDENCE=<evidence.json> "
                "python selfhost/tests/model_preview_operator_live.py -v"
            ),
            "checks": cls.checks,
        }
        serialized = json.dumps(evidence, ensure_ascii=False, indent=2) + "\n"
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

    def test_operator_checks_recorded(self) -> None:
        expected = {
            "profileEnvRefOnly",
            "list",
            "resolveExact",
            "exactPinRejectsSuffixless",
            "launch",
            "restart",
            "missingEnv",
            "literalProfileRejected",
            "profileIsolation",
            "authRejectedRedaction",
        }
        self.assertEqual(set(self.checks), expected)
        self.assertTrue(all(item.get("ok") for item in self.checks.values()))

    def test_real_tool_and_restart(self) -> None:
        self.assertEqual(self.checks["launch"]["modelIdentity"], "exact")
        self.assertIn("Write", self.checks["launch"]["toolCalls"])
        self.assertTrue(self.checks["restart"]["sameSession"])
        self.assertTrue(self.checks["restart"]["nonceRecalled"])
        self.assertEqual(self.checks["restart"]["recordOperationCount"], 2)
        self.assertTrue(self.checks["launch"]["recordMode0600"])

    def test_environment_and_isolation_errors(self) -> None:
        self.assertEqual(self.checks["missingEnv"]["code"], "CREDENTIAL_MISSING")
        self.assertTrue(self.checks["missingEnv"]["noStateArtifacts"])
        self.assertEqual(self.checks["profileIsolation"]["code"], "LAUNCH_PROFILE_MISMATCH")
        self.assertEqual(self.checks["exactPinRejectsSuffixless"]["code"], "MODEL_NOT_ALLOWED")

    def test_redaction_and_credentials(self) -> None:
        self.assertEqual(self.checks["literalProfileRejected"]["code"], "PROFILE_INSECURE")
        self.assertTrue(self.checks["literalProfileRejected"]["credentialAbsent"])
        self.assertEqual(self.checks["authRejectedRedaction"]["code"], "AUTH_REJECTED")
        self.assertTrue(self.checks["authRejectedRedaction"]["credentialAbsent"])
        self.assertGreaterEqual(self.checks["authRejectedRedaction"]["mockRequests"], 1)


def stat_mode(path: Path) -> int:
    return os.stat(path).st_mode & 0o777


if __name__ == "__main__":
    unittest.main(verbosity=2)
