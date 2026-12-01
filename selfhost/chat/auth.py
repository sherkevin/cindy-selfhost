"""Personal email login, local membership records, and device-bound refresh sessions."""
import hashlib
import hmac
import re
import secrets
import time

import jwt

from store import ApiError, check, digest, string, uid


ACCESS_SECONDS = 3600
REFRESH_SECONDS = 30 * 86400
CODE_SECONDS = 600
CODE_ATTEMPTS = 5

CODE_TABLE = """CREATE TABLE IF NOT EXISTS login_codes (
    email TEXT PRIMARY KEY, nonce TEXT NOT NULL, proof BLOB NOT NULL,
    expires INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0
)"""
SCHEMA = CODE_TABLE + ";\n" + """
CREATE TABLE IF NOT EXISTS login_emails (
    email TEXT PRIMARY KEY, actor TEXT NOT NULL UNIQUE REFERENCES actors(id)
);
CREATE TABLE IF NOT EXISTS login_sessions (
    id TEXT PRIMARY KEY, actor TEXT NOT NULL REFERENCES actors(id), device TEXT NOT NULL,
    access_hash TEXT NOT NULL UNIQUE, refresh_hash TEXT NOT NULL UNIQUE,
    access_until INTEGER NOT NULL, refresh_until INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS login_session_methods (
    session TEXT PRIMARY KEY REFERENCES login_sessions(id) ON DELETE CASCADE, client TEXT NOT NULL, method TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS login_session_expiry ON login_sessions(refresh_until);
CREATE TABLE IF NOT EXISTS signup_tickets (
    proof TEXT PRIMARY KEY, email TEXT NOT NULL, device TEXT NOT NULL, client TEXT NOT NULL, expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS signup_expiry ON signup_tickets(expires);
CREATE TABLE IF NOT EXISTS login_limits (
    bucket TEXT PRIMARY KEY, start INTEGER NOT NULL, count INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS login_limit_expiry ON login_limits(start);
CREATE TABLE IF NOT EXISTS login_signing_key (id INTEGER PRIMARY KEY CHECK (id=1), secret BLOB NOT NULL);
"""


def address(value):
    email = string(value, 254, strip=True).lower()
    check(re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_{}\x60|~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+",email),
          "INVALID_EMAIL")
    return email


class RateLimited(ApiError):
    def __init__(self, seconds):
        super().__init__(429, "RATE_LIMITED")
        self.seconds = max(1,int(seconds))


class EmailAuth:
    def __init__(self, store, clock=time.time):
        self.store, self.db, self.clock = store, store.db, clock
        self.public_signup = False
        self.db.executescript(SCHEMA)
        # Earlier versions required every challenge address to already have an actor.
        if self.db.execute("PRAGMA foreign_key_list(login_codes)").fetchone():
            with store.transaction(True):
                if self.db.execute("PRAGMA foreign_key_list(login_codes)").fetchone():
                    self.db.execute("ALTER TABLE login_codes RENAME TO preenrolled_login_codes")
                    self.db.execute(CODE_TABLE)
                    self.db.execute("INSERT INTO login_codes SELECT * FROM preenrolled_login_codes")
                    self.db.execute("DROP TABLE preenrolled_login_codes")
        self.db.execute("INSERT OR IGNORE INTO login_signing_key VALUES(1,?)", (secrets.token_bytes(32),))
        self.key = self.db.execute("SELECT secret FROM login_signing_key WHERE id=1").fetchone()[0]
        # Losing this process invalidates pending email codes; existing sessions survive restart.
        self.code_key = secrets.token_bytes(32)

    def add_personal_identity(self, email, name):
        actor = uid()
        self.db.execute("INSERT INTO actors(id,owner,kind,name,external) VALUES(?,?,'human',?,NULL)",
                        (actor,actor,string(name,100,strip=True)))
        self.db.execute("INSERT INTO login_emails VALUES(?,?)",(email,actor))
        return actor

    def enroll(self, email, name=None, actor=None):
        email = address(email)
        with self.store.transaction(True):
            check(not self.db.execute("SELECT 1 FROM login_emails WHERE email=?", (email,)).fetchone(),
                  "EMAIL_ALREADY_REGISTERED",409)
            if actor is None:
                actor = self.add_personal_identity(email,name)
            else:
                check(self.store.actor(actor)["kind"] == "human", "HUMAN_REQUIRED")
                check(not self.db.execute("SELECT 1 FROM login_emails WHERE actor=?", (actor,)).fetchone(),
                      "ACTOR_ALREADY_REGISTERED",409)
                self.db.execute("INSERT INTO login_emails VALUES(?,?)", (email,actor))
        return {"actorId":actor}

    def membership(self, actor):
        row = self.db.execute("""SELECT a.id,a.name,e.email FROM login_emails e
            JOIN actors a ON a.id=e.actor WHERE a.id=?""",(actor,)).fetchone()
        check(row, "ACCOUNT_UNAVAILABLE", 401)
        return {"id":actor,"passportId":actor,"displayName":row["name"],"email":row["email"],
                "kind":"personal","role":"owner","orgId":None,"orgName":None,"avatarUrl":None}

    def rate(self, category, identity, limit, window, now):
        bucket = category+":"+digest(identity)
        row = self.db.execute("SELECT start,count FROM login_limits WHERE bucket=?", (bucket,)).fetchone()
        if row and row["start"]+window > now:
            if row["count"] >= limit:
                raise RateLimited(row["start"]+window-now)
            self.db.execute("UPDATE login_limits SET count=count+1 WHERE bucket=?", (bucket,))
        else:
            self.db.execute("INSERT OR REPLACE INTO login_limits VALUES(?,?,1)", (bucket,now))

    def proof(self, email, nonce, code):
        return hmac.digest(self.code_key, (email+"\0"+nonce+"\0"+code).encode(), hashlib.sha256)

    def request_code(self, email, peer):
        email, now = address(email), int(self.clock())
        with self.store.transaction(True):
            self.db.execute("DELETE FROM login_limits WHERE start<=?", (now-86400,))
            self.db.execute("DELETE FROM login_codes WHERE expires<=?", (now,))
            self.rate("send-ip",peer,40,3600,now)
            self.rate("send-email",email,1,60,now)
            self.rate("send-day",email,10,86400,now)
            enrolled = self.db.execute("SELECT 1 FROM login_emails WHERE email=?", (email,)).fetchone()
            if not enrolled and not self.public_signup:
                return None
            code, nonce = f"{secrets.randbelow(1_000_000):06d}", secrets.token_hex(16)
            self.db.execute("INSERT OR REPLACE INTO login_codes VALUES(?,?,?,?,0)",
                            (email,nonce,self.proof(email,nonce,code),now+CODE_SECONDS))
        return email, nonce, code

    def forget_code(self, email, nonce):
        self.db.execute("DELETE FROM login_codes WHERE email=? AND nonce=?", (email,nonce))

    def issue(self, sid, actor, device, now, deadline, *, client=None, method=None):
        access_until = min(now+ACCESS_SECONDS, deadline)
        if client is None:
            prior = self.db.execute("SELECT client,method FROM login_session_methods WHERE session=?", (sid,)).fetchone()
            if prior:
                client, method = prior
        claims = {"iss":"selfhost-chat","sub":actor,"sid":sid,"jti":uid(),"iat":now,"exp":access_until}
        if method:
            claims["amr"] = [method]
        access = jwt.encode(claims, self.key, algorithm="HS256")
        refresh = secrets.token_urlsafe(48)
        self.db.execute("""INSERT INTO login_sessions VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET access_hash=excluded.access_hash,refresh_hash=excluded.refresh_hash,
                access_until=excluded.access_until""",
                        (sid,actor,device,digest(access),digest(refresh),access_until,deadline))
        if client and method:
            self.db.execute("INSERT OR IGNORE INTO login_session_methods VALUES(?,?,?)",(sid,client,method))
        return {"accessToken":access,"refreshToken":refresh,"membership":self.membership(actor)}

    def verify(self, body, peer):
        email, code = address(body.get("email")), body.get("code")
        device = string(body.get("deviceId"),256)
        check(body.get("clientType") in ("desktop","mobile","web"))
        check(isinstance(code,str) and re.fullmatch("[0-9]{6}",code), "INVALID_CODE",401)
        now = int(self.clock())
        with self.store.transaction(True):
            self.rate("verify-ip",peer,60,300,now)
            self.rate("verify-email",email,10,300,now)
            row = self.db.execute("SELECT * FROM login_codes WHERE email=?", (email,)).fetchone()
            if row and row["expires"] > now and row["attempts"] < CODE_ATTEMPTS:
                if hmac.compare_digest(row["proof"], self.proof(email,row["nonce"],code)):
                    self.forget_code(email,row["nonce"])
                    self.db.execute("DELETE FROM login_sessions WHERE refresh_until<=?", (now,))
                    member = self.db.execute("SELECT actor FROM login_emails WHERE email=?", (email,)).fetchone()
                    if member:
                        return self.personal_login(member["actor"],device,body["clientType"],now)
                    check(self.public_signup,"SIGNUP_DISABLED",403)
                    capabilities = body.get("capabilities",[])
                    check(isinstance(capabilities,list),"INVALID_CAPABILITIES")
                    if "signup_confirmation_v1" in capabilities:
                        ticket = secrets.token_urlsafe(48)
                        self.db.execute("DELETE FROM signup_tickets WHERE expires<=?", (now,))
                        self.db.execute("INSERT INTO signup_tickets VALUES(?,?,?,?,?)",
                                        (digest(ticket),email,device,body["clientType"],now+CODE_SECONDS))
                        return {"status":"signup_required","signupTicket":ticket,"channel":"email"}
                    return self.personal_login(self.add_personal_identity(email,email.split("@")[0][:100]),
                                               device,body["clientType"],now)
                self.db.execute("UPDATE login_codes SET attempts=attempts+1 WHERE email=?", (email,))
        # Failed guesses and their rate limits must commit before reporting the error.
        raise ApiError(401, "INVALID_CODE")

    def personal_login(self, actor, device, client, now):
        return {"status":"ok", **self.issue(uid(),actor,device,now,now+REFRESH_SECONDS,client=client,method="email")}

    def signup(self, body):
        check(self.public_signup,"SIGNUP_DISABLED",403)
        ticket = string(body.get("signupTicket"),256)
        device = string(body.get("deviceId"),256)
        now = int(self.clock())
        with self.store.transaction(True):
            row = self.db.execute("SELECT * FROM signup_tickets WHERE proof=?", (digest(ticket),)).fetchone()
            check(row and row["device"] == device and row["expires"] > now,"INVALID_SIGNUP_TICKET",401)
            self.db.execute("DELETE FROM signup_tickets WHERE proof=?", (row["proof"],))
            member = self.db.execute("SELECT actor FROM login_emails WHERE email=?", (row["email"],)).fetchone()
            actor = member["actor"] if member else self.add_personal_identity(row["email"],row["email"].split("@")[0][:100])
            return self.personal_login(actor,device,row["client"],now)

    def access(self, token):
        # Only the exact issued token digest is usable. Forged or stale JWT claims grant nothing.
        check(isinstance(token,str) and 0 < len(token) <= 4096, "INVALID_TOKEN", 401)
        return self.db.execute("""SELECT actor,id FROM login_sessions WHERE access_hash=?
            AND access_until>?""",(digest(token),int(self.clock()))).fetchone()

    def device(self, token):
        """The device this access token was issued to.

        A session records the device the person signed in with. A bootstrap key created by
        `init-user` belongs to no device, and answers None, so callers can tell the two apart.
        """
        check(isinstance(token,str) and 0 < len(token) <= 4096, "INVALID_TOKEN", 401)
        row = self.db.execute("""SELECT device FROM login_sessions WHERE access_hash=?
            AND access_until>?""",(digest(token),int(self.clock()))).fetchone()
        return row[0] if row else None

    def refresh(self, body):
        token = string(body.get("refreshToken"),4096)
        device = string(body.get("deviceId"),256)
        now = int(self.clock())
        with self.store.transaction(True):
            row = self.db.execute("SELECT * FROM login_sessions WHERE refresh_hash=?", (digest(token),)).fetchone()
            check(row and row["refresh_until"] > now, "INVALID_REFRESH_TOKEN", 401)
            check(row["device"] == device, "DEVICE_MISMATCH", 401)
            return self.issue(row["id"],row["actor"],device,now,row["refresh_until"])

    def logout(self, token):
        with self.store.transaction(True):
            row = self.access(token)
            check(row, "INVALID_TOKEN", 401)
            self.db.execute("DELETE FROM login_sessions WHERE id=?", (row["id"],))
        return {"status":"ok"}

    def revoke_all(self, actor):
        with self.store.transaction(True):
            self.store.actor(actor)
            sessions = self.db.execute("DELETE FROM login_sessions WHERE actor=?", (actor,)).rowcount
            self.db.execute("DELETE FROM signup_tickets WHERE email IN (SELECT email FROM login_emails WHERE actor=?)",(actor,))
            keys = self.db.execute("DELETE FROM credentials WHERE actor=?", (actor,)).rowcount
            self.db.execute("""DELETE FROM login_codes WHERE email IN
                (SELECT email FROM login_emails WHERE actor=?)""", (actor,))
        return {"actorId":actor,"sessionsRevoked":sessions,"bootstrapKeysRevoked":keys}
