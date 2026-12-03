#!/usr/bin/env python3
"""Chat-authenticated member bridge tests for provider sharing (offline)."""
from __future__ import annotations
import json, os, pathlib, sys, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT=pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from selfhost.models import provider_sharing as ps
from selfhost.models import provider_sharing_chat as psc

ACTOR="actor-019056"
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*a): return
    def do_GET(self):
        if self.path!='/api/me': self.send_error(404); return
        if self.headers.get('Authorization')!='Bearer valid-chat-token':
            self.send_error(401); return
        body=json.dumps({"membership":{"id":ACTOR,"name":"Synthetic Member"},"passportId":ACTOR}).encode()
        self.send_response(200); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body)
class Chat:
    def __init__(self):
        self.http=ThreadingHTTPServer(('127.0.0.1',0),Handler); self.http.daemon_threads=True
        self.t=threading.Thread(target=self.http.serve_forever,daemon=True)
    def __enter__(self): self.t.start(); return self
    def __exit__(self,*a): self.http.shutdown(); self.http.server_close()
    @property
    def url(self): return f'http://127.0.0.1:{self.http.server_port}'

class ChatBridgeTests(unittest.TestCase):
    def setUp(self):
        self._dir=tempfile.TemporaryDirectory(prefix='chat-bridge-',dir=os.environ.get('CINDY_MODEL_PREVIEW_TMP') or None)
        self.root=pathlib.Path(self._dir.name); self.key=self.root/'auth.key'; self.key.write_bytes(os.urandom(32)); os.chmod(self.key,0o600)
        self.config=self.root/'shares.json'; self.config.write_text(json.dumps({'schemaVersion':1,'providers':{'prov-a':{'label':'Synthetic','engine':'claude-code','credentialEnv':'SYNTHETIC_PROVIDER_KEY','ownerProfileId':'shared-owner','ownerProviderId':'provider-a'}},'shares':[{'shareId':'share-a','ownerAccountId':'owner-a','providerId':'prov-a','models':['model-a'],'status':'active','expiresAt':None,'members':[{'memberId':ACTOR,'status':'active','budget':{'unit':'tokens','limit':100,'windowDays':7}}]}]}))
    def tearDown(self): self._dir.cleanup()
    def test_chat_me_derives_membership_and_rejects_invalid_token(self):
        with Chat() as chat:
            self.assertEqual(psc.chat_me(chat.url,'valid-chat-token')['accountId'],ACTOR)
            with self.assertRaises(ps.ShareError) as caught: psc.chat_me(chat.url,'bad-token')
            self.assertEqual(caught.exception.code,'CHAT_AUTH_REJECTED')
    def test_principal_from_chat_uses_authenticated_actor(self):
        with Chat() as chat:
            issued=psc.principal_from_chat(chat.url,'valid-chat-token',self.config,self.key,share_id='share-a',model='model-a')
            self.assertEqual(issued['accountId'],ACTOR)
            selected=ps.select(self.config,self.root/'state.sqlite',share_id='share-a',model='model-a',principal_token=issued['principal'],auth_key_path=self.key)
            self.assertEqual(selected['authorization']['memberId'],ACTOR)
            self.assertEqual(selected['authorization']['role'],'member')
    def test_redirect_is_rejected_without_contacting_target(self):
        visited = []
        class Target(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                visited.append(True)
                self.send_response(200); self.end_headers()
        target = ThreadingHTTPServer(('127.0.0.1', 0), Target)
        class Redirect(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                self.send_response(302)
                self.send_header('Location', 'http://127.0.0.1:%d/api/me' % target.server_port)
                self.end_headers()
        redirect = ThreadingHTTPServer(('127.0.0.1', 0), Redirect)
        servers = (target, redirect)
        threads = [threading.Thread(target=v.serve_forever, daemon=True) for v in servers]
        for t in threads: t.start()
        try:
            with self.assertRaises(ps.ShareError) as caught:
                psc.chat_me('http://127.0.0.1:%d' % redirect.server_port, 'synthetic-test-only')
            self.assertEqual(caught.exception.code, 'CHAT_AUTH_REJECTED')
            self.assertEqual(visited, [])
        finally:
            for v in servers: v.shutdown(); v.server_close()
            for t in threads: t.join(timeout=2)
    def test_non_loopback_chat_url_is_rejected(self):
        with Chat() as chat:
            with self.assertRaises(ps.ShareError) as caught: psc.chat_me('http://example.com','valid-chat-token')
            self.assertEqual(caught.exception.code,'CHAT_URL_INVALID')
    def test_token_file_requires_private_mode(self):
        token=self.root/'chat.token'; token.write_text('valid-chat-token\n'); os.chmod(token,0o644)
        with self.assertRaises(ps.ShareError) as caught: psc.read_chat_token(token)
        self.assertEqual(caught.exception.code,'CHAT_TOKEN_PERMISSIONS')
        os.chmod(token,0o600); self.assertEqual(psc.read_chat_token(token),'valid-chat-token')
    def test_login_requires_member_or_owner_share_binding(self):
        other=self.root/'other.json'; d=json.loads(self.config.read_text()); d['shares'][0]['members'][0]['memberId']='someone-else'; other.write_text(json.dumps(d))
        with Chat() as chat:
            with self.assertRaises(ps.ShareError) as caught: psc.principal_from_chat(chat.url,'valid-chat-token',other,self.key,share_id='share-a',model='model-a')
            self.assertEqual(caught.exception.code,'MEMBER_NOT_FOUND')
if __name__=='__main__': unittest.main(verbosity=2)
