#!/usr/bin/env python3
"""Focused unit tests for selfhost/models (no network, no provider calls).

Run from the repository root:

    python selfhost/tests/model_preview_config.py -v
"""

from __future__ import annotations

import base64
import json
import os
import stat
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from selfhost.models import model_config as mc  # noqa: E402
from selfhost.models import verify_model as vm  # noqa: E402

SECRET = "tok_UnitTest+/=9f4c2a7d"
DUMMY = "dummy-provider-key-for-unit-tests"


def _tempdir() -> str:
    parent = os.environ.get("CINDY_MODEL_PREVIEW_TMP")
    if parent:
        Path(parent).mkdir(parents=True, exist_ok=True)
        return tempfile.mkdtemp(prefix="model-preview-unit-", dir=parent)
    return tempfile.mkdtemp(prefix="model-preview-unit-")


class SettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory(prefix="settings-", dir=_tempdir())
        self.root = Path(self._dir.name)

    def tearDown(self) -> None:
        self._dir.cleanup()

    def _write(self, document: dict, *, mode: int = 0o600) -> Path:
        path = self.root / "settings.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        os.chmod(path, mode)
        return path

    @staticmethod
    def _document(**env: str) -> dict:
        return {
            "providerId": "unit-provider",
            "providerName": "Unit Provider",
            "model": "unit/model[1m]",
            "env": {"ANTHROPIC_BASE_URL": "https://provider.invalid/anthropic", **env},
        }

    def test_env_reference_is_resolved_and_never_described(self) -> None:
        path = self._write(self._document(ANTHROPIC_AUTH_TOKEN="${UNIT_TOKEN}"))
        config = mc.load_from_settings(path, environ={"UNIT_TOKEN": SECRET})
        self.assertEqual(config.model, "unit/model[1m]")
        self.assertEqual(config.credential, SECRET)
        self.assertEqual(config.credential_source, "env:UNIT_TOKEN")
        self.assertEqual(config.base_url, "https://provider.invalid/anthropic")
        self.assertEqual(config.credential_kind, "auth_token")
        rendered = json.dumps(config.describe())
        self.assertNotIn(SECRET, rendered)
        self.assertNotIn("provider.invalid", rendered)
        self.assertEqual(config.describe()["endpoint"]["kind"], "custom-https")
        self.assertTrue(config.describe()["credential"]["present"])

    def test_literal_credential_requires_private_file(self) -> None:
        path = self._write(self._document(ANTHROPIC_API_KEY=SECRET), mode=0o644)
        with self.assertRaises(mc.ConfigError) as caught:
            mc.load_from_settings(path, environ={})
        self.assertIn("chmod 600", str(caught.exception))
        self.assertNotIn(SECRET, str(caught.exception))

    def test_literal_credential_from_0600_file(self) -> None:
        path = self._write(self._document(ANTHROPIC_API_KEY=SECRET), mode=0o600)
        config = mc.load_from_settings(path, environ={})
        self.assertEqual(config.credential_kind, "api_key")
        self.assertEqual(config.credential_source, "settings-file")

    def test_model_override(self) -> None:
        path = self._write(self._document(ANTHROPIC_AUTH_TOKEN="${UNIT_TOKEN}"))
        config = mc.load_from_settings(
            path, environ={"UNIT_TOKEN": SECRET}, model_override="override-model"
        )
        self.assertEqual(config.model, "override-model")

    def test_rejects_unknown_env_key(self) -> None:
        document = self._document(ANTHROPIC_AUTH_TOKEN="${UNIT_TOKEN}")
        document["env"]["ANTHROPIC_CUSTOM_HEADERS"] = "x-secret: value"
        path = self._write(document)
        with self.assertRaises(mc.ConfigError) as caught:
            mc.load_from_settings(path, environ={"UNIT_TOKEN": SECRET})
        self.assertIn("ANTHROPIC_CUSTOM_HEADERS", str(caught.exception))

    def test_rejects_two_credentials(self) -> None:
        path = self._write(
            self._document(
                ANTHROPIC_AUTH_TOKEN="${UNIT_TOKEN}", ANTHROPIC_API_KEY="${UNIT_TOKEN}"
            )
        )
        with self.assertRaises(mc.ConfigError) as caught:
            mc.load_from_settings(path, environ={"UNIT_TOKEN": SECRET})
        self.assertIn("exactly one", str(caught.exception))

    def test_missing_environment_variable_message_has_no_secret(self) -> None:
        path = self._write(self._document(ANTHROPIC_AUTH_TOKEN="${UNIT_MISSING}"))
        with self.assertRaises(mc.ConfigError) as caught:
            mc.load_from_settings(path, environ={})
        self.assertIn("UNIT_MISSING", str(caught.exception))
        self.assertNotIn(SECRET, str(caught.exception))

    def test_plain_http_is_loopback_only(self) -> None:
        with self.assertRaises(mc.ConfigError):
            mc.validate_base_url("http://provider.invalid")
        self.assertEqual(
            mc.validate_base_url("http://127.0.0.1:8123/v1/"),
            "http://127.0.0.1:8123/v1",
        )
        self.assertEqual(mc.endpoint_kind("http://127.0.0.1:8123"), "loopback-http")

    def test_rejects_userinfo_and_query(self) -> None:
        with self.assertRaises(mc.ConfigError):
            mc.validate_base_url("https://user:pass@provider.invalid")
        with self.assertRaises(mc.ConfigError):
            mc.validate_base_url("https://provider.invalid/anthropic?key=value")

    def test_invalid_json(self) -> None:
        path = self.root / "broken.json"
        path.write_text("{", encoding="utf-8")
        os.chmod(path, 0o600)
        with self.assertRaises(mc.ConfigError):
            mc.load_from_settings(path, environ={})


class EnvironmentTests(unittest.TestCase):
    def test_load_from_env_uses_only_named_provider_values(self) -> None:
        environ = {
            "ANTHROPIC_BASE_URL": "https://gateway.invalid/anthropic",
            "ANTHROPIC_AUTH_TOKEN": SECRET,
            "ANTHROPIC_MODEL": "vendor/model[1m]",
            "CLAUDECODE": "1",
            "CLAUDE_CODE_ENTRYPOINT": "sdk",
            "CLAUDE_CONFIG_DIR": "/home/user/.claude",
        }
        config = mc.load_from_env(environ)
        self.assertEqual(config.model, "vendor/model[1m]")
        self.assertEqual(config.credential, SECRET)
        rendered = json.dumps(config.describe())
        self.assertNotIn(SECRET, rendered)
        self.assertNotIn("gateway.invalid", rendered)

    def test_load_from_env_requires_exactly_one_credential(self) -> None:
        environ = {
            "ANTHROPIC_BASE_URL": "https://gateway.invalid",
            "ANTHROPIC_MODEL": "m",
        }
        with self.assertRaises(mc.ConfigError):
            mc.load_from_env(environ)

    def test_named_token_env(self) -> None:
        config = mc.load_from_env(
            {
                "ANTHROPIC_BASE_URL": "https://gateway.invalid",
                "ANTHROPIC_MODEL": "m",
                "MY_PROVIDER_KEY": DUMMY,
            },
            token_env="MY_PROVIDER_KEY",
        )
        self.assertEqual(config.credential, DUMMY)
        self.assertEqual(config.credential_source, "env:MY_PROVIDER_KEY")


class IsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = mc.ProviderConfig(
            engine="claude-code",
            provider_id="unit",
            provider_name="Unit",
            model="unit/model",
            base_url="https://provider.invalid/anthropic",
            credential=SECRET,
            credential_kind="auth_token",
            credential_source="env:UNIT_TOKEN",
            source="unit",
        )
        self._dir = tempfile.TemporaryDirectory(prefix="isolation-", dir=_tempdir())
        self.root = Path(self._dir.name) / "runtime"

    def tearDown(self) -> None:
        self._dir.cleanup()

    def test_child_environment_is_minimal_and_pins_models(self) -> None:
        env = mc.build_isolated_env(self.config, self.root)
        self.assertEqual(env["ANTHROPIC_AUTH_TOKEN"], SECRET)
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertEqual(env["ANTHROPIC_MODEL"], "unit/model")
        for key in (
            "ANTHROPIC_SMALL_FAST_MODEL",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL",
            "ANTHROPIC_DEFAULT_SONNET_MODEL",
            "ANTHROPIC_DEFAULT_OPUS_MODEL",
        ):
            self.assertEqual(env[key], "unit/model")
        for key in (
            "CLAUDECODE",
            "CLAUDE_CODE_ENTRYPOINT",
            "CLAUDE_CODE_OAUTH_TOKEN",
            "ANTHROPIC_CUSTOM_HEADERS",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST",
        ):
            self.assertNotIn(key, env)
        self.assertTrue(env["HOME"].startswith(str(self.root)))
        self.assertTrue(env["CLAUDE_CONFIG_DIR"].startswith(str(self.root)))
        self.assertEqual(stat.S_IMODE(Path(env["CLAUDE_CONFIG_DIR"]).stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(Path(env["HOME"]).stat().st_mode), 0o700)


class RedactionTests(unittest.TestCase):
    def test_all_secret_representations_are_removed(self) -> None:
        representations = [
            SECRET,
            json.dumps(SECRET)[1:-1],
            urllib.parse.quote(SECRET, safe=""),
            urllib.parse.quote_plus(SECRET, safe=""),
            base64.b64encode(SECRET.encode()).decode(),
        ]
        text = " | ".join(representations)
        self.assertTrue(mc.contains_secret(text, [SECRET]))
        cleaned = mc.redact(text, [SECRET], endpoint_origins=["https://private.invalid:8443"])
        self.assertFalse(mc.contains_secret(cleaned, [SECRET]))
        self.assertIn("[REDACTED]", cleaned)

    def test_endpoint_origin_is_hashed_not_printed(self) -> None:
        config = mc.ProviderConfig(
            engine="claude-code",
            provider_id="unit",
            provider_name="Unit",
            model="m",
            base_url="https://private.invalid:8443/anthropic",
            credential=SECRET,
            credential_kind="auth_token",
            credential_source="env:UNIT_TOKEN",
            source="unit",
        )
        rendered = json.dumps(config.describe())
        self.assertNotIn("private.invalid", rendered)
        self.assertNotIn(SECRET, rendered)
        self.assertEqual(len(config.describe()["endpoint"]["originSha256"]), 16)


class ClassificationTests(unittest.TestCase):
    def test_connection_refused(self) -> None:
        result = mc.classify_failure(
            "API Error: Connection refused — a firewall or proxy may be blocking it (ECONNREFUSED)"
        )
        self.assertEqual(result["category"], "unavailable")
        self.assertTrue(result["retryable"])

    def test_rejected_credential(self) -> None:
        result = mc.classify_failure(
            "Failed to authenticate. API Error: 401 invalid api key"
        )
        self.assertEqual(result["category"], "auth")
        self.assertEqual(result["status"], 401)
        self.assertFalse(result["retryable"])

    def test_unavailable_model_and_reselect_hint(self) -> None:
        result = mc.classify_failure(
            "There's an issue with the selected model (fixture-model). It may not exist "
            'or you may not have access to it. Run --model to pick a different model. '
            '{"api_error_status":404}'
        )
        self.assertEqual(result["category"], "model_unavailable")
        self.assertEqual(result["status"], 404)
        self.assertTrue(result["reselectHint"])

    def test_provider_unavailable(self) -> None:
        result = mc.classify_failure("API Error: 503 mock provider is temporarily unavailable")
        self.assertEqual(result["category"], "provider_unavailable")
        self.assertEqual(result["status"], 503)

    def test_rate_limited_and_invalid_request(self) -> None:
        self.assertEqual(
            mc.classify_failure("API Error: 429 rate limit exceeded")["category"],
            "rate_limited",
        )
        self.assertEqual(
            mc.classify_failure("API Error: 400 invalid request")["category"],
            "invalid_request",
        )

    def test_unknown(self) -> None:
        self.assertEqual(mc.classify_failure("")["category"], "unknown")


class ModelIdentityTests(unittest.TestCase):
    def test_exact(self) -> None:
        result = mc.model_identity("vendor/model[1m]", ["vendor/model[1m]"])
        self.assertEqual(result["match"], "exact")

    def test_base_suffix(self) -> None:
        result = mc.model_identity("vendor/model[1m]", ["vendor/model"])
        self.assertEqual(result["match"], "base")
        result = mc.model_identity("vendor/model", ["vendor/model[1M]"])
        self.assertEqual(result["match"], "base")

    def test_vendor_prefix_is_not_stripped(self) -> None:
        result = mc.model_identity("vendor/model", ["model"])
        self.assertEqual(result["match"], "mismatch")


class PresetTests(unittest.TestCase):
    def test_deepseek_preset_from_upstream_catalog(self) -> None:
        config = mc.load_from_preset(
            "deepseek",
            model_id="deepseek-flash",
            environ={"DEEPSEEK_API_KEY": DUMMY},
        )
        self.assertEqual(config.provider_id, "deepseek")
        self.assertEqual(config.model, "deepseek-flash")
        self.assertEqual(config.base_url, "https://api.deepseek.com/anthropic")
        self.assertEqual(config.context_window, 1_048_576)
        self.assertEqual(config.credential, DUMMY)
        self.assertEqual(config.credential_source, "env:DEEPSEEK_API_KEY")
        rendered = json.dumps(config.describe())
        self.assertNotIn(DUMMY, rendered)
        self.assertNotIn("api.deepseek.com", rendered)

    def test_preset_requires_key_and_names_variable(self) -> None:
        with self.assertRaises(mc.ConfigError) as caught:
            mc.load_from_preset("deepseek", model_id="deepseek-flash", environ={})
        self.assertIn("DEEPSEEK_API_KEY", str(caught.exception))

    def test_unknown_preset_and_model(self) -> None:
        with self.assertRaises(mc.ConfigError):
            mc.load_from_preset("no-such-preset", environ={"X_API_KEY": DUMMY})
        with self.assertRaises(mc.ConfigError):
            mc.load_from_preset(
                "deepseek",
                model_id="no-such-model",
                environ={"DEEPSEEK_API_KEY": DUMMY},
            )


class VerifierSafetyTests(unittest.TestCase):
    def test_credential_scan_detects_a_leak(self) -> None:
        result = vm._credential_scan(["some provider output " + SECRET], [SECRET])
        self.assertFalse(result["ok"])
        self.assertGreaterEqual(result["detail"]["occurrences"], 1)

    def test_credential_scan_accepts_clean_output(self) -> None:
        result = vm._credential_scan(["no secrets here"], [SECRET])
        self.assertTrue(result["ok"])
        self.assertEqual(result["detail"]["occurrences"], 0)

    def test_public_check_strips_raw_and_scratch_keys(self) -> None:
        public = vm._public_check(
            {"name": "toolAction", "ok": True, "detail": {}, "_rawText": SECRET, "_nonce": "n"}
        )
        self.assertEqual(set(public), {"name", "ok", "detail"})
        self.assertNotIn(SECRET, json.dumps(public))

    def test_prompt_is_positional_before_variadic_tool_flag(self) -> None:
        args = vm._with_prompt(["-p", "--tools", "Write", "--allowedTools", "Write"], "hello")
        self.assertEqual(args[:2], ["-p", "hello"])
        self.assertIn("--tools", args)


class ExampleConfigTests(unittest.TestCase):
    def test_profile_example_is_credential_free(self) -> None:
        path = ROOT / "selfhost" / "models" / "profile.example.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(document["schemaVersion"], 1)
        self.assertEqual(document["engine"], "claude-code")
        self.assertEqual(document["modelMatch"], "exact")
        self.assertEqual(document["allowedModels"], [document["model"]])
        self.assertEqual(
            document["env"]["ANTHROPIC_AUTH_TOKEN"], "${ANTHROPIC_AUTH_TOKEN}"
        )
        self.assertNotIn("sk-", path.read_text(encoding="utf-8"))

    def test_versioned_example_has_no_literal_credential(self) -> None:
        path = ROOT / "selfhost" / "models" / "config.example.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        credential = document["env"]["ANTHROPIC_AUTH_TOKEN"]
        self.assertEqual(credential, "${DEEPSEEK_API_KEY}")
        raw = path.read_text(encoding="utf-8")
        self.assertNotIn("sk-", raw)
        # The example must load with the reference resolved from the environment.
        with tempfile.TemporaryDirectory(prefix="example-", dir=_tempdir()) as directory:
            copy = Path(directory) / "settings.json"
            copy.write_text(raw, encoding="utf-8")
            os.chmod(copy, 0o600)
            config = mc.load_from_settings(copy, environ={"DEEPSEEK_API_KEY": DUMMY})
            self.assertEqual(config.model, document["model"])
            self.assertEqual(config.credential, DUMMY)


if __name__ == "__main__":
    unittest.main(verbosity=2)
