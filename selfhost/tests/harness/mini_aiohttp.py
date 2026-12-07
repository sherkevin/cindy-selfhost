"""Test-only aiohttp-compatible request/response surface.

The checked-in image-attachment E2E test needs the production Chat Server
handlers when the environment has no aiohttp package.  This module supplies
only the framework surface those handlers use.  It is not imported by any
production module; callers must opt in with ``install()`` before importing
``selfhost.chat.server``.
"""

from __future__ import annotations

import json
import re
from types import ModuleType, SimpleNamespace
import sys


class WSMsgType:
    TEXT = "TEXT"


class HTTPRequestEntityTooLarge(Exception):
    pass


class Headers:
    def __init__(self, values=None):
        self.rows = [(str(k), str(v)) for k, v in (values or {}).items()]

    def get(self, key, default=None):
        for name, value in self.rows:
            if str(name).lower() == str(key).lower():
                return value
        return default

    def getall(self, key, default=None):
        found = [value for name, value in self.rows if str(name).lower() == str(key).lower()]
        return found if found else ([] if default is None else default)

    def __getitem__(self, key):
        value = self.get(key)
        if value is None:
            raise KeyError(key)
        return value

    def items(self):
        return list(self.rows)

    def __iter__(self):
        return (name for name, _ in self.rows)

    def __contains__(self, key):
        return self.get(key) is not None


class MultiDict:
    def __init__(self, rows=None):
        self.rows = list(rows or [])

    def get(self, key, default=None):
        for name, value in self.rows:
            if name == key:
                return value
        return default

    def __getitem__(self, key):
        value = self.get(key)
        if value is None:
            raise KeyError(key)
        return value

    def __iter__(self):
        return (name for name, _ in self.rows)

    def __len__(self):
        return len({name for name, _ in self.rows})


class Request:
    def __init__(self, method, url, headers=None, body=b"", params=None):
        from urllib.parse import parse_qsl, urlsplit

        parsed = urlsplit(url)
        self.method = method.upper()
        self.path = parsed.path
        rows = parse_qsl(parsed.query, keep_blank_values=True)
        if params:
            items = params.items() if isinstance(params, dict) else params
            rows += [(str(k), str(v)) for k, v in items]
        self.query = MultiDict(rows)
        self.headers = Headers(headers or {})
        self._body = body
        self.match_info = MatchInfo({}, None)

    @property
    def content_type(self):
        return (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()

    @property
    def can_read_body(self):
        return bool(self._body)

    async def json(self):
        if not self._body:
            raise ValueError("empty body")
        return json.loads(self._body.decode())

    def clone(self, **_kwargs):
        return self


class MatchInfo(dict):
    def __init__(self, values, route):
        super().__init__(values)
        self.route = route


class Response:
    def __init__(self, *, status=200, body=b"", headers=None, content_type=None, text=None):
        self.status = status
        self.headers = Headers(headers)
        if text is not None:
            body = str(text).encode()
            if content_type and self.headers.get("Content-Type") is None:
                self.headers.rows.append(("Content-Type", content_type))
        self.body = body


class StreamResponse(Response):
    def __init__(self, *, status=200, headers=None):
        super().__init__(status=status, headers=headers)
        self.chunks = []

    async def prepare(self, _request):
        return self

    async def write(self, data):
        self.chunks.append(bytes(data))

    async def write_eof(self):
        self.body = b"".join(self.chunks)
        return self


def json_response(data, *, status=200, headers=None):
    return Response(
        status=status,
        body=json.dumps(data, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json", **(headers or {})},
    )


def middleware(function):
    return function


class Route:
    def __init__(self, method, path, handler, name=None):
        self.method = method.upper() if method not in ("*", None) else "*"
        self.path = path
        self.handler = handler
        self.name = name
        self.regex = self._compile(path)

    @staticmethod
    def _compile(path):
        parts = []
        index = 0
        for match in re.finditer(r"\{([A-Za-z_][A-Za-z0-9_]*)(?::([^}]+))?\}", path):
            parts.append(re.escape(path[index:match.start()]))
            name, pattern = match.group(1), match.group(2) or r"[^/]+"
            parts.append(f"(?P<{name}>{pattern})")
            index = match.end()
        parts.append(re.escape(path[index:]))
        return re.compile("^" + "".join(parts) + "$")

    def match(self, method, path):
        if self.method != "*" and self.method != method.upper():
            return None
        match = self.regex.match(path)
        return {key: value for key, value in match.groupdict().items()} if match else None


class Router:
    def __init__(self):
        self.routes = []

    def add_route(self, method, path, handler, name=None):
        self.routes.append(Route(method, path, handler, name))

    def add_get(self, path, handler, allow_head=True, name=None):
        self.add_route("GET", path, handler, name)

    def add_post(self, path, handler, name=None):
        self.add_route("POST", path, handler, name)

    def match(self, method, path):
        for route in self.routes:
            info = route.match(method, path)
            if info is not None:
                return route, info
        return None, None


class Application:
    def __init__(self, *, middlewares=(), client_max_size=1024**2):
        self.router = Router()
        self.middlewares = list(middlewares)
        self.client_max_size = client_max_size
        self.on_shutdown = []
        self.on_cleanup = []
        self.cleanup_ctx = []


class WebSocketResponse(Response):
    def __init__(self, *_args, **_kwargs):
        super().__init__()

    async def prepare(self, _request):
        return self


def run_app(*_args, **_kwargs):
    raise RuntimeError("test-only mini_aiohttp does not run a server")


def install() -> ModuleType:
    """Install the compatibility modules and return the fake ``aiohttp``."""
    if "aiohttp" in sys.modules and not getattr(sys.modules["aiohttp"], "_cindy_mini", False):
        raise RuntimeError("a real aiohttp is already imported")
    web = ModuleType("aiohttp.web")
    for name in (
        "WSMsgType", "HTTPRequestEntityTooLarge", "Headers", "MultiDict", "Request",
        "MatchInfo", "Response", "StreamResponse", "json_response", "middleware",
        "Route", "Router", "Application", "WebSocketResponse", "run_app",
    ):
        setattr(web, name, globals()[name])
    module = ModuleType("aiohttp")
    module._cindy_mini = True
    module.web = web
    module.WSMsgType = WSMsgType
    sys.modules["aiohttp"] = module
    sys.modules["aiohttp.web"] = web
    return module
