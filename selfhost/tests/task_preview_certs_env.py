#!/usr/bin/env python3
"""Fully offline regression for certificate generation in the original-Web launcher.

The first `start` creates the loopback CA and server certificate with three
OpenSSL invocations. This test replaces `openssl` on PATH with a recorder and
sets synthetic model/SMTP markers in the parent environment. It proves that:

  * exactly three OpenSSL processes run (req, req, x509);
  * none of them inherits the model or SMTP credentials (values or key names);
  * a second call with existing certificates does not invoke OpenSSL at all;
  * the private key files keep 0600 and the certificates 0644.

No network, backend, browser, model or real credential is used. The synthetic
marker values are test-only and are never written into the evidence.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "selfhost" / "deploy" / "original-web.py"
MODEL_MARKER = "SYNTHETIC_MODEL_MARKER_7Q2"
SMTP_MARKER = "SYNTHETIC_SMTP_MARKER_7Q2"

FAKE_OPENSSL = r"""#!/bin/sh
log_path="{log}"
keyout=""
out=""
previous=""
for argument in "$@"; do
  if [ "$previous" = "-keyout" ]; then keyout="$argument"; previous=""; continue; fi
  if [ "$previous" = "-out" ]; then out="$argument"; previous=""; continue; fi
  case "$argument" in
    -keyout|-out) previous="$argument" ;;
  esac
done
[ -n "$keyout" ] && printf 'synthetic key %s %s\n' "$1" "$$" > "$keyout"
[ -n "$out" ] && printf 'synthetic cert %s %s\n' "$1" "$$" > "$out"
model=0
smtp=0
model_marker=0
smtp_marker=0
if [ -n "$ANTHROPIC_AUTH_TOKEN" ] || [ -n "$ANTHROPIC_API_KEY" ] || [ -n "$ANTHROPIC_BASE_URL" ]; then model=1; fi
if [ -n "$OPEN_CINDY_SMTP_PASSWORD" ] || [ -n "$OPEN_CINDY_SMTP_HOST" ] || [ -n "$OPEN_CINDY_SMTP_USER" ]; then smtp=1; fi
if [ "$ANTHROPIC_AUTH_TOKEN" = "{model_marker}" ]; then model_marker=1; fi
if [ "$OPEN_CINDY_SMTP_PASSWORD" = "{smtp_marker}" ]; then smtp_marker=1; fi
sensitive=""
for name in $(env | cut -d= -f1); do
  case "$name" in
    ANTHROPIC_*|OPEN_CINDY_SMTP_*) sensitive="$sensitive $name" ;;
  esac
done
checkend=0
for argument in "$@"; do [ "$argument" = "-checkend" ] && checkend=1; done
if [ "$checkend" = "1" ]; then subcommand="checkend"; else subcommand="$1"; fi
printf '{{"subcommand":"%s","modelInherited":%s,"smtpInherited":%s,"modelMarkerInherited":%s,"smtpMarkerInherited":%s,"sensitiveKeys":"%s"}}\n' \
  "$subcommand" "$model" "$smtp" "$model_marker" "$smtp_marker" "$sensitive" >> "$log_path"
if [ "$checkend" = "1" ] && [ -f "{renew_marker}" ]; then exit 1; fi
exit 0
"""


def load_launcher():
    spec = importlib.util.spec_from_file_location("original_web_under_test", LAUNCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CertificateEnvironmentTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="task-preview-certs-")
        self.addCleanup(self.folder.cleanup)
        work = Path(self.folder.name)
        self.state = work / "state"
        self.fake_dir = work / "bin"
        self.fake_dir.mkdir()
        self.log = work / "openssl-calls.jsonl"
        script = self.fake_dir / "openssl"
        script.write_text(FAKE_OPENSSL.format(log=str(self.log), model_marker=MODEL_MARKER,
                                              smtp_marker=SMTP_MARKER,
                                              renew_marker=str(work / "renew")), encoding="ascii")
        script.chmod(0o755)
        self.module = load_launcher()
        self.original_path = os.environ.get("PATH", "")
        self.original = {key: os.environ.get(key) for key in
                         (*self.module.MODEL_KEYS, *self.module.SMTP_KEYS)}

    def tearDown(self):
        os.environ["PATH"] = self.original_path
        for key, value in self.original.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def call_certs(self):
        os.environ["PATH"] = str(self.fake_dir) + os.pathsep + self.original_path
        # Replace every real model/SMTP value with synthetic or empty values; only the
        # markers below exist while the launcher runs.
        os.environ.update({
            "ANTHROPIC_BASE_URL": "https://synthetic.invalid",
            "ANTHROPIC_AUTH_TOKEN": MODEL_MARKER,
            "ANTHROPIC_API_KEY": "",
            "OPEN_CINDY_SMTP_HOST": "127.0.0.1",
            "OPEN_CINDY_SMTP_PORT": "1",
            "OPEN_CINDY_SMTP_FROM": "synthetic@example.test",
            "OPEN_CINDY_SMTP_MODE": "loopback",
            "OPEN_CINDY_SMTP_USER": "synthetic",
            "OPEN_CINDY_SMTP_PASSWORD": SMTP_MARKER,
        })
        return self.module.certs(self.state)

    def read_calls(self):
        if not self.log.is_file():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines() if line.strip()]

    def hashes(self):
        return {path.name: __import__("hashlib").sha256(path.read_bytes()).hexdigest()
                for path in (self.state / "certs").glob("*") if path.is_file()}

    def test_three_clean_openssl_calls_and_certificate_reuse(self):
        ca_pem, server_pem, server_key = self.call_certs()
        calls = self.read_calls()
        self.assertEqual([call["subcommand"] for call in calls], ["req", "req", "x509"])
        for call in calls:
            self.assertFalse(call["modelInherited"], call)
            self.assertFalse(call["smtpInherited"], call)
            self.assertFalse(call["modelMarkerInherited"], call)
            self.assertFalse(call["smtpMarkerInherited"], call)
            self.assertEqual(call["sensitiveKeys"].strip(), "", call)
        for path in (ca_pem, server_pem, server_key):
            self.assertTrue(path.is_file(), path)
        self.assertEqual((self.state / "certs" / "ca.key").stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.state / "certs" / "server.key").stat().st_mode & 0o777, 0o600)
        self.assertEqual(ca_pem.stat().st_mode & 0o777, 0o644)
        self.assertEqual(server_pem.stat().st_mode & 0o777, 0o644)

        first = self.hashes()
        self.log.unlink()
        again = self.call_certs()
        self.assertEqual(again, (ca_pem, server_pem, server_key))
        reuse_calls = self.read_calls()
        self.assertEqual([call["subcommand"] for call in reuse_calls], ["checkend", "checkend"])
        for call in reuse_calls:
            self.assertFalse(call["modelInherited"], call)
            self.assertFalse(call["smtpInherited"], call)
            self.assertEqual(call["sensitiveKeys"].strip(), "", call)
        self.assertEqual(self.hashes(), first)
        # A certificate inside the renewal window is regenerated with the same clean env.
        (Path(self.folder.name) / "renew").write_text("1", encoding="utf-8")
        self.log.unlink()
        renewed = self.call_certs()
        renewal_calls = self.read_calls()
        # `all(...)` short-circuits after the first expired certificate needs renewal.
        self.assertEqual([call["subcommand"] for call in renewal_calls],
                         ["checkend", "req", "req", "x509"])
        for call in renewal_calls:
            self.assertFalse(call["modelInherited"], call)
            self.assertFalse(call["smtpInherited"], call)
            self.assertEqual(call["sensitiveKeys"].strip(), "", call)
        self.assertNotEqual(self.hashes(), first)
        receipt = {"schemaVersion": 1, "opensslCalls": len(calls),
                   "subcommands": [call["subcommand"] for call in calls],
                   "cleanChildEnvironments": True, "certificateReused": True,
                   "reuseCheckCalls": len(reuse_calls), "renewed": True,
                   "privateKeyMode": "0600", "passed": True}
        (Path(self.folder.name) / "certs-env.json").write_text(
            json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
        print("CERTS-AUDIT " + json.dumps(receipt, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main(verbosity=2)
