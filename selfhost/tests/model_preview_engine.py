#!/usr/bin/env python3
"""Offline tests for the reusable models interface (profiles, engine, service, CLI).

No provider calls are made.  The engine tests inject a command runner so argv,
stdin prompt, isolation, route pinning and error mapping are all deterministic.

Run from the repository root:

    python selfhost/tests/model_preview_engine.py -v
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

SECRET = "tok_EngineTest+/=b7d91e"
MODEL = "tencent-cloud/deepseek-v4.1-flash-1017[1m]"
BASE_URL = "https://provider.invalid/anthropic"
CLI = ROOT / "selfhost" / "models" / "model_cli.py"


def _temp_parent() -> str:
    parent = os.environ.get("CINDY_MODEL_PREVIEW_TMP")
    if parent:
        Path(parent).mkdir(parents=True, exist_ok=True)
        return parent
    return tempfile.gettempdir()


def _profile_document(
    profile_id: str = "unit-profile",
    *,
    model: str = MODEL,
    allowed: list[str] | None = None,
    credential: str = "${UNIT_TOKEN}",
    base_url: str = BASE_URL,
    engine: str = "claude-code",
    id_override: str | None = None,
    schema_version: int = 1,
) -> dict:
    return {
        "schemaVersion": schema_version,
        "id": id_override or profile_id,
        "name": "Unit Profile",
        "engine": engine,
        "providerId": "unit-provider",
        "providerName": "Unit Provider",
        "model": model,
        "allowedModels": allowed or [model],
        "env": {
            "ANTHROPIC_BASE_URL": base_url,
            "ANTHROPIC_AUTH_TOKEN": credential,
        },
    }


def _write_profile(
    directory: Path,
    profile_id: str = "unit-profile",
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
    model_usage: bool = True,
    denials: list | None = None,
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
            "modelUsage": {model: {"canonicalModel": model}} if model_usage else {},
            "num_turns": 1,
            "total_cost_usd": 0.0123,
            "permission_denials": denials or [],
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
        return nc.RunOutput(
            returncode=0,
            stdout=_stdout(sid, text=text, **kwargs),
            stderr="",
            timed_out=False,
            duration_ms=5.0,
        )

    return FakeRunner(responder)


def _error_runner(text: str, *, stderr: str = "", returncode: int = 1, timed_out: bool = False):
    def responder(call, _index):
        sid = _session_id(call["args"])
        return nc.RunOutput(
            returncode=returncode,
            stdout=_stdout(sid, text=text, error=True),
            stderr=stderr,
            timed_out=timed_out,
            duration_ms=5.0,
        )

    return FakeRunner(responder)


class ProfileTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory(prefix="profile-", dir=_temp_parent())
        self.root = Path(self._dir.name)
        self.config_dir = self.root / "profiles"

    def tearDown(self) -> None:
        self._dir.cleanup()

    def test_list_show_and_resolve_are_credential_free(self) -> None:
        _write_profile(self.config_dir, "deepseek-preview")
        profiles, errors = mc.list_profiles(self.config_dir)
        self.assertEqual([profile.id for profile in profiles], ["deepseek-preview"])
        self.assertEqual(errors, [])
        rendered = json.dumps(profiles[0].describe())
        self.assertNotIn(SECRET, rendered)
        self.assertNotIn("provider.invalid", rendered)
        self.assertEqual(profiles[0].describe()["model"], MODEL)
        self.assertEqual(profiles[0].describe()["allowedModels"], [MODEL])

        config = mc.load_profile(
            self.config_dir, "deepseek-preview", environ={"UNIT_TOKEN": SECRET}
        )
        self.assertEqual(config.credential, SECRET)
        self.assertEqual(config.model, MODEL)
        self.assertEqual(config.source, "profile:deepseek-preview")
        self.assertNotIn(SECRET, json.dumps(config.describe()))
        self.assertNotIn("provider.invalid", json.dumps(config.describe()))

    def test_disallowed_model_is_explicit(self) -> None:
        _write_profile(self.config_dir, "deepseek-preview")
        with self.assertRaises(mc.ConfigError) as caught:
            mc.load_profile(
                self.config_dir,
                "deepseek-preview",
                model="some-other-model",
                environ={"UNIT_TOKEN": SECRET},
            )
        self.assertEqual(caught.exception.code, "MODEL_NOT_ALLOWED")

    def test_missing_credential_is_explicit_and_redacted(self) -> None:
        _write_profile(self.config_dir, "deepseek-preview")
        with self.assertRaises(mc.ConfigError) as caught:
            mc.load_profile(self.config_dir, "deepseek-preview", environ={})
        self.assertEqual(caught.exception.code, "CREDENTIAL_MISSING")
        self.assertIn("UNIT_TOKEN", str(caught.exception))
        self.assertNotIn(SECRET, str(caught.exception))

    def test_insecure_profile_is_rejected(self) -> None:
        _write_profile(self.config_dir, "deepseek-preview", mode=0o644)
        with self.assertRaises(mc.ConfigError) as caught:
            mc.load_profile_metadata(self.config_dir, "deepseek-preview")
        self.assertEqual(caught.exception.code, "PROFILE_INSECURE")
        profiles, errors = mc.list_profiles(self.config_dir)
        self.assertEqual(profiles, [])
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["code"], "PROFILE_INSECURE")

    def test_id_mismatch_engine_and_schema_are_rejected(self) -> None:
        _write_profile(self.config_dir, "deepseek-preview", id_override="other")
        with self.assertRaises(mc.ConfigError):
            mc.load_profile_metadata(self.config_dir, "deepseek-preview")
        _write_profile(self.config_dir, "deepseek-preview", engine="codex")
        with self.assertRaises(mc.ConfigError):
            mc.load_profile_metadata(self.config_dir, "deepseek-preview")
        _write_profile(self.config_dir, "deepseek-preview", schema_version=2)
        with self.assertRaises(mc.ConfigError):
            mc.load_profile_metadata(self.config_dir, "deepseek-preview")

    def test_unknown_profile_and_traversal_are_rejected(self) -> None:
        self.config_dir.mkdir(mode=0o700, parents=True)
        with self.assertRaises(mc.ConfigError) as caught:
            mc.load_profile_metadata(self.config_dir, "missing")
        self.assertEqual(caught.exception.code, "PROFILE_NOT_FOUND")
        with self.assertRaises(mc.ConfigError) as caught:
            mc.load_profile_metadata(self.config_dir, "../escape")
        self.assertEqual(caught.exception.code, "PROFILE_NOT_FOUND")

    def test_insecure_config_directory_is_rejected(self) -> None:
        self.config_dir.mkdir(mode=0o755, parents=True)
        os.chmod(self.config_dir, 0o755)
        with self.assertRaises(mc.ConfigError) as caught:
            mc.list_profiles(self.config_dir)
        self.assertEqual(caught.exception.code, "PROFILE_INSECURE")


class EngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory(prefix="engine-", dir=_temp_parent())
        self.root = Path(self._dir.name)
        self.config_dir = self.root / "profiles"
        self.state_dir = self.root / "state"
        _write_profile(self.config_dir, "deepseek-preview")
        self.config = mc.load_profile(
            self.config_dir, "deepseek-preview", environ={"UNIT_TOKEN": SECRET}
        )
        self.binary = _dummy_binary(self.root)

    def tearDown(self) -> None:
        self._dir.cleanup()

    def test_start_uses_stdin_prompt_isolated_env_and_route_pin(self) -> None:
        runner = _ok_runner(
            text="DONE",
            tool_uses=[{"type": "tool_use", "name": "Write", "input": {"file_path": "/tmp/x", "content": "x"}}],
        )
        engine = nc.NativeClaudeEngine(binary=self.binary, runner=runner)
        result = engine.start(
            self.config,
            "synthetic task prompt",
            state_dir=self.state_dir,
            tools="Write",
            budget=0.5,
        )
        self.assertEqual(result.operation, "start")
        self.assertEqual(result.text, "DONE")
        self.assertTrue(result.session_id)
        self.assertEqual(result.model_identity["match"], "exact")
        self.assertEqual(result.tool_calls[0]["name"], "Write")
        call = runner.calls[0]
        self.assertEqual(call["args"][0], self.binary)
        self.assertEqual(call["prompt"], "synthetic task prompt")
        self.assertNotIn("synthetic task prompt", call["args"])
        self.assertIn("--session-id", call["args"])
        self.assertIn("--tools", call["args"])
        self.assertIn("Write", call["args"])
        self.assertIn("--max-budget-usd", call["args"])
        self.assertNotIn("CLAUDECODE", call["env"])
        self.assertNotIn("CLAUDE_CODE_ENTRYPOINT", call["env"])
        self.assertEqual(call["env"]["ANTHROPIC_AUTH_TOKEN"], SECRET)
        self.assertTrue(call["env"]["HOME"].startswith(str(self.state_dir)))
        self.assertTrue(call["env"]["CLAUDE_CONFIG_DIR"].startswith(str(self.state_dir)))
        self.assertEqual(call["env"]["CLAUDE_CODE_MAX_RETRIES"], "0")
        route = (self.state_dir / "route.json").read_text(encoding="utf-8")
        self.assertNotIn(SECRET, route)
        self.assertNotIn("provider.invalid", route)
        self.assertIn("baseUrlSha256", route)

    def test_effort_list_and_invalid_values_are_structured(self) -> None:
        runner = _ok_runner()
        engine = nc.NativeClaudeEngine(binary=self.binary, runner=runner)
        for bad in ([], ["low"], "invalid", 4, True):
            with self.subTest(bad=bad):
                with self.assertRaises(nc.EngineError) as caught:
                    engine.start(self.config, "hello", state_dir=self.state_dir, effort=bad)
                self.assertEqual(caught.exception.code, "INVALID_ARGUMENT")
        self.assertEqual(runner.calls, [])

    def test_resume_uses_same_session_and_transcript(self) -> None:
        start_runner = _ok_runner(text="SAVED")
        engine = nc.NativeClaudeEngine(binary=self.binary, runner=start_runner)
        started = engine.start(
            self.config, "seed", state_dir=self.state_dir, tools="Write"
        )
        transcript = self.state_dir / "claude" / "projects" / "-unit" / f"{started.session_id}.jsonl"
        transcript.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        transcript.write_text('{"type":"assistant"}\n', encoding="utf-8")
        resume_runner = _ok_runner(text="RECALLED")
        resumed = nc.NativeClaudeEngine(binary=self.binary, runner=resume_runner).resume(
            self.config,
            started.session_id,
            "recall",
            state_dir=self.state_dir,
            tools="",
        )
        self.assertEqual(resumed.session_id, started.session_id)
        self.assertTrue(resumed.transcript_found)
        self.assertIn("--resume", resume_runner.calls[0]["args"])
        self.assertNotIn("--session-id", resume_runner.calls[0]["args"])
        self.assertEqual(resume_runner.calls[0]["prompt"], "recall")

    def test_external_workspace_is_used(self) -> None:
        workspace = self.root / "project"
        workspace.mkdir()
        runner = _ok_runner()
        engine = nc.NativeClaudeEngine(binary=self.binary, runner=runner)
        engine.start(self.config, "hello", state_dir=self.state_dir, workspace=workspace)
        self.assertEqual(Path(runner.calls[0]["cwd"]).resolve(), workspace.resolve())

    def test_auth_error_is_explicit_and_redacted(self) -> None:
        runner = _error_runner(
            "Failed to authenticate. API Error: 401 invalid api key",
            stderr=f"debug credential={SECRET}",
        )
        engine = nc.NativeClaudeEngine(binary=self.binary, runner=runner)
        with self.assertRaises(nc.EngineError) as caught:
            engine.start(self.config, "hello", state_dir=self.state_dir)
        error = caught.exception
        self.assertEqual(error.code, "AUTH_REJECTED")
        self.assertEqual(error.status, 401)
        rendered = json.dumps(error.as_dict())
        self.assertNotIn(SECRET, rendered)
        self.assertNotIn("provider.invalid", rendered)
        self.assertNotIn(SECRET, str(error))

    def test_timeout_is_explicit(self) -> None:
        def responder(call, _index):
            return nc.RunOutput(None, "", "", True, 1.0)

        engine = nc.NativeClaudeEngine(binary=self.binary, runner=FakeRunner(responder), timeout=1)
        with self.assertRaises(nc.EngineError) as caught:
            engine.start(self.config, "hello", state_dir=self.state_dir)
        self.assertEqual(caught.exception.code, "TIMEOUT")
        self.assertTrue(caught.exception.retryable)

    def test_model_mismatch_and_missing_identity(self) -> None:
        engine = nc.NativeClaudeEngine(binary=self.binary, runner=_ok_runner(model="other-model"))
        with self.assertRaises(nc.EngineError) as caught:
            engine.start(self.config, "hello", state_dir=self.state_dir / "mismatch")
        self.assertEqual(caught.exception.code, "MODEL_MISMATCH")
        engine = nc.NativeClaudeEngine(
            binary=self.binary, runner=_ok_runner(model_usage=False)
        )
        with self.assertRaises(nc.EngineError) as caught:
            engine.start(self.config, "hello", state_dir=self.state_dir / "missing")
        self.assertEqual(caught.exception.code, "MODEL_IDENTITY_MISSING")

    def test_session_mismatch_and_tool_denial(self) -> None:
        def mismatch(call, _index):
            return nc.RunOutput(0, _stdout("00000000-0000-4000-8000-000000000000"), "", False, 1.0)

        engine = nc.NativeClaudeEngine(binary=self.binary, runner=FakeRunner(mismatch))
        with self.assertRaises(nc.EngineError) as caught:
            engine.start(self.config, "hello", state_dir=self.state_dir / "sid")
        self.assertEqual(caught.exception.code, "SESSION_ID_MISMATCH")

        engine = nc.NativeClaudeEngine(
            binary=self.binary, runner=_ok_runner(denials=[{"tool": "Write"}])
        )
        with self.assertRaises(nc.EngineError) as caught:
            engine.start(self.config, "hello", state_dir=self.state_dir / "denied", tools="Write")
        self.assertEqual(caught.exception.code, "TOOL_DENIED")

    def test_resume_missing_transcript_and_unknown_session(self) -> None:
        runner = _ok_runner(text="SAVED")
        engine = nc.NativeClaudeEngine(binary=self.binary, runner=runner)
        started = engine.start(self.config, "seed", state_dir=self.state_dir)
        with self.assertRaises(nc.EngineError) as caught:
            engine.resume(self.config, started.session_id, "recall", state_dir=self.state_dir)
        self.assertEqual(caught.exception.code, "SESSION_NOT_FOUND")

        runner = _error_runner("No conversation found for session")
        engine = nc.NativeClaudeEngine(binary=self.binary, runner=runner)
        with self.assertRaises(nc.EngineError) as caught:
            engine.resume(
                self.config,
                "11111111-1111-4111-8111-111111111111",
                "recall",
                state_dir=self.state_dir,
            )
        self.assertEqual(caught.exception.code, "SESSION_NOT_FOUND")

    def test_route_pinning_and_insecure_state(self) -> None:
        engine = nc.NativeClaudeEngine(binary=self.binary, runner=_ok_runner())
        engine.start(self.config, "seed", state_dir=self.state_dir)
        other = mc.dataclasses.replace(
            self.config,
            model="other-model",
            allowed_models=("other-model",),
        )
        with self.assertRaises(nc.EngineError) as caught:
            engine.start(other, "seed", state_dir=self.state_dir)
        self.assertEqual(caught.exception.code, "STATE_ROUTE_MISMATCH")

        insecure = self.root / "insecure"
        insecure.mkdir(mode=0o755)
        os.chmod(insecure, 0o755)
        with self.assertRaises(nc.EngineError) as caught:
            engine.start(self.config, "seed", state_dir=insecure)
        self.assertEqual(caught.exception.code, "STATE_DIR_INSECURE")

    def test_argument_validation(self) -> None:
        engine = nc.NativeClaudeEngine(binary=self.binary, runner=_ok_runner())
        for tools in ("bad tool!", "Write,Write"):
            with self.assertRaises(nc.EngineError) as caught:
                engine.start(self.config, "hello", state_dir=self.state_dir, tools=tools)
            self.assertEqual(caught.exception.code, "TOOLS_INVALID")
        with self.assertRaises(nc.EngineError) as caught:
            engine.start(self.config, "", state_dir=self.state_dir)
        self.assertEqual(caught.exception.code, "PROMPT_INVALID")
        with self.assertRaises(nc.EngineError) as caught:
            engine.start(self.config, "hello", state_dir=Path("relative"))
        self.assertEqual(caught.exception.code, "STATE_DIR_INVALID")
        with self.assertRaises(nc.EngineError) as caught:
            engine.resume(self.config, "not-a-uuid", "hello", state_dir=self.state_dir)
        self.assertEqual(caught.exception.code, "SESSION_ID_INVALID")


class ServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory(prefix="service-", dir=_temp_parent())
        self.root = Path(self._dir.name)
        self.config_dir = self.root / "profiles"
        _write_profile(self.config_dir, "deepseek-preview")
        self.state_dir = self.root / "state"
        self.binary = _dummy_binary(self.root)

    def tearDown(self) -> None:
        self._dir.cleanup()

    def test_list_show_and_resolve_payloads_have_no_secret_or_host(self) -> None:
        service = ModelService(self.config_dir, environ={"UNIT_TOKEN": SECRET})
        listing = service.list()
        self.assertTrue(listing["ok"])
        self.assertEqual(listing["profiles"][0]["id"], "deepseek-preview")
        self.assertNotIn(SECRET, json.dumps(listing))
        self.assertNotIn("provider.invalid", json.dumps(listing))
        shown = service.show("deepseek-preview")
        self.assertNotIn(SECRET, json.dumps(shown))
        resolved = service.resolve("deepseek-preview")
        self.assertEqual(resolved["selection"]["model"], MODEL)
        self.assertNotIn(SECRET, json.dumps(resolved))
        self.assertNotIn("provider.invalid", json.dumps(resolved))

    def test_start_and_resume_payload(self) -> None:
        engine = nc.NativeClaudeEngine(binary=self.binary, runner=_ok_runner(text="DONE"))
        service = ModelService(self.config_dir, engine=engine, environ={"UNIT_TOKEN": SECRET})
        payload = service.start(
            "deepseek-preview", "hello", state_dir=self.state_dir, tools="Write"
        )
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["result"]["text"], "DONE")
        self.assertEqual(payload["selection"]["model"], MODEL)
        self.assertNotIn(SECRET, json.dumps(payload))
        self.assertNotIn("provider.invalid", json.dumps(payload))

        session = payload["result"]["sessionId"]
        transcript = self.state_dir / "claude" / "projects" / "-unit" / f"{session}.jsonl"
        transcript.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        transcript.write_text("{}\n", encoding="utf-8")
        resumed = service.resume(
            "deepseek-preview", session, "again", state_dir=self.state_dir
        )
        self.assertEqual(resumed["result"]["sessionId"], session)
        self.assertNotIn(SECRET, json.dumps(resumed))

    def test_service_effort_list_is_structured(self) -> None:
        engine = nc.NativeClaudeEngine(binary=self.binary, runner=_ok_runner())
        service = ModelService(self.config_dir, engine=engine, environ={"UNIT_TOKEN": SECRET})
        for bad in ([], ["low"], "invalid"):
            with self.subTest(bad=bad):
                with self.assertRaises(nc.EngineError) as caught:
                    service.start("deepseek-preview", "hello", state_dir=self.state_dir, effort=bad)
                self.assertEqual(caught.exception.code, "INVALID_ARGUMENT")

    def test_service_errors_are_explicit(self) -> None:
        service = ModelService(self.config_dir, environ={"UNIT_TOKEN": SECRET})
        with self.assertRaises(mc.ConfigError) as caught:
            service.resolve("missing")
        self.assertEqual(caught.exception.code, "PROFILE_NOT_FOUND")
        with self.assertRaises(mc.ConfigError) as caught:
            service.resolve("deepseek-preview", "not-allowed")
        self.assertEqual(caught.exception.code, "MODEL_NOT_ALLOWED")
        strict_service = ModelService(self.config_dir, environ={})
        with self.assertRaises(mc.ConfigError) as caught:
            strict_service.resolve("deepseek-preview")
        self.assertEqual(caught.exception.code, "CREDENTIAL_MISSING")


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory(prefix="cli-", dir=_temp_parent())
        self.root = Path(self._dir.name)
        self.config_dir = self.root / "profiles"
        _write_profile(self.config_dir, "deepseek-preview")

    def tearDown(self) -> None:
        self._dir.cleanup()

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

    def test_list_show_resolve_and_errors(self) -> None:
        listed = self._run("list", "--config-dir", str(self.config_dir))
        self.assertEqual(listed.returncode, 0, listed.stderr)
        listing = json.loads(listed.stdout)
        self.assertEqual(listing["profiles"][0]["id"], "deepseek-preview")
        self.assertNotIn(SECRET, listed.stdout)

        shown = self._run("show", "--profile", "deepseek-preview", "--config-dir", str(self.config_dir))
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertNotIn(SECRET, shown.stdout)
        self.assertNotIn("provider.invalid", shown.stdout)

        resolved = self._run(
            "resolve",
            "--profile",
            "deepseek-preview",
            "--config-dir",
            str(self.config_dir),
            env={"UNIT_TOKEN": SECRET},
        )
        self.assertEqual(resolved.returncode, 0, resolved.stderr)
        self.assertEqual(json.loads(resolved.stdout)["selection"]["model"], MODEL)
        self.assertNotIn(SECRET, resolved.stdout + resolved.stderr)

        rejected = self._run(
            "resolve",
            "--profile",
            "deepseek-preview",
            "--model",
            "not-allowed",
            "--config-dir",
            str(self.config_dir),
            env={"UNIT_TOKEN": SECRET},
        )
        self.assertEqual(rejected.returncode, 2)
        error = json.loads(rejected.stderr)
        self.assertEqual(error["error"]["code"], "MODEL_NOT_ALLOWED")
        self.assertNotIn(SECRET, rejected.stderr)

        missing = self._run(
            "resolve",
            "--profile",
            "deepseek-preview",
            "--config-dir",
            str(self.config_dir),
            env={"UNIT_TOKEN": None},
        )
        self.assertEqual(missing.returncode, 2)
        self.assertEqual(json.loads(missing.stderr)["error"]["code"], "CREDENTIAL_MISSING")

    def test_insecure_profile_is_listed_as_error_and_show_fails(self) -> None:
        _write_profile(self.config_dir, "bad-profile", mode=0o644)
        listed = self._run("list", "--config-dir", str(self.config_dir))
        self.assertEqual(listed.returncode, 0)
        listing = json.loads(listed.stdout)
        self.assertEqual([item["file"] for item in listing["errors"]], ["bad-profile.json"])
        shown = self._run("show", "--profile", "bad-profile", "--config-dir", str(self.config_dir))
        self.assertEqual(shown.returncode, 2)
        self.assertEqual(json.loads(shown.stderr)["error"]["code"], "PROFILE_INSECURE")

    def test_prompt_is_required_and_read_from_file(self) -> None:
        missing = self._run(
            "start",
            "--profile",
            "deepseek-preview",
            "--state-dir",
            str(self.root / "state"),
            "--config-dir",
            str(self.config_dir),
        )
        self.assertEqual(missing.returncode, 2)
        self.assertEqual(json.loads(missing.stderr)["error"]["code"], "INVALID_ARGUMENT")
        prompt_file = self.root / "prompt.txt"
        prompt_file.write_text("hello", encoding="utf-8")
        # No credential in this environment: the CLI must fail before launching.
        result = self._run(
            "start",
            "--profile",
            "deepseek-preview",
            "--state-dir",
            str(self.root / "state"),
            "--prompt-file",
            str(prompt_file),
            "--config-dir",
            str(self.config_dir),
            env={"UNIT_TOKEN": None},
        )
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stderr)["error"]["code"], "CREDENTIAL_MISSING")


if __name__ == "__main__":
    unittest.main(verbosity=2)
