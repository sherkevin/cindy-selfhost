"""Public invitation landing page. Only the opaque share reference appears in its URL."""
from html import escape
import json

from aiohttp import web

from invitations import NO_STORE
from store import check

STYLE = """
:root{font-family:Inter,'Microsoft YaHei',system-ui,sans-serif;color:#1e352e;background:#f5f7f3}
body{margin:0;min-height:100svh;display:grid;place-items:center}
main{width:min(30rem,calc(100vw - 4rem));padding:2rem 0}h1{font-size:2.2rem;overflow-wrap:anywhere;line-height:1.2}
p{line-height:1.65;overflow-wrap:anywhere}button{font:inherit;padding:.75rem 1.4rem;background:#215c47;border:0;
color:white;border-radius:.45rem;cursor:pointer}button:disabled{opacity:.45;cursor:default}
.members span{display:inline-grid;place-items:center;margin-right:.25rem;width:2rem;height:2rem;border-radius:50%;background:#dfebe2}
"""
SCRIPT = """
(async () => {
  const page = document.querySelector('main'), button = page.querySelector('button'), status = page.querySelector('[role=status]');
  try {
    const response = await fetch('/api/chat-invites/' + page.dataset.id + '/token', {
      method:'POST', cache:'no-store', redirect:'error', credentials:'omit', signal:AbortSignal.timeout(15000)
    });
    if (!response.ok) throw Error();
    const {token} = await response.json();
    if (!/^[a-zA-Z0-9_-]{43}$/.test(token)) throw Error();
    const mobile = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent);
    const scheme = mobile && page.dataset.region === 'cn' ? 'cindycn' : 'cindy';
    const openApp = () => { location.href = scheme + '://chat-invite/' + token; };
    button.onclick = openApp; button.disabled = false;
    try { openApp(); } catch { /* The browser can require a user gesture. */ }
  } catch { status.textContent = page.dataset.failure; }
})();
"""


def install_page(app,service,share_origin):
    async def page(request):
        _,region = share_origin(request)
        row = service.by_share(request.match_info["share"])
        check(not row["revoked"] and not service.store.is_archived(row["room"]),"INVITATION_NOT_FOUND",404)
        summary = json.loads(row["summary"])
        cn = region == "cn"
        lang = "zh-CN" if cn else "en"
        button = "打开 Cindy" if cn else "Open Cindy"
        failure = "邀请已失效或暂时无法连接。" if cn else "This invitation is unavailable."
        detail = (f'{summary["creatorName"]} 邀请你加入群聊，共 {summary["memberCount"]} 位成员。' if cn else
                  f'{summary["creatorName"]} invited you to this group of {summary["memberCount"]} members.')
        hint = "也可以在 Cindy 中粘贴本页链接。" if cn else "You can also paste this page link in Cindy."
        members = "".join("<span>"+escape(m["initial"])+"</span>" for m in summary["memberAvatars"])
        body = f"""<!doctype html><html lang="{lang}"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(summary["name"])}</title>
<link rel="stylesheet" href="/invite-assets/invite.css"><main data-id="{escape(request.match_info["share"])}"
 data-region="{region}" data-failure="{failure}"><h1>{escape(summary["name"])}</h1>
<div class="members" aria-hidden="true">{members}</div><p>{escape(detail)}</p>
<button type="button" disabled>{button}</button><p role="status">{hint}</p></main>
<script src="/invite-assets/invite.js"></script></html>"""
        headers = {**NO_STORE,"X-Robots-Tag":"noindex, nofollow","Content-Security-Policy":
                   "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                   "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"}
        return web.Response(text=body,content_type="text/html",headers=headers)

    async def assets(request):
        share_origin(request)
        css = request.path.endswith(".css")
        return web.Response(text=STYLE if css else SCRIPT,content_type="text/css" if css else "text/javascript",headers=NO_STORE)

    app.router.add_get("/chat-invite/{share}",page)
    app.router.add_get("/invite-assets/invite.css",assets)
    app.router.add_get("/invite-assets/invite.js",assets)
