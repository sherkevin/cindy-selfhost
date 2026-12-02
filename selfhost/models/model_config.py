"""BYOK model configuration adapter for the native Claude Code engine.

This module deliberately reuses the two configuration sources the upstream
product already relies on instead of inventing a parallel model registry:

* Claude Code's native ``--settings`` JSON shape (``model`` plus the
  ``ANTHROPIC_BASE_URL`` / ``ANTHROPIC_*_TOKEN`` / ``ANTHROPIC_MODEL`` env
  contract).  Claude Code is spawned with an isolated ``CLAUDE_CONFIG_DIR`` and
  a minimal environment; the settings file itself is never handed to the CLI.
* The upstream ``@cindy/model-providers`` preset catalog
  (``packages/model-providers/catalog/providers.json``) for provider/model
  selection and the per-engine base URL.

Secrets are kept in memory only.  A credential may come from an environment
variable or from a private settings file.  ``ProviderConfig`` never renders the
credential in ``repr``/``describe`` and every helper in this module that
formats text goes through :func:`redact` / :func:`contains_secret`.

The adapter intentionally accepts only a small, documented env allowlist.  The
verifier pins the small/fast/alias model variables to the configured model so a
default Anthropic model or a fallback model can never be reached by accident.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import ipaddress
import json
import os
import re
import stat
import urllib.parse
from pathlib import Path
from typing import Any, Mapping, MutableMapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
CATALOG_PATH = REPO_ROOT / "packages" / "model-providers" / "catalog" / "providers.json"

MAX_SETTINGS_BYTES = 1_048_576
MAX_MODEL_LENGTH = 200
MAX_CREDENTIAL_LENGTH = 4096

SECRET_ENV_KEYS = ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")

# Native Claude Code settings env keys accepted by this adapter.  The three
# alias variables are accepted because native settings files may contain them,
# but the verifier overrides them with the selected model (see build_isolated_env).
ALLOWED_SETTINGS_ENV_KEYS = frozenset(
    {
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_MODEL",
        "ANTHROPIC_SMALL_FAST_MODEL",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL",
        "ANTHROPIC_DEFAULT_SONNET_MODEL",
        "ANTHROPIC_DEFAULT_OPUS_MODEL",
        "CLAUDE_CODE_MAX_CONTEXT_TOKENS",
        "API_TIMEOUT_MS",
    }
)

_ENV_REF = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
_SECRET_ESCAPE_CHARS = re.compile(r"[\s\x00-\x1f\x7f]")

# A fixed PATH is used instead of inheriting the caller's PATH.  The native
# binary is always invoked by its resolved absolute path.
_BASE_PATH = "/usr/local/bin:/usr/bin:/bin"


class ConfigError(Exception):
    """Configuration is missing, ambiguous or unsafe.

    Messages must never contain credential values; callers may print them.
    """


@dataclasses.dataclass(frozen=True)
class ProviderConfig:
    """Validated Claude Code provider configuration.  ``credential`` is secret."""

    engine: str
    provider_id: str
    provider_name: str
    model: str
    base_url: str
    credential: str = dataclasses.field(repr=False)
    credential_kind: str
    credential_source: str
    source: str
    context_window: int | None = None
    extra_env: Mapping[str, str] = dataclasses.field(default_factory=dict)

    def describe(self) -> dict[str, Any]:
        """Return a JSON-safe, credential-free description for reports."""
        parsed = urllib.parse.urlsplit(self.base_url)
        return {
            "engine": self.engine,
            "providerId": self.provider_id,
            "providerName": self.provider_name,
            "model": self.model,
            "source": self.source,
            "endpoint": {
                "kind": endpoint_kind(self.base_url),
                "scheme": parsed.scheme,
                # The host is intentionally hashed so a private gateway name is
                # not copied into operator evidence or terminal logs.
                "originSha256": hashlib.sha256(
                    f"{parsed.scheme}://{parsed.netloc}".encode("utf-8")
                ).hexdigest()[:16],
            },
            "credential": {
                "kind": self.credential_kind,
                "source": self.credential_source,
                "present": bool(self.credential),
            },
            "contextWindow": self.context_window,
            "forcedModelEnvKeys": [
                "ANTHROPIC_MODEL",
                "ANTHROPIC_SMALL_FAST_MODEL",
                "ANTHROPIC_DEFAULT_HAIKU_MODEL",
                "ANTHROPIC_DEFAULT_SONNET_MODEL",
                "ANTHROPIC_DEFAULT_OPUS_MODEL",
            ],
        }


def endpoint_kind(base_url: str) -> str:
    parsed = urllib.parse.urlsplit(base_url)
    if parsed.scheme == "http" and is_loopback_host(parsed.hostname or ""):
        return "loopback-http"
    return "custom-https" if parsed.scheme == "https" else "other"


def is_loopback_host(hostname: str) -> bool:
    if hostname in {"localhost", "::1"}:
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def validate_base_url(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("ANTHROPIC_BASE_URL is missing")
    value = value.strip()
    if len(value) > 2048:
        raise ConfigError("ANTHROPIC_BASE_URL is too long")
    if any(ch.isspace() for ch in value):
        raise ConfigError("ANTHROPIC_BASE_URL contains whitespace")
    if value.startswith("<") or "${" in value:
        raise ConfigError("ANTHROPIC_BASE_URL still contains a placeholder")
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme not in {"http", "https"}:
        raise ConfigError("ANTHROPIC_BASE_URL must use https (or http on loopback)")
    if parsed.username or parsed.password:
        raise ConfigError("ANTHROPIC_BASE_URL must not embed user info")
    if parsed.query or parsed.fragment:
        raise ConfigError("ANTHROPIC_BASE_URL must not contain a query or fragment")
    if not parsed.hostname:
        raise ConfigError("ANTHROPIC_BASE_URL has no host")
    if parsed.scheme == "http" and not is_loopback_host(parsed.hostname):
        raise ConfigError("plain http is only allowed for loopback test endpoints")
    # Keep the path exactly as configured; only drop trailing slashes so the
    # CLI's /v1/messages suffix is not doubled.
    path = parsed.path.rstrip("/")
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment)
    )


def validate_model(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("model is missing")
    value = value.strip()
    if len(value) > MAX_MODEL_LENGTH:
        raise ConfigError("model id is too long")
    if _SECRET_ESCAPE_CHARS.search(value):
        raise ConfigError("model id contains whitespace or control characters")
    if value.startswith("<") or value.endswith(">") or "${" in value:
        raise ConfigError("model id still contains a placeholder")
    return value


def _validate_credential(value: Any, *, source: str) -> str:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"credential from {source} is empty")
    value = value.strip()
    if len(value) > MAX_CREDENTIAL_LENGTH:
        raise ConfigError(f"credential from {source} is too long")
    if _SECRET_ESCAPE_CHARS.search(value):
        raise ConfigError(f"credential from {source} contains whitespace or control characters")
    lowered = value.lower()
    if value.startswith("<") or "${" in value or lowered in {"changeme", "todo", "none", "null", "placeholder"}:
        raise ConfigError(f"credential from {source} still looks like a placeholder")
    return value


def _resolve_credential_reference(
    raw: Any, environ: Mapping[str, str]
) -> tuple[str, str]:
    if not isinstance(raw, str) or not raw.strip():
        raise ConfigError("credential value is empty")
    match = _ENV_REF.match(raw.strip())
    if match:
        name = match.group(1)
        if name not in environ:
            raise ConfigError(f"credential environment variable {name} is not set")
        return _validate_credential(environ[name], source=f"env:{name}"), f"env:{name}"
    return _validate_credential(raw, source="settings-file"), "settings-file"


def _check_private_settings_file(path: Path) -> None:
    try:
        info = path.stat()
    except OSError as exc:
        raise ConfigError(f"cannot stat settings file: {exc.strerror or exc}") from None
    if not stat.S_ISREG(info.st_mode):
        raise ConfigError("settings path is not a regular file")
    if info.st_size > MAX_SETTINGS_BYTES:
        raise ConfigError("settings file is larger than 1 MiB")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise ConfigError(
            "settings file with a literal credential must not be accessible by group/others; "
            f"run chmod 600 {path}"
        )


def _parse_context_window(env: Mapping[str, Any]) -> int | None:
    raw = env.get("CLAUDE_CODE_MAX_CONTEXT_TOKENS")
    if raw is None:
        return None
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str) and re.fullmatch(r"[1-9][0-9]{0,8}", raw.strip()):
        value = int(raw.strip())
    else:
        raise ConfigError("CLAUDE_CODE_MAX_CONTEXT_TOKENS must be a positive integer")
    if value <= 0:
        raise ConfigError("CLAUDE_CODE_MAX_CONTEXT_TOKENS must be a positive integer")
    return value


def _extra_env(env: Mapping[str, Any]) -> dict[str, str]:
    extra: dict[str, str] = {}
    timeout = env.get("API_TIMEOUT_MS")
    if timeout is not None:
        if isinstance(timeout, int):
            value = timeout
        elif isinstance(timeout, str) and re.fullmatch(r"[1-9][0-9]{0,8}", timeout.strip()):
            value = int(timeout.strip())
        else:
            raise ConfigError("API_TIMEOUT_MS must be a positive integer")
        extra["API_TIMEOUT_MS"] = str(value)
    return extra


def load_from_settings(
    path: str | os.PathLike[str],
    *,
    environ: Mapping[str, str] | None = None,
    model_override: str | None = None,
) -> ProviderConfig:
    """Load a native Claude Code settings JSON with a BYOK provider route.

    Accepted shape (extra top-level keys are ignored)::

        {
          "model": "<model id>",
          "providerId": "optional-stable-id",
          "providerName": "optional display name",
          "env": {
            "ANTHROPIC_BASE_URL": "https://...",
            "ANTHROPIC_AUTH_TOKEN": "${DEEPSEEK_API_KEY}"
          }
        }

    ``${NAME}`` credential references are resolved from the caller's
    environment; a literal credential is accepted only from a 0600 file.  The
    file is parsed by this adapter and is never passed to the Claude CLI, so
    unrelated native settings (hooks, permissions, plugins) cannot take effect.
    """
    environ = os.environ if environ is None else environ
    settings_path = Path(path).expanduser()
    try:
        info = settings_path.stat()
    except OSError as exc:
        raise ConfigError(f"cannot stat settings file: {exc.strerror or exc}") from None
    if not stat.S_ISREG(info.st_mode):
        raise ConfigError("settings path is not a regular file")
    if info.st_size > MAX_SETTINGS_BYTES:
        raise ConfigError("settings file is larger than 1 MiB")
    try:
        document = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError) as exc:
        raise ConfigError(f"cannot read settings file: {getattr(exc, 'strerror', None) or exc}") from None
    except json.JSONDecodeError as exc:
        raise ConfigError(f"settings file is not valid JSON (line {exc.lineno})") from None
    if not isinstance(document, dict):
        raise ConfigError("settings file must contain a JSON object")

    env = document.get("env", {})
    if not isinstance(env, dict):
        raise ConfigError("settings env must be a JSON object")
    unknown = sorted(str(key) for key in env if key not in ALLOWED_SETTINGS_ENV_KEYS)
    if unknown:
        raise ConfigError(
            "settings env contains unsupported keys: " + ", ".join(unknown)
        )

    credential_keys = [key for key in SECRET_ENV_KEYS if key in env]
    if len(credential_keys) != 1:
        raise ConfigError(
            "settings env must contain exactly one of ANTHROPIC_AUTH_TOKEN or ANTHROPIC_API_KEY"
        )
    credential_key = credential_keys[0]
    credential, credential_source = _resolve_credential_reference(
        env[credential_key], environ
    )
    if credential_source == "settings-file":
        _check_private_settings_file(settings_path)

    model = (
        model_override
        or document.get("model")
        or env.get("ANTHROPIC_MODEL")
    )
    model = validate_model(model)
    base_url = validate_base_url(env.get("ANTHROPIC_BASE_URL"))
    provider_id = document.get("providerId", "native-settings")
    provider_name = document.get("providerName", "Claude Code native settings")
    if not isinstance(provider_id, str) or not provider_id.strip():
        raise ConfigError("providerId must be a non-empty string")
    if not isinstance(provider_name, str) or not provider_name.strip():
        raise ConfigError("providerName must be a non-empty string")

    return ProviderConfig(
        engine="claude-code",
        provider_id=provider_id.strip()[:100],
        provider_name=provider_name.strip()[:200],
        model=model,
        base_url=base_url,
        credential=credential,
        credential_kind="auth_token" if credential_key == "ANTHROPIC_AUTH_TOKEN" else "api_key",
        credential_source=credential_source,
        source="native-settings",
        context_window=_parse_context_window(env),
        extra_env=_extra_env(env),
    )


def load_from_env(
    environ: Mapping[str, str] | None = None,
    *,
    model: str | None = None,
    base_url: str | None = None,
    token_env: str | None = None,
) -> ProviderConfig:
    """Load a provider route from the ambient Claude Code environment.

    Only the named provider variables are read; session variables such as
    ``CLAUDECODE``, ``CLAUDE_CODE_ENTRYPOINT`` and ``CLAUDE_CONFIG_DIR`` are
    never inherited by the child process.
    """
    environ = os.environ if environ is None else environ
    resolved_model = validate_model(
        model
        or environ.get("ANTHROPIC_MODEL")
        or environ.get("CINDY_MODEL_PREVIEW_MODEL")
    )
    resolved_base = validate_base_url(base_url or environ.get("ANTHROPIC_BASE_URL"))

    if token_env:
        if token_env not in environ:
            raise ConfigError(f"credential environment variable {token_env} is not set")
        credential = _validate_credential(environ[token_env], source=f"env:{token_env}")
        kind = "auth_token"
        source = f"env:{token_env}"
    else:
        present = [key for key in SECRET_ENV_KEYS if environ.get(key)]
        if len(present) != 1:
            raise ConfigError(
                "ambient environment must contain exactly one of ANTHROPIC_AUTH_TOKEN or ANTHROPIC_API_KEY"
            )
        credential = _validate_credential(environ[present[0]], source=f"env:{present[0]}")
        kind = "auth_token" if present[0] == "ANTHROPIC_AUTH_TOKEN" else "api_key"
        source = f"env:{present[0]}"

    return ProviderConfig(
        engine="claude-code",
        provider_id=environ.get("CINDY_MODEL_PREVIEW_PROVIDER_ID", "ambient-env")[:100],
        provider_name=environ.get(
            "CINDY_MODEL_PREVIEW_PROVIDER_NAME", "Ambient Claude Code BYOK provider"
        )[:200],
        model=resolved_model,
        base_url=resolved_base,
        credential=credential,
        credential_kind=kind,
        credential_source=source,
        source="ambient-env",
    )


def load_catalog(path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    catalog_path = Path(path) if path is not None else CATALOG_PATH
    try:
        raw = catalog_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(
            f"upstream model-providers catalog is not readable: {catalog_path} "
            f"({exc.strerror or exc})"
        ) from None
    try:
        document = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"upstream model-providers catalog is not valid JSON (line {exc.lineno})") from None
    if not isinstance(document, dict):
        raise ConfigError("upstream model-providers catalog has an unexpected shape")
    return document


def preset_models(preset: Mapping[str, Any]) -> list[dict[str, Any]]:
    models = preset.get("models")
    if not isinstance(models, list) or not models:
        return []
    return [model for model in models if isinstance(model, dict)]


def load_from_preset(
    preset_id: str,
    *,
    model_id: str | None = None,
    environ: Mapping[str, str] | None = None,
    token_env: str | None = None,
    catalog: Mapping[str, Any] | None = None,
) -> ProviderConfig:
    """Build a route from the upstream provider/model preset catalog.

    The catalog is the same source the desktop picker uses.  The credential is
    read from an environment variable only (``<PRESET>_API_KEY`` by default);
    preset files in the repository never contain a key.
    """
    environ = os.environ if environ is None else environ
    document = dict(catalog) if catalog is not None else load_catalog()
    presets = document.get("presets")
    if not isinstance(presets, list):
        raise ConfigError("upstream catalog has no presets list")
    preset = next(
        (entry for entry in presets if isinstance(entry, dict) and entry.get("id") == preset_id),
        None,
    )
    if preset is None:
        available = [str(entry.get("id")) for entry in presets if isinstance(entry, dict)]
        raise ConfigError(
            f"preset {preset_id!r} is not in the upstream catalog; available presets: "
            + ", ".join(available[:40])
        )
    runtimes = preset.get("runtimes")
    runtime = runtimes.get("claude-code") if isinstance(runtimes, dict) else None
    if not isinstance(runtime, dict) or not runtime.get("baseUrl"):
        raise ConfigError(f"preset {preset_id!r} has no claude-code runtime endpoint")
    base_url = validate_base_url(runtime["baseUrl"])

    models = preset_models(preset)
    selectable = [
        model
        for model in models
        if not model.get("engines") or "claude-code" in model.get("engines", [])
    ]
    if model_id is None:
        if not selectable:
            raise ConfigError(f"preset {preset_id!r} has no model usable with claude-code")
        selected = selectable[0]
    else:
        selected = next((model for model in models if model.get("id") == model_id), None)
        if selected is None:
            ids = [str(model.get("id")) for model in models]
            raise ConfigError(
                f"preset {preset_id!r} has no model {model_id!r}; models: " + ", ".join(ids)
            )
        if selected.get("engines") and "claude-code" not in selected["engines"]:
            raise ConfigError(
                f"preset model {model_id!r} is not selectable for the claude-code engine"
            )
    model = validate_model(selected.get("id"))

    env_name = token_env or re.sub(r"[^A-Z0-9]+", "_", preset_id.upper()) + "_API_KEY"
    if env_name not in environ or not environ[env_name]:
        raise ConfigError(
            f"preset {preset_id!r} requires an API key in environment variable {env_name}; "
            "the value is never read from the repository"
        )
    credential = _validate_credential(environ[env_name], source=f"env:{env_name}")

    context_window = selected.get("contextWindow")
    if context_window is not None and (
        not isinstance(context_window, int) or context_window <= 0
    ):
        context_window = None

    return ProviderConfig(
        engine="claude-code",
        provider_id=preset_id,
        provider_name=str(preset.get("name") or preset_id)[:200],
        model=model,
        base_url=base_url,
        credential=credential,
        credential_kind="auth_token",
        credential_source=f"env:{env_name}",
        source="upstream-preset",
        context_window=context_window,
    )


def build_isolated_env(
    config: ProviderConfig,
    root: str | os.PathLike[str],
) -> dict[str, str]:
    """Create a private runtime tree and a minimal child environment.

    Nothing is inherited from ``os.environ``.  In particular the caller's
    ``HOME``, ``CLAUDE_CONFIG_DIR``, ``CLAUDECODE`` session markers, proxy
    variables and any other provider credentials are absent.
    """
    root_path = Path(root)
    layout = {
        "HOME": root_path / "home",
        "CLAUDE_CONFIG_DIR": root_path / "claude",
        "XDG_CACHE_HOME": root_path / "cache",
        "XDG_CONFIG_HOME": root_path / "config",
        "XDG_STATE_HOME": root_path / "state",
        "XDG_DATA_HOME": root_path / "data",
        "TMPDIR": root_path / "tmp",
    }
    root_path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(root_path, 0o700)
    for path in layout.values():
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(path, 0o700)
    workspace = root_path / "workspace"
    workspace.mkdir(mode=0o700, exist_ok=True)
    os.chmod(workspace, 0o700)

    env: dict[str, str] = {
        "PATH": _BASE_PATH,
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HOME": str(layout["HOME"]),
        "CLAUDE_CONFIG_DIR": str(layout["CLAUDE_CONFIG_DIR"]),
        "XDG_CACHE_HOME": str(layout["XDG_CACHE_HOME"]),
        "XDG_CONFIG_HOME": str(layout["XDG_CONFIG_HOME"]),
        "XDG_STATE_HOME": str(layout["XDG_STATE_HOME"]),
        "XDG_DATA_HOME": str(layout["XDG_DATA_HOME"]),
        "TMPDIR": str(layout["TMPDIR"]),
        "ANTHROPIC_BASE_URL": config.base_url,
        "ANTHROPIC_MODEL": config.model,
        # Pin every native alias/small-model route to the verified model so no
        # hidden default Anthropic or fallback model can be called.
        "ANTHROPIC_SMALL_FAST_MODEL": config.model,
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": config.model,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": config.model,
        "ANTHROPIC_DEFAULT_OPUS_MODEL": config.model,
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "DISABLE_AUTOUPDATER": "1",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
    }
    credential_env_key = (
        "ANTHROPIC_AUTH_TOKEN" if config.credential_kind == "auth_token" else "ANTHROPIC_API_KEY"
    )
    env[credential_env_key] = config.credential
    if config.context_window:
        env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] = str(config.context_window)
    env.update(config.extra_env)
    return env


def secret_variants(secrets: Sequence[str]) -> tuple[str, ...]:
    """All representations of a secret that could appear in text output."""
    variants: set[str] = set()
    for secret in secrets:
        if not secret:
            continue
        variants.add(secret)
        variants.add(json.dumps(secret)[1:-1])
        variants.add(urllib.parse.quote(secret, safe=""))
        variants.add(urllib.parse.quote_plus(secret, safe=""))
        variants.add(base64.b64encode(secret.encode("utf-8")).decode("ascii"))
    return tuple(sorted((item for item in variants if len(item) >= 6), key=len, reverse=True))


def redact(text: str, secrets: Sequence[str], *, endpoint_origins: Sequence[str] = ()) -> str:
    """Replace credentials (and optionally endpoint origins) in diagnostic text."""
    for origin in sorted({item for item in endpoint_origins if item}, key=len, reverse=True):
        text = text.replace(origin, "[endpoint]")
        parsed = urllib.parse.urlsplit(origin)
        if parsed.netloc:
            text = text.replace(parsed.netloc, "[endpoint]")
    for variant in secret_variants(secrets):
        text = text.replace(variant, "[REDACTED]")
    return text


def contains_secret(text: str, secrets: Sequence[str]) -> bool:
    return any(variant in text for variant in secret_variants(secrets))


def normalize_model_id(model: str) -> str:
    """Normalize only the documented 1M routing suffix, never vendor prefixes."""
    return re.sub(r"\[1m\]$", "", model.strip(), flags=re.IGNORECASE)


def model_identity(configured_model: str, reported_models: Sequence[str]) -> dict[str, Any]:
    """Compare the configured model with the CLI's ``modelUsage`` keys."""
    configured = normalize_model_id(configured_model)
    keys = [str(item) for item in reported_models if item]
    exact = [item for item in keys if item == configured_model]
    base = [item for item in keys if normalize_model_id(item) == configured]
    if exact:
        match = "exact"
    elif base:
        match = "base"
    else:
        match = "mismatch"
    return {
        "match": match,
        "configuredModel": configured_model,
        "reportedModels": keys,
        "matchedModel": (exact or base or [None])[0],
    }


def classify_failure(text: str) -> dict[str, Any]:
    """Classify a native CLI/provider failure without echoing the raw text."""
    lowered = (text or "").lower()
    status_match = re.search(r"(?:\bapi[_ ]error[_ ]status\b|\bstatus(?:\s+code)?\b|\bapi error:)\D{0,12}(\d{3})", lowered)
    status = int(status_match.group(1)) if status_match else None
    if status is None:
        bare = re.search(r"\b(401|403|404|400|408|409|429|500|502|503|529)\b", lowered)
        status = int(bare.group(1)) if bare else None

    reselect_hint = "--model" in lowered or (
        "selected model" in lowered and ("may not exist" in lowered or "access" in lowered)
    )
    if any(
        marker in lowered
        for marker in (
            "connection refused",
            "econnrefused",
            "econnreset",
            "enotfound",
            "unable to connect",
            "fetch failed",
            "network error",
            "socket hang up",
            "timed out",
            "timeout",
        )
    ):
        category = "unavailable"
        retryable = True
    elif status in {401, 403} or any(
        marker in lowered
        for marker in (
            "failed to authenticate",
            "authentication_error",
            "invalid api key",
            "invalid x-api-key",
            "unauthorized",
            "permission_error",
            "forbidden",
        )
    ):
        category = "auth"
        retryable = False
    elif status == 404 or "model not found" in lowered or (
        "model" in lowered and ("unknown model" in lowered or "does not exist" in lowered)
    ):
        category = "model_unavailable"
        retryable = False
    elif status == 429 or "rate limit" in lowered or "too many requests" in lowered:
        category = "rate_limited"
        retryable = True
    elif status in {500, 502, 503, 504, 529} or "overloaded" in lowered or "server-side issue" in lowered:
        category = "provider_unavailable"
        retryable = True
    elif status == 400 or "invalid_request_error" in lowered or "api error: 400" in lowered:
        category = "invalid_request"
        retryable = False
    elif "budget" in lowered:
        category = "budget_exceeded"
        retryable = False
    else:
        category = "unknown"
        retryable = False
    return {
        "category": category,
        "status": status,
        "retryable": retryable,
        "reselectHint": bool(reselect_hint),
    }


def summarize_failure(text: str, secrets: Sequence[str], *, endpoint_origins: Sequence[str] = ()) -> str:
    """One-line, redacted diagnostic suitable for terminal/report output."""
    cleaned = redact(text or "", secrets, endpoint_origins=endpoint_origins)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:400]
