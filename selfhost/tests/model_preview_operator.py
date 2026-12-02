#!/usr/bin/env python3
"""Operator launch/restart, strict pin, isolation and artifact tests.

Offline only: synthetic credentials and a fake native runner.  No provider is
contacted and no existing private config directory is read.

Run from the repository root:

    python selfhost/tests/model_preview_operator.py -v
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from selfhost.models import model_config as mc  # noqa: E402
from selfhost.models import native_claude as nc  # noqa: E402
from selfhost.models.service import ModelService  # noqa: E402

SECRET = "tok_OperatorTest+/=4e8a1f"
MODEL = "tencent-cloud/deepseek-v4.1-flash-1017[1m]"
BASE_URL = "https://operator.invalid/anthropic"
CLI = ROOT / "selfhost" / "models" / "model_cli.py"


def _temp_parent() -> str:
    parent = os.environ.get("CINDY_MODEL_PREVIEW_TMP")
    if parent:
        Path(parent).mkdir(parents=True, exist_ok=True)
        return parent
    return tempfile.gettempdir()


def _profile_document(
    profile_id: str = "operator-profile",
    *,
    model: str = MODEL,
    allowed: list[str] | None = None,
    credential: str = "${OPERATOR_TOKEN}",
    base_url: str = BASE_URL,
    model_match: str = "exact",
    name: str = "Operator Profile",
) -> dict:
    return {
        "schemaVersion": 1,
        "id": profile_id,
        "name": name,
        "engine": "claude-code",
        "providerId": "operator-provider",
        "providerName": "Operator Provider",
        "model": model,
        "modelMatch": model_match,
        "allowedModels": allowed or [model],
        "env": {
            "ANTHROPIC_BASE_URL": base_url,
            "ANTHROPIC_AUTH_TOKEN": credential,
        },
    }


def _write_profile(
    directory: Path,
    profile_id: str = "operator-profile",
    *,
    mode: int = 0o600,
    **kwargs,
) -> Path:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    path = directory / f"{profile_id}.json"
    path.write_text(json.dumps(_profile_document(profile_id, **kwargs)), encoding="utf-8")
    os.chmod(path, mode)
    return path


def _dummy_binary(directory: Path) -> str:
    path = directory / "claude"
    path.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def _session_id(args: list[str]) -> str:
    for flag in ("--session-id", "--resume"):
        if flag in args:
            return args[args.index(flag) + 1]
    raise AssertionError("session flag missing")


def _stdout(
    session_id: str,
    *,
    text: str = "OK",
    model: str = MODEL,
    tool_uses: list[dict] | None = None,
    error: bool = False,
) -> str:
    events: list[dict] = []
    if tool_uses:
        events.append(
            {
                "type": "assistant",
                "session_id": session_id,
                "message": {"content": tool_uses},
            }
        )
    events.append(
        {
            "type": "result",
            "subtype": "success",
            "is_error": error,
            "session_id": session_id,
            "result": text,
            "modelUsage": {model: {"canonicalModel": model}},
            "num_turns": 1,
            "total_cost_usd": 0.01,
            "permission_denials": [],
        }
    )
    return "\n".join(json.dumps(event) for event in events)


class FakeRunner:
    def __init__(self, responder):
        self.responder = responder
        self.calls: list[dict] = []

    def __call__(self, command, env, cwd, timeout, prompt):
        call = {
            "args": list(command),
            "env": dict(env),
            "cwd": str(cwd),
            "timeout": timeout,
            "prompt": prompt,
        }
        self.calls.append(call)
        return self.responder(call, len(self.calls))


def _ok_runner(text: str = "OK", **kwargs):
    def responder(call, _index):
        sid = _session_id(call["args"])
        return nc.RunOutput(0, _stdout(sid, text=text, **kwargs), "", False, 3.0)

    return FakeRunner(responder)


def _error_runner(text: str, *, stderr: str = ""):
    def responder(call, _index):
        sid = _session_id(call["args"])
        return nc.RunOutput(1, _stdout(sid, text=text, error=True), stderr, False, 3.0)

    return FakeRunner(responder)


class OperatorBase(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory(prefix="operator-", dir=_temp_parent())
        self.root = Path(self._dir.name)
        self.config_dir = self.root / "profiles"
        self.state_dir = self.root / "state"
        _write_profile(self.config_dir)
        self.binary = _dummy_binary(self.root)
        self.environ = {"OPERATOR_TOKEN": SECRET}

    def tearDown(self) -> None:
        self._dir.cleanup()

    def service(self, runner=None, *, environ=None) -> ModelService:
        engine = nc.NativeClaudeEngine(
            binary=self.binary, runner=runner or _ok_runner()
        )
        return ModelService(
            self.config_dir,
            engine=engine,
            environ=self.environ if environ is None else environ,
        )


class ProfileStrictnessTests(OperatorBase):
    def test_literal_credentials_are_rejected(self) -> None:
        literal_dir = self.root / "literal-profiles"
        _write_profile(literal_dir, "literal-profile", credential=SECRET)
        profiles, errors = mc.list_profiles(literal_dir)
        self.assertEqual(profiles, [])
        self.assertEqual(errors[0]["code"], "PROFILE_INSECURE")
        with self.assertRaises(mc.ConfigError) as caught:
            mc.load_profile(
                literal_dir, "literal-profile", environ={"OPERATOR_TOKEN": SECRET}
            )
        self.assertEqual(caught.exception.code, "PROFILE_INSECURE")
        self.assertNotIn(SECRET, str(caught.exception))

    def test_exact_pin_requires_one_allowed_model(self) -> None:
        _write_profile(
            self.config_dir,
            "multi-model",
            allowed=[MODEL, "other-model"],
        )
        with self.assertRaises(mc.ConfigError) as caught:
            mc.load_profile_metadata(self.config_dir, "multi-model")
        self.assertEqual(caught.exception.code, "PROFILE_MODEL_PIN_INVALID")

    def test_exact_pin_rejects_suffixless_open_override(self) -> None:
        with self.assertRaises(mc.ConfigError) as caught:
            self.service().resolve("operator-profile", MODEL.removesuffix("[1m]"))
        self.assertEqual(caught.exception.code, "MODEL_NOT_ALLOWED")

    def test_missing_env_is_explicit_and_creates_no_state(self) -> None:
        service = self.service(environ={})
        with self.assertRaises(mc.ConfigError) as caught:
            service.launch(
                "operator-profile",
                "hello",
                state_dir=self.state_dir,
            )
        self.assertEqual(caught.exception.code, "CREDENTIAL_MISSING")
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertFalse((self.state_dir / "launch.json").exists())
        self.assertFalse((self.state_dir / "route.json").exists())

    def test_metadata_has_exact_match_and_no_secret(self) -> None:
        metadata = self.service().show("operator-profile")["profile"]
        self.assertEqual(metadata["modelMatch"], "exact")
        self.assertEqual(metadata["allowedModels"], [MODEL])
        rendered = json.dumps(metadata)
        self.assertNotIn(SECRET, rendered)
        self.assertNotIn("operator.invalid", rendered)


class LaunchRestartTests(OperatorBase):
    def test_launch_writes_clean_record_and_artifacts(self) -> None:
        runner = _ok_runner(
            text="DONE",
            tool_uses=[
                {"type": "tool_use", "name": "Write", "input": {"file_path": "/tmp/x", "content": "x"}}
            ],
        )
        service = self.service(runner)
        payload = service.launch(
            "operator-profile", "hello", state_dir=self.state_dir, tools="Write"
        )
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["launch"]["operationCount"], 1)
        self.assertEqual(payload["launch"]["lastOperation"], "launch")
        self.assertEqual(payload["launch"]["profileId"], "operator-profile")
        self.assertEqual(payload["launch"]["model"], MODEL)
        self.assertEqual(payload["result"]["modelIdentity"]["match"], "exact")
        self.assertEqual(payload["result"]["artifacts"]["credentialOccurrences"], 0)
        record_path = self.state_dir / "launch.json"
        self.assertTrue(record_path.is_file())
        self.assertEqual(stat.S_IMODE(record_path.stat().st_mode), 0o600)
        record_text = record_path.read_text(encoding="utf-8")
        self.assertNotIn(SECRET, record_text)
        self.assertNotIn("operator.invalid", record_text)
        for path in self.state_dir.rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                self.assertNotIn(SECRET.encode(), data, str(path))
                self.assertNotIn(b"operator.invalid", data, str(path))
        self.assertNotIn(SECRET, json.dumps(payload))
        self.assertNotIn("operator.invalid", json.dumps(payload))

    def test_restart_in_fresh_process_object_resumes_same_session(self) -> None:
        first = self.service(_ok_runner(text="SAVED"))
        launch = first.launch("operator-profile", "seed", state_dir=self.state_dir)
        session_id = launch["result"]["sessionId"]
        transcript = self.state_dir / "claude" / "projects" / "-unit" / f"{session_id}.jsonl"
        transcript.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        transcript.write_text("{}\n", encoding="utf-8")

        # A new service and engine object simulates a process restart.
        restarted = self.service(_ok_runner(text="RECALLED"))
        payload = restarted.restart(
            "operator-profile", "continue", state_dir=self.state_dir
        )
        self.assertEqual(payload["result"]["sessionId"], session_id)
        self.assertEqual(payload["launch"]["operationCount"], 2)
        self.assertEqual(payload["launch"]["lastOperation"], "restart")
        self.assertEqual(payload["result"]["modelIdentity"]["match"], "exact")

    def test_launch_rejects_existing_record_and_restart_requires_record(self) -> None:
        service = self.service()
        service.launch("operator-profile", "seed", state_dir=self.state_dir)
        with self.assertRaises(nc.EngineError) as caught:
            service.launch("operator-profile", "again", state_dir=self.state_dir)
        self.assertEqual(caught.exception.code, "LAUNCH_STATE_EXISTS")

        missing_state = self.root / "missing-state"
        with self.assertRaises(nc.EngineError) as caught:
            service.restart("operator-profile", "continue", state_dir=missing_state)
        self.assertEqual(caught.exception.code, "LAUNCH_STATE_MISSING")

    def test_restart_rejects_profile_mismatch(self) -> None:
        first = self.service()
        first.launch("operator-profile", "seed", state_dir=self.state_dir)
        _write_profile(self.config_dir, "other-profile")
        with self.assertRaises(nc.EngineError) as caught:
            self.service().restart("other-profile", "continue", state_dir=self.state_dir)
        self.assertEqual(caught.exception.code, "LAUNCH_PROFILE_MISMATCH")

    def test_restart_rejects_changed_model(self) -> None:
        first = self.service()
        first.launch("operator-profile", "seed", state_dir=self.state_dir)
        _write_profile(
            self.config_dir,
            "operator-profile",
            model="tencent-cloud/other-model[1m]",
            allowed=["tencent-cloud/other-model[1m]"],
        )
        with self.assertRaises(nc.EngineError) as caught:
            self.service().restart("operator-profile", "continue", state_dir=self.state_dir)
        self.assertEqual(caught.exception.code, "LAUNCH_MODEL_MISMATCH")

    def test_restart_rejects_changed_route(self) -> None:
        first = self.service()
        launch = first.launch("operator-profile", "seed", state_dir=self.state_dir)
        transcript = self.state_dir / "claude" / "projects" / "-unit" / f"{launch['result']['sessionId']}.jsonl"
        transcript.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        transcript.write_text("{}\n", encoding="utf-8")
        _write_profile(
            self.config_dir,
            "operator-profile",
            base_url="https://other-operator.invalid/anthropic",
        )
        with self.assertRaises(nc.EngineError) as caught:
            self.service().restart("operator-profile", "continue", state_dir=self.state_dir)
        self.assertEqual(caught.exception.code, "STATE_ROUTE_MISMATCH")

    def test_profile_identity_is_part_of_route_pin(self) -> None:
        first = self.service()
        first.launch("operator-profile", "seed", state_dir=self.state_dir)
        _write_profile(
            self.config_dir,
            "same-route-profile",
            base_url=BASE_URL,
        )
        other_config = mc.load_profile(
            self.config_dir,
            "same-route-profile",
            environ=self.environ,
        )
        with self.assertRaises(nc.EngineError) as caught:
            nc.NativeClaudeEngine(
                binary=self.binary, runner=_ok_runner()
            ).start(other_config, "seed", state_dir=self.state_dir)
        self.assertEqual(caught.exception.code, "STATE_ROUTE_MISMATCH")


class StrictModelAndArtifactTests(OperatorBase):
    def test_exact_profile_rejects_base_identity(self) -> None:
        base_model = MODEL.removesuffix("[1m]")
        with self.assertRaises(nc.EngineError) as caught:
            self.service(_ok_runner(model=base_model)).launch(
                "operator-profile", "hello", state_dir=self.state_dir
            )
        self.assertEqual(caught.exception.code, "MODEL_MISMATCH")

    def test_base_profile_can_opt_in_to_base_identity(self) -> None:
        _write_profile(self.config_dir, "base-profile", model_match="base")
        base_model = MODEL.removesuffix("[1m]")
        payload = self.service(_ok_runner(model=base_model)).launch(
            "base-profile", "hello", state_dir=self.root / "base-state"
        )
        self.assertEqual(payload["result"]["modelIdentity"]["match"], "base")

    def test_no_fallback_or_default_model_is_used(self) -> None:
        runner = _error_runner("API Error: 404 model not found")
        with self.assertRaises(nc.EngineError) as caught:
            self.service(runner).launch(
                "operator-profile", "hello", state_dir=self.state_dir
            )
        self.assertEqual(caught.exception.code, "MODEL_UNAVAILABLE")
        self.assertEqual(len(runner.calls), 1)
        args = runner.calls[0]["args"]
        self.assertNotIn("--fallback-model", args)
        env = runner.calls[0]["env"]
        for key in (
            "ANTHROPIC_MODEL",
            "ANTHROPIC_SMALL_FAST_MODEL",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL",
            "ANTHROPIC_DEFAULT_SONNET_MODEL",
            "ANTHROPIC_DEFAULT_OPUS_MODEL",
        ):
            self.assertEqual(env[key], MODEL)
        self.assertEqual(args[args.index("--model") + 1], MODEL)
        rendered = json.dumps(caught.exception.as_dict())
        self.assertNotIn(SECRET, rendered)
        self.assertNotIn("operator.invalid", rendered)

    def test_artifact_scan_detects_a_leaked_credential(self) -> None:
        def responder(call, _index):
            sid = _session_id(call["args"])
            leak = Path(call["cwd"]) / "leak.txt"
            leak.write_text(f"credential={SECRET}\n", encoding="utf-8")
            return nc.RunOutput(0, _stdout(sid), "", False, 3.0)

        with self.assertRaises(nc.EngineError) as caught:
            self.service(FakeRunner(responder)).launch(
                "operator-profile", "hello", state_dir=self.state_dir
            )
        self.assertEqual(caught.exception.code, "CREDENTIAL_IN_ARTIFACT")
        self.assertNotIn(SECRET, json.dumps(caught.exception.as_dict()))


class OperatorCliTests(OperatorBase):
    def _run(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        base_env = dict(os.environ)
        base_env.pop("CINDY_MODEL_CONFIG_DIR", None)
        if env:
            for key, value in env.items():
                if value is None:
                    base_env.pop(key, None)
                else:
                    base_env[key] = value
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            cwd=str(ROOT),
            env=base_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_launch_requires_prompt_restart_does_not(self) -> None:
        launch = self._run(
            "launch",
            "--profile",
            "operator-profile",
            "--state-dir",
            str(self.state_dir),
            "--config-dir",
            str(self.config_dir),
        )
        self.assertEqual(launch.returncode, 2)
        self.assertEqual(json.loads(launch.stderr)["error"]["code"], "INVALID_ARGUMENT")

        # Restart without a prompt is accepted by the parser, then fails before
        # any model call because there is no launch record.
        restart = self._run(
            "restart",
            "--profile",
            "operator-profile",
            "--state-dir",
            str(self.state_dir),
            "--config-dir",
            str(self.config_dir),
            env={"OPERATOR_TOKEN": SECRET},
        )
        self.assertEqual(restart.returncode, 3)
        self.assertEqual(json.loads(restart.stderr)["error"]["code"], "LAUNCH_STATE_MISSING")

    def test_literal_profile_error_does_not_include_secret(self) -> None:
        _write_profile(self.config_dir, "literal-profile", credential=SECRET)
        shown = self._run(
            "show",
            "--profile",
            "literal-profile",
            "--config-dir",
            str(self.config_dir),
        )
        self.assertEqual(shown.returncode, 2)
        self.assertEqual(json.loads(shown.stderr)["error"]["code"], "PROFILE_INSECURE")
        self.assertNotIn(SECRET, shown.stdout + shown.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
