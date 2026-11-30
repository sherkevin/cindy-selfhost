"""Single-use, desktop-approved QR sign-in for a second device in the same realm."""
import base64
from datetime import datetime, timezone
import hashlib
import hmac
import re
import secrets

from aiohttp import web
from auth import REFRESH_SECONDS
from store import check, digest, string, uid

TTL = 120
SCHEMA = """
CREATE TABLE IF NOT EXISTS qr_handoffs (
    id TEXT PRIMARY KEY, issuer TEXT NOT NULL REFERENCES login_sessions(id) ON DELETE CASCADE,
    scan_hash TEXT NOT NULL, expires INTEGER NOT NULL, status TEXT NOT NULL,
    device TEXT, proof TEXT, name TEXT, platform TEXT
);
CREATE INDEX IF NOT EXISTS qr_expiry ON qr_handoffs(expires);
"""


def verifier_hash(secret):
    raw = hashlib.sha256(secret.encode("ascii")).digest()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def expires(row):
    return datetime.fromtimestamp(row["expires"], timezone.utc).isoformat()


class QrLogin:
    def __init__(self, auth, region):
        self.auth, self.db, self.region = auth, auth.db, region
        self.db.executescript(SCHEMA)

    def create(self, token, now):
        session = self.auth.access(token)
        check(session, "INVALID_TOKEN", 401)
        method = self.db.execute("SELECT client,method FROM login_session_methods WHERE session=?",
                                 (session["id"],)).fetchone()
        check(method and method["client"] == "desktop" and method["method"] == "email",
              "QR_LOGIN_DESKTOP_REQUIRED", 403)
        self.auth.rate("qr-issue", session["id"], 12, TTL, now)
        self.db.execute("DELETE FROM qr_handoffs WHERE expires<=?", (now,))
        ident, scan = secrets.token_urlsafe(24), secrets.token_urlsafe(32)
        self.db.execute("INSERT INTO qr_handoffs(id,issuer,scan_hash,expires,status) VALUES(?,?,?,?, 'pending')",
                        (ident, session["id"], digest(scan), now + TTL))
        return {"handoffId": ident, "scanToken": scan, "expiresAt": expires({"expires":now+TTL}),
                "region": self.region}

    def row(self, ident):
        return self.db.execute("SELECT * FROM qr_handoffs WHERE id=?", (ident,)).fetchone()

    def owner(self, token, row):
        session = self.auth.access(token)
        check(session, "INVALID_TOKEN", 401)
        # Conceal other sessions' pending sign-ins, including another session of the same user.
        check(row and row["issuer"] == session["id"], "QR_LOGIN_EXPIRED", 404)

    def claim(self, row, body, now):
        check(row and row["expires"] > now, "QR_LOGIN_EXPIRED", 410)
        scan = string(body.get("scanToken"), 256)
        check(hmac.compare_digest(digest(scan), row["scan_hash"]), "QR_LOGIN_WRONG_CODE", 401)
        check(body.get("clientType") == "mobile", "QR_LOGIN_MOBILE_REQUIRED", 403)
        device = string(body.get("deviceId"), 256)
        proof = body.get("pollSecretHash")
        check(isinstance(proof,str) and re.fullmatch(r"[A-Za-z0-9_-]{43}", proof), "INVALID_QR_LOGIN")
        name = string(body["deviceName"],64) if "deviceName" in body else None
        platform = string(body["platform"],16) if "platform" in body else None
        check(row["status"] == "pending", "QR_LOGIN_STATE_CONFLICT", 409)
        self.db.execute("UPDATE qr_handoffs SET status='claimed',device=?,proof=?,name=?,platform=? WHERE id=?",
                        (device,proof,name,platform,row["id"]))
        return {"status":"claimed","expiresAt":expires(row)}

    def issuer_action(self, token, row, operation, body, now):
        self.owner(token, row)
        if row["expires"] <= now:
            if operation == "state":
                return {"status":"expired"}
            check(False,"QR_LOGIN_EXPIRED",410)
        status = row["status"]
        if operation == "state":
            reply = {"status":"approved" if status == "collected" else status,"expiresAt":expires(row)}
            if row["device"]:
                reply["requester"] = {"clientType":"mobile"}
                for column, key in [("name","deviceName"),("platform","platform")]:
                    if row[column]:
                        reply["requester"][key] = row[column]
            return reply
        approve = body.get("approve")
        check(type(approve) is bool)
        target = "approved" if approve else "denied"
        if status != target:
            check(status == "claimed" or (status == "pending" and not approve), "QR_LOGIN_STATE_CONFLICT",409)
            self.db.execute("UPDATE qr_handoffs SET status=? WHERE id=?", (target,row["id"]))
        return {"status":target}

    def poll(self, row, body, now):
        if not row or row["expires"] <= now:
            return {"status":"expired"}
        device = string(body.get("deviceId"),256)
        secret = body.get("pollSecret")
        check(isinstance(secret,str) and re.fullmatch(r"[A-Za-z0-9._~-]{43,128}",secret), "INVALID_QR_LOGIN",401)
        check(row["device"] == device and row["proof"] and hmac.compare_digest(row["proof"],verifier_hash(secret)),
              "INVALID_QR_LOGIN",401)
        if row["status"] == "collected":
            return {"status":"expired"}
        if row["status"] == "denied":
            return {"status":"denied"}
        if row["status"] != "approved":
            return {"status":"pending","expiresAt":expires(row)}
        session = self.db.execute("SELECT actor FROM login_sessions WHERE id=? AND refresh_until>?",
                                  (row["issuer"],now)).fetchone()
        if not session:
            return {"status":"expired"}
        issued = self.auth.issue(uid(),session["actor"],device,now,now+REFRESH_SECONDS,client="mobile",method="qr")
        self.db.execute("UPDATE qr_handoffs SET status='collected' WHERE id=?", (row["id"],))
        return {"status":"approved","outcome":{"status":"ok",**issued}}


def install_qr_login(app, auth, region, payload):
    flow = QrLogin(auth, region)
    prefix = "/api/auth/qr-login/handoffs"

    async def route(request):
        body = await payload(request)
        header = request.headers.get("Authorization","")
        token = header[7:] if header[:7].lower() == "bearer " else ""
        now = int(auth.clock())
        ident = request.match_info.get("ident")
        action = request.match_info.get("action")
        if action in ("claim","poll"):
            # Count failed attempts too. This transaction must finish before proof validation.
            with auth.store.transaction(True):
                auth.rate("qr-redeem-ip", request.remote or "local", 240, 60, now)
        with auth.store.transaction(True):
            if ident is None:
                result = flow.create(token,now)
            else:
                row = flow.row(ident)
                if action == "claim":
                    result = flow.claim(row,body,now)
                elif action == "poll":
                    result = flow.poll(row,body,now)
                else:
                    result = flow.issuer_action(token,row,action,body,now)
        return web.json_response(result,headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer"})

    app.router.add_post(prefix,route)
    app.router.add_post(prefix + "/{ident:[A-Za-z0-9_-]+}/{action:claim|state|decision|poll}",route)
