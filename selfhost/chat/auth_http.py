"""HTTP adapter for the public personal-email CindyAuthClient contract."""
import asyncio
import ipaddress
import logging
import os
import smtplib
import ssl
from email.message import EmailMessage

from aiohttp import web

from auth import address
from store import ApiError, check


class SmtpDelivery:
    def __init__(self, env):
        self.host = env["OPEN_CINDY_SMTP_HOST"]
        self.mode = env.get("OPEN_CINDY_SMTP_MODE","starttls")
        self.port = int(env.get("OPEN_CINDY_SMTP_PORT","465" if self.mode == "tls" else "587"))
        self.sender = address(env["OPEN_CINDY_SMTP_FROM"])
        self.username = env.get("OPEN_CINDY_SMTP_USER")
        self.password = env.get("OPEN_CINDY_SMTP_PASSWORD")
        if self.mode not in ("starttls","tls","loopback") or bool(self.username) != bool(self.password):
            raise ValueError("Invalid SMTP mode or credential configuration")
        if self.mode == "loopback" and (self.username or not ipaddress.ip_address(self.host).is_loopback):
            raise ValueError("Plaintext test SMTP requires a literal loopback IP and no credentials")

    def __call__(self, email, code):
        message = EmailMessage()
        message["From"], message["To"] = self.sender, email
        message["Subject"] = "Your sign-in code"
        message.set_content(f"Your one-time sign-in code is {code}. It expires in 10 minutes.")
        context = ssl.create_default_context()
        if self.mode == "tls":
            client = smtplib.SMTP_SSL(self.host,self.port,timeout=8,context=context)
        else:
            client = smtplib.SMTP(self.host,self.port,timeout=8)
        with client:
            if self.mode == "starttls":
                client.starttls(context=context)
            if self.username:
                client.login(self.username,self.password)
            client.send_message(message)


def install_auth(app, store, delivery=None, region=None):
    if delivery is None and "OPEN_CINDY_SMTP_HOST" in os.environ:
        delivery = SmtpDelivery(os.environ)
    region = region or os.environ.get("OPEN_CINDY_AUTH_REGION","global")
    if region not in ("cn","global"):
        raise ValueError("OPEN_CINDY_AUTH_REGION must be cn or global")
    auth = store.auth
    signup_mode = os.environ.get("OPEN_CINDY_EMAIL_SIGNUP","0")
    if signup_mode not in ("0","1"):
        raise ValueError("OPEN_CINDY_EMAIL_SIGNUP must be 0 or 1")
    auth.public_signup = signup_mode == "1"
    # The SMTP worker may contain unexpired codes in memory. No delivery job is serialized.
    jobs = asyncio.Queue(maxsize=64)

    async def deliver():
        while True:
            email, nonce, code = await jobs.get()
            try:
                await asyncio.to_thread(delivery,email,code)
            except Exception as exc:
                auth.forget_code(email,nonce)
                logging.warning("Sign-in email delivery failed (%s)",type(exc).__name__)
            finally:
                jobs.task_done()

    async def worker(_app):
        task = asyncio.create_task(deliver()) if delivery else None
        yield
        if task:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
    app.cleanup_ctx.append(worker)

    async def payload(request):
        check(request.content_type == "application/json","INVALID_CONTENT_TYPE",415)
        try:
            data = await request.json()
        except (ValueError,UnicodeError,RecursionError):
            raise ApiError(400,"INVALID_JSON") from None
        check(isinstance(data,dict))
        return data

    from qr_login import install_qr_login
    install_qr_login(app, auth, region, payload)
    from desktop_qr_login import install_desktop_qr_login, install_device_sign_in_page
    install_desktop_qr_login(app, auth, region, payload)
    install_device_sign_in_page(app)

    async def handle(request):
        path = request.path
        token = request.headers.get("Authorization","")
        token = token[7:] if token[:7].lower() == "bearer " else ""
        if path == "/api/auth/providers":
            result = {"region":region,"attribution":"email","email":bool(delivery),"phone":False,"social":[]}
        elif path == "/api/auth/sso/discovery":
            await payload(request)
            raise ApiError(404,"ORG_SSO_NOT_FOUND")
        elif path == "/api/me":
            session = auth.access(token)
            check(session,"INVALID_TOKEN",401)
            member = auth.membership(session["actor"])
            result = {"membership":member,"passportId":member["passportId"],"identities":[member]}
        elif path == "/api/auth/logout":
            result = auth.logout(token)
        else:
            body = await payload(request)
            peer = request.remote or "local"
            if path == "/api/auth/discovery":
                address(body.get("email"))
                result = {"methods":[{"type":"email_code"}] if delivery else []}
            elif path == "/api/auth/email/request-code":
                check(delivery and not jobs.full(),"EMAIL_DELIVERY_UNAVAILABLE",503)
                job = auth.request_code(body.get("email"),peer)
                if job is not None:
                    jobs.put_nowait(job)
                result = {"status":"sent"}
            elif path == "/api/auth/signup":
                result = auth.signup(body)
            elif path == "/api/auth/email/verify-code":
                result = auth.verify(body,peer)
            else:
                result = auth.refresh(body)
        return web.json_response(result,headers={"Cache-Control":"no-store"})

    app.router.add_get("/api/auth/providers",handle)
    app.router.add_get("/api/me",handle)
    for op in ("discovery","sso/discovery","email/request-code","email/verify-code","signup","refresh","logout"):
        app.router.add_post("/api/auth/"+op,handle)
