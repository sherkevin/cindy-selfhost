#!/usr/bin/env python3
"""Integrated live verification for the BYOK model preview.

This test invokes ``selfhost/models/verify_model.py`` against a real native
Claude Code binary and a real configured provider.  It is skipped when no
provider configuration is available.

Configuration discovery:

* ``CINDY_MODEL_PREVIEW_SETTINGS``: private native settings JSON (model + env).
* otherwise ambient ``ANTHROPIC_BASE_URL`` plus exactly one credential in
  ``ANTHROPIC_AUTH_TOKEN`` / ``ANTHROPIC_API_KEY``.
* ``CINDY_MODEL_PREVIEW_MODEL`` overrides the model id.
* ``CINDY_MODEL_PREVIEW_BINARY`` overrides the native ``claude`` binary.
* ``CINDY_MODEL_PREVIEW_TMP`` places all temporary run data on a chosen disk.
* ``CINDY_MODEL_PREVIEW_EVIDENCE`` writes the sanitized report to that path.

Run from the repository root:

    python selfhost/tests/model_preview_live.py -v

The run makes three real model calls (health, tool action, resume) and four
loopback-only provider-error probes.  It never falls back to a default model.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
VERIFIER = ROOT / "selfhost" / "models" / "verify_model.py"
sys.path.insert(0, str(ROOT))

from selfhost.models.model_config import contains_secret  # noqa: E402

REQUIRED_CHECKS = (
    "health",
    "toolAction",
    "resume",
    "transcript",
    "providerError:unreachableEndpoints",
    "providerError:providerUnavailable",
    "providerError:credentialRejected",
    "providerError:modelUnavailable",
    "credentialLeakage",
)


def _temp_parent() -> Path:
    configured = os.environ.get("CINDY_MODEL_PREVIEW_TMP")
    if configured:
        parent = Path(configured)
        parent.mkdir(parents=True, exist_ok=True)
        return parent
    return Path(tempfile.gettempdir())


def _ambient_credentials() -> list[str]:
    values: list[str] = []
    for key in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"):
        value = os.environ.get(key)
        if value:
            values.append(value)
    return values


class _Context:
    def __init__(self) -> None:
        self.source: str = ""
        self.model: str = ""
        self.binary: str = ""
        self.args: list[str] = []
        self.credentials: list[str] = []


def _discover() -> _Context | None:
    context = _Context()
    settings = os.environ.get("CINDY_MODEL_PREVIEW_SETTINGS")
    model = os.environ.get("CINDY_MODEL_PREVIEW_MODEL")
    if settings:
        path = Path(settings).expanduser()
        if not path.is_file():
            raise unittest.SkipTest(f"CINDY_MODEL_PREVIEW_SETTINGS does not exist: {path}")
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise unittest.SkipTest(f"CINDY_MODEL_PREVIEW_SETTINGS is not readable JSON: {exc}") from None
        if not isinstance(document, dict):
            raise unittest.SkipTest("CINDY_MODEL_PREVIEW_SETTINGS must contain a JSON object")
        env_settings = document.get("env")
        if not isinstance(env_settings, dict):
            env_settings = {}
        model = model or document.get("model") or env_settings.get("ANTHROPIC_MODEL")
        context.source = "native-settings"
        context.args = ["--settings", str(path)]
        # A literal credential in the file is intentionally not read here; the
        # verifier scans it.  Only ambient credentials are independently rescanned.
        context.credentials = _ambient_credentials()
    elif os.environ.get("ANTHROPIC_BASE_URL") and _ambient_credentials():
        context.source = "ambient-env"
        context.args = ["--from-env"]
        model = model or os.environ.get("ANTHROPIC_MODEL")
        context.credentials = _ambient_credentials()
    else:
        return None
    if not model:
        raise unittest.SkipTest(
            "no model configured; set CINDY_MODEL_PREVIEW_MODEL or ANTHROPIC_MODEL"
        )
    context.model = str(model)
    binary = os.environ.get("CINDY_MODEL_PREVIEW_BINARY") or shutil.which("claude")
    if not binary:
        raise unittest.SkipTest("native Claude Code binary not found; set CINDY_MODEL_PREVIEW_BINARY")
    context.binary = os.path.abspath(os.path.expanduser(binary))
    return context


def _write_evidence(path: Path, evidence: dict[str, Any]) -> None:
    serialized = json.dumps(evidence, ensure_ascii=False, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(serialized, encoding="utf-8")


class ModelPreviewLiveTest(unittest.TestCase):
    context: _Context
    report: dict[str, Any]
    stdout: str = ""
    stderr: str = ""
    exit_code: int | None = None
    evidence_path: Path | None = None

    @classmethod
    def setUpClass(cls) -> None:
        context = _discover()
        if context is None:
            raise unittest.SkipTest(
                "no BYOK provider configured (need ANTHROPIC_BASE_URL plus a credential, "
                "or CINDY_MODEL_PREVIEW_SETTINGS)"
            )
        cls.context = context
        work_root = Path(tempfile.mkdtemp(prefix="model-preview-live-", dir=_temp_parent()))
        report_path = work_root / "report.json"
        evidence_target = os.environ.get("CINDY_MODEL_PREVIEW_EVIDENCE")
        cls.evidence_path = Path(evidence_target).expanduser() if evidence_target else None
        started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        command = [
            sys.executable,
            str(VERIFIER),
            *context.args,
            "--model",
            context.model,
            "--binary",
            context.binary,
            "--report",
            str(report_path),
            "--work-root",
            str(work_root),
        ]
        completed = subprocess.run(
            command,
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=900,
        )
        cls.exit_code = completed.returncode
        cls.stdout = completed.stdout or ""
        cls.stderr = completed.stderr or ""
        report: dict[str, Any] = {}
        try:
            report = json.loads(cls.stdout)
        except json.JSONDecodeError:
            report = {}
        cls.report = report
        finished = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        try:
            base_commit = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True, timeout=10
            ).strip()
        except (OSError, subprocess.SubprocessError):
            base_commit = None
        evidence = {
            "schemaVersion": 1,
            "test": "selfhost/tests/model_preview_live.py",
            "observedDate": time.strftime("%Y-%m-%d", time.gmtime()),
            "baseCommit": base_commit,
            "scope": (
                "One configured BYOK model through the native Claude Code headless CLI on Linux: "
                "health, one real Write tool action, same-session resume, transcript, and local "
                "loopback error probes. Not a provider-side identity attestation, not Codex/Pi "
                "model execution, and not desktop/mobile UI."
            ),
            "command": (
                "CINDY_MODEL_PREVIEW_MODEL=<model> "
                "CINDY_MODEL_PREVIEW_TMP=<data3-tmp> "
                "CINDY_MODEL_PREVIEW_EVIDENCE=<evidence.json> "
                "python selfhost/tests/model_preview_live.py -v"
            ),
            "startedAt": started,
            "finishedAt": finished,
            "configSource": context.source,
            "model": context.model,
            "nativeBinary": context.binary,
            "verifierSha256": hashlib.sha256(VERIFIER.read_bytes()).hexdigest(),
            "python": sys.version.split()[0],
            "exitCode": cls.exit_code,
            "report": report,
            "stderrSummary": cls.stderr.strip(),
        }
        if cls.evidence_path is not None:
            for secret in context.credentials:
                if contains_secret(json.dumps(evidence, ensure_ascii=False), [secret]):
                    raise AssertionError("credential would be written to evidence; refusing")
            _write_evidence(cls.evidence_path, evidence)
        cls._work_root = work_root

    @classmethod
    def tearDownClass(cls) -> None:
        work_root = getattr(cls, "_work_root", None)
        if work_root is not None:
            shutil.rmtree(work_root, ignore_errors=True)

    def _check(self, name: str) -> dict[str, Any]:
        for check in self.report.get("checks", []):
            if check.get("name") == name:
                return check
        self.fail(f"missing check {name!r}; exit={self.exit_code} stderr={self.stderr[:500]}")
        raise AssertionError("unreachable")

    def test_verifier_exit_code_and_overall_result(self) -> None:
        self.assertEqual(self.exit_code, 0, self.stderr[-1000:])
        self.assertTrue(self.report, "verifier did not emit a JSON report")
        self.assertTrue(self.report.get("ok"), json.dumps(self.report.get("checks"), ensure_ascii=False)[:1500])
        names = {check.get("name") for check in self.report.get("checks", [])}
        for required in REQUIRED_CHECKS:
            self.assertIn(required, names)

    def test_health_and_model_identity(self) -> None:
        check = self._check("health")
        self.assertTrue(check["ok"], check["detail"])
        self.assertTrue(check["detail"]["answerMatched"])
        identity = check["detail"]["modelIdentity"]
        self.assertIn(identity["match"], {"exact", "base"})
        self.assertEqual(identity["configuredModel"], self.context.model)
        self.assertTrue(identity["reportedModels"])

    def test_real_tool_action(self) -> None:
        check = self._check("toolAction")
        self.assertTrue(check["ok"], check["detail"])
        detail = check["detail"]
        self.assertEqual(detail["tool"], "Write")
        self.assertTrue(detail["toolTargetedNote"])
        self.assertTrue(detail["filePresent"])
        self.assertTrue(detail["fileContentMatches"])
        self.assertEqual(detail["permissionDenials"], 0)
        self.assertIn(detail["modelIdentity"]["match"], {"exact", "base"})
        self.assertTrue(detail["sessionId"])

    def test_resume_same_session_and_nonce(self) -> None:
        tool = self._check("toolAction")["detail"]
        check = self._check("resume")
        self.assertTrue(check["ok"], check["detail"])
        detail = check["detail"]
        self.assertTrue(detail["sameSession"])
        self.assertTrue(detail["nonceRecalled"])
        self.assertEqual(detail["sessionId"], tool["sessionId"])
        self.assertIn(detail["modelIdentity"]["match"], {"exact", "base"})
        transcript = self._check("transcript")
        self.assertTrue(transcript["ok"], transcript["detail"])
        self.assertTrue(transcript["detail"]["noncePresent"])
        self.assertTrue(transcript["detail"]["writeToolPresent"])

    def test_provider_error_paths(self) -> None:
        expectations = {
            "providerError:unreachableEndpoints": ("unavailable", None),
            "providerError:providerUnavailable": ("provider_unavailable", 503),
            "providerError:credentialRejected": ("auth", 401),
            "providerError:modelUnavailable": ("model_unavailable", 404),
        }
        for name, (category, status) in expectations.items():
            check = self._check(name)
            self.assertTrue(check["ok"], check["detail"])
            self.assertEqual(check["detail"]["category"], category)
            if status is not None:
                self.assertEqual(check["detail"]["status"], status)
        self.assertTrue(self._check("providerError:modelUnavailable")["detail"]["reselectHint"])

    def test_credentials_absent_from_all_output(self) -> None:
        check = self._check("credentialLeakage")
        self.assertTrue(check["ok"], check["detail"])
        self.assertEqual(check["detail"]["occurrences"], 0)
        self.assertFalse(check["detail"]["rawOutputsStored"])
        blob = self.stdout + "\n" + self.stderr
        for secret in self.context.credentials:
            self.assertFalse(contains_secret(blob, [secret]), "credential appeared in verifier output")
        self.assertNotIn("ANTHROPIC_AUTH_TOKEN=", blob)
        self.assertNotIn("ANTHROPIC_API_KEY=", blob)
        isolation = self.report.get("isolation", {})
        self.assertFalse(isolation.get("credentialWrittenToDisk"))
        self.assertTrue(isolation.get("freshClaudeConfigDir"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
