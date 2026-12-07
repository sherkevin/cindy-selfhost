"""Desktop sign-in approved from the official mobile web page.

This is the P0 direction of D06-02: an unauthenticated desktop asks the identity
service for a short-lived, single-use sign-in request.  The QR code contains an
opaque scan token and points at the operator's own ``/device-sign-in/`` page.
The phone opens that page in a browser, authenticates as a personal web session,
explicitly approves the desktop, and the desktop collects one fresh session with
its private polling secret.

The older ``/api/auth/qr-login/handoffs`` flow remains unchanged: it signs in a
phone after an already signed-in desktop approves the request.  Keeping the
directions and tables separate prevents either flow from weakening the other's
session checks.
"""
import base64
from datetime import datetime, timezone
import hashlib
import hmac
from pathlib import Path
import re
import secrets

from auth import REFRESH_SECONDS
from store import check, digest, string

TTL = 120
SCHEMA = """
CREATE TABLE IF NOT EXISTS desktop_qr_handoffs (
    id TEXT PRIMARY KEY,
    scan_hash TEXT NOT NULL,
    poll_hash TEXT NOT NULL,
    device TEXT NOT NULL,
    expires INTEGER NOT NULL,
    status TEXT NOT NULL,
    actor TEXT REFERENCES actors(id),
    approver_session TEXT REFERENCES login_sessions(id) ON DELETE SET NULL,
    name TEXT,
    platform TEXT
);
CREATE INDEX IF NOT EXISTS desktop_qr_expiry ON desktop_qr_handoffs(expires);
"""


def verifier_hash(secret):
    """The base64url SHA-256 digest of a client-held polling secret."""
    raw = hashlib.sha256(secret.encode("ascii")).digest()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def expires(row):
    return datetime.fromtimestamp(row["expires"], timezone.utc).isoformat()


def _scan(value):
    value = string(value, 256)
    check(re.fullmatch(r"[A-Za-z0-9_-]{32,256}", value), "INVALID_QR_LOGIN", 401)
    return value


def _poll_secret(value):
    check(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{43,128}", value),
          "INVALID_QR_LOGIN", 401)
    return value


def _optional_string(value, length):
    if value is None:
        return None
    return string(value, length)


class DesktopQrLogin:
    """State machine shared by the HTTP adapter and the protocol tests."""

    def __init__(self, auth, region):
        self.auth, self.db, self.region = auth, auth.db, region
        self.db.executescript(SCHEMA)

    def row(self, ident):
        return self.db.execute("SELECT * FROM desktop_qr_handoffs WHERE id=?", (ident,)).fetchone()

    def _validate_scan(self, row, scan_token):
        scan_token = _scan(scan_token)
        check(row and hmac.compare_digest(digest(scan_token), row["scan_hash"]),
              "INVALID_QR_LOGIN", 401)

    def _validate_poll(self, row, poll_secret):
        poll_secret = _poll_secret(poll_secret)
        check(row and hmac.compare_digest(verifier_hash(poll_secret), row["poll_hash"]),
              "INVALID_QR_LOGIN", 401)

    @staticmethod
    def _public_status(row, now):
        if row["expires"] <= now and row["status"] != "collected":
            return "expired"
        return row["status"]

    def create(self, body, now):
        poll_hash = body.get("pollSecretHash")
        check(isinstance(poll_hash, str) and re.fullmatch(r"[A-Za-z0-9_-]{43}", poll_hash),
              "INVALID_QR_LOGIN")
        check(body.get("clientType") == "desktop", "QR_LOGIN_DESKTOP_REQUIRED", 403)
        device = string(body.get("deviceId"), 256)
        name = _optional_string(body.get("deviceName"), 64)
        platform = _optional_string(body.get("platform"), 16)
        self.db.execute("DELETE FROM desktop_qr_handoffs WHERE expires<=?", (now,))
        ident, scan = secrets.token_urlsafe(24), secrets.token_urlsafe(32)
        self.db.execute(
            """INSERT INTO desktop_qr_handoffs
               (id,scan_hash,poll_hash,device,expires,status,name,platform)
               VALUES(?,?,?,?,?,'pending',?,?)""",
            (ident, digest(scan), poll_hash, device, now + TTL, name, platform),
        )
        return {
            "handoffId": ident,
            "scanToken": scan,
            "expiresAt": expires({"expires": now + TTL}),
            "region": self.region,
        }

    def inspect(self, ident, body, now):
        row = self.row(ident)
        self._validate_scan(row, body.get("scanToken"))
        status = self._public_status(row, now)
        reply = {
            "status": status,
            "expiresAt": expires(row),
            "region": self.region,
        }
        if row["name"]:
            reply["deviceName"] = row["name"]
        if row["platform"]:
            reply["platform"] = row["platform"]
        return reply

    def claim(self, ident, token, body, now):
        row = self.row(ident)
        self._validate_scan(row, body.get("scanToken"))
        check(row["expires"] > now, "QR_LOGIN_EXPIRED", 410)
        session = self.auth.access(token)
        check(session, "INVALID_TOKEN", 401)
        method = self.db.execute(
            "SELECT client FROM login_session_methods WHERE session=?",
            (session["id"],),
        ).fetchone()
        # This direction exists for the mobile web page.  A desktop or native
        # app token must use the native flow instead of approving a second
        # desktop session as if it were a browser.
        check(method and method["client"] == "web", "QR_LOGIN_WEB_REQUIRED", 403)
        check(row["status"] == "pending", "QR_LOGIN_STATE_CONFLICT", 409)
        self.db.execute(
            """UPDATE desktop_qr_handoffs
               SET status='claimed', actor=?, approver_session=? WHERE id=?""",
            (session["actor"], session["id"], ident),
        )
        return {"status": "claimed", "expiresAt": expires(row)}

    def decide(self, ident, token, body, now):
        row = self.row(ident)
        self._validate_scan(row, body.get("scanToken"))
        check(row["expires"] > now, "QR_LOGIN_EXPIRED", 410)
        session = self.auth.access(token)
        check(session, "INVALID_TOKEN", 401)
        method = self.db.execute(
            "SELECT client FROM login_session_methods WHERE session=?",
            (session["id"],),
        ).fetchone()
        check(method and method["client"] == "web", "QR_LOGIN_WEB_REQUIRED", 403)
        check(row["status"] == "claimed", "QR_LOGIN_STATE_CONFLICT", 409)
        check(row["actor"] == session["actor"] and row["approver_session"] == session["id"],
              "QR_LOGIN_STATE_CONFLICT", 409)
        approve = body.get("approve")
        check(type(approve) is bool)
        status = "approved" if approve else "denied"
        self.db.execute("UPDATE desktop_qr_handoffs SET status=? WHERE id=?", (status, ident))
        return {"status": status}

    def poll(self, ident, body, now):
        row = self.row(ident)
        self._validate_poll(row, body.get("pollSecret"))
        if row["expires"] <= now:
            return {"status": "expired"}
        status = row["status"]
        if status in ("pending", "claimed"):
            return {"status": status, "expiresAt": expires(row)}
        if status in ("denied", "cancelled"):
            return {"status": status}
        if status == "collected":
            return {"status": "expired"}
        check(status == "approved", "QR_LOGIN_STATE_CONFLICT", 409)
        # The approving browser session may have been revoked after approval.
        # Do not issue a desktop token from a session that no longer exists.
        approver = self.db.execute(
            "SELECT id FROM login_sessions WHERE id=? AND refresh_until>?",
            (row["approver_session"], now),
        ).fetchone()
        if not approver:
            self.db.execute("UPDATE desktop_qr_handoffs SET status='cancelled' WHERE id=?", (ident,))
            return {"status": "expired"}
        outcome = self.auth.issue(
            secrets.token_urlsafe(24),
            row["actor"],
            row["device"],
            now,
            now + REFRESH_SECONDS,
            client="desktop",
            method="qr",
        )
        self.db.execute("UPDATE desktop_qr_handoffs SET status='collected' WHERE id=?", (ident,))
        return {"status": "approved", "outcome": {"status": "ok", **outcome}}

    def cancel(self, ident, body, now):
        row = self.row(ident)
        self._validate_poll(row, body.get("pollSecret"))
        if row["expires"] <= now:
            return {"status": "expired"}
        if row["status"] == "collected":
            return {"status": "expired"}
        if row["status"] in ("denied", "cancelled"):
            return {"status": row["status"]}
        self.db.execute("UPDATE desktop_qr_handoffs SET status='cancelled' WHERE id=?", (ident,))
        return {"status": "cancelled"}


PAGE_FILES = {
    "/device-sign-in/": ("device-sign-in.html", "text/html"),
    "/device-sign-in/app.mjs": ("device-sign-in-app.mjs", "text/javascript"),
    "/device-sign-in/core.mjs": ("device-sign-in-core.mjs", "text/javascript"),
    "/device-sign-in/app.css": ("device-sign-in-app.css", "text/css"),
}
PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
}


def install_device_sign_in_page(app):
    """Serve the official mobile page from the identity service as well as Caddy.

    Caddy normally serves the generated static copy for the HTTPS edge.  Serving
    the same files directly keeps a loopback deployment and the protocol tests
    from needing a second web server.
    """
    from aiohttp import web

    root = Path(__file__).resolve().parents[1] / "deploy"

    async def page(request):
        if request.path == "/device-sign-in":
            raise web.HTTPPermanentRedirect("/device-sign-in/")
        spec = PAGE_FILES.get(request.path)
        if spec is None:
            raise web.HTTPNotFound()
        filename, content_type = spec
        return web.Response(
            body=(root / filename).read_bytes(),
            content_type=content_type,
            charset="utf-8",
            headers=PAGE_HEADERS,
        )

    for path in PAGE_FILES:
        app.router.add_get(path, page)
    app.router.add_get("/device-sign-in", page)


def install_desktop_qr_login(app, auth, region, payload):
    from aiohttp import web

    flow = DesktopQrLogin(auth, region)
    prefix = "/api/auth/desktop-qr/handoffs"

    async def route(request):
        body = await payload(request)
        header = request.headers.get("Authorization", "")
        token = header[7:] if header[:7].lower() == "bearer " else ""
        now = int(auth.clock())
        ident = request.match_info.get("ident")
        action = request.match_info.get("action")
        # Count every attempt, including malformed proofs, and commit the rate
        # bucket before the proof checks below.
        with auth.store.transaction(True):
            if ident is None:
                auth.rate("desktop-qr-issue-ip", request.remote or "local", 30, 60, now)
                result = flow.create(body, now)
            elif action == "inspect":
                auth.rate("desktop-qr-inspect-ip", request.remote or "local", 240, 60, now)
                result = flow.inspect(ident, body, now)
            elif action == "claim":
                auth.rate("desktop-qr-claim-ip", request.remote or "local", 120, 60, now)
                result = flow.claim(ident, token, body, now)
            elif action == "decision":
                auth.rate("desktop-qr-decision-ip", request.remote or "local", 120, 60, now)
                result = flow.decide(ident, token, body, now)
            elif action == "poll":
                auth.rate("desktop-qr-poll-ip", request.remote or "local", 600, 60, now)
                result = flow.poll(ident, body, now)
            else:
                auth.rate("desktop-qr-cancel-ip", request.remote or "local", 120, 60, now)
                result = flow.cancel(ident, body, now)
        return web.json_response(
            result,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    app.router.add_post(prefix, route)
    app.router.add_post(
        prefix + "/{ident:[A-Za-z0-9_-]+}/{action:inspect|claim|decision|poll|cancel}",
        route,
    )
