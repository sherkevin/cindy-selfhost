import json, pathlib, sys, tempfile
ROOT = pathlib.Path('/media/data3/dengkw/projects/cindy-selfhost-work/pi-v28/D02/qa')
STUB = pathlib.Path(tempfile.mkdtemp(prefix='d02-qa-aiohttp-stub-'))
(STUB/'aiohttp').mkdir()
(STUB/'aiohttp/__init__.py').write_text('from . import web  # noqa: F401\n')
(STUB/'aiohttp/web.py').write_text('''\
class _Any:
    def __getattr__(self, name): return _Any()
    def __call__(self, *a, **k): return _Any()
def json_response(*a, **k): raise RuntimeError('stub: no HTTP response')
class RouteTableDef:
    def get(self,*a,**k): return lambda fn: fn
    def post(self,*a,**k): return lambda fn: fn
    def patch(self,*a,**k): return lambda fn: fn
    def delete(self,*a,**k): return lambda fn: fn
class StreamResponse: pass
class Response: pass
class Application:
    def __init__(self,*a,**k): pass
def middleware(fn): return fn
''')
sys.path.insert(0, str(STUB)); sys.path.insert(0, str(ROOT/'selfhost/chat'))
from store import ApiError, Store, now, uid
import delivery as delivery_module

def expect(code, fn):
    try: fn()
    except ApiError as e:
        assert e.code == code, (e.code, code)
        return e
    raise AssertionError('expected '+code)

class FakeRunner:
    def __init__(self, store): self.store = store
    def lease(self, grant, work, executor, epoch):
        row = self.store.db.execute('SELECT * FROM group_work WHERE id=?', (work,)).fetchone()
        if row is None or row['status'] != 'running':
            raise ApiError(409, 'WORK_NOT_RUNNING')
        if executor != 'runner-1' or row['epoch'] != epoch:
            raise ApiError(401, 'GRANT_EXPIRED')
        return {'room': row['room'], 'bot': row['bot'], 'epoch': row['epoch']}

def main():
    root = pathlib.Path(tempfile.mkdtemp(prefix='d02-qa-auth-'))
    store = Store(str(root/'chat.sqlite'))
    owner = store.create_user('QA Owner')['actorId']
    member = store.create_user('Synthetic member')['actorId']
    bot = store.register_bot(owner, {'kind':'bot','externalId':'b03-partner','name':'B03 Partner'})['id']
    room = store.create_room(owner, {'kind':'group','operationId':'room-1','name':'D02 Project Room','participants':[bot]})['id']
    with store.transaction(True):
        store.db.execute("INSERT INTO members VALUES(?,?,'member')", (room, member))
    source1 = store.post(room, owner, {'operationId':'src-1','content':[{'type':'text','text':'run'}],'mentions':[],'deferExecution':True})
    source2 = store.post(room, owner, {'operationId':'src-2','content':[{'type':'text','text':'retry'}],'mentions':[],'deferExecution':True})
    source3 = store.post(room, owner, {'operationId':'src-3','content':[{'type':'text','text':'expire'}],'mentions':[],'deferExecution':True})
    grant = {'project':'demo','room':room,'bot':bot}
    with store.transaction(True):
        store.db.execute('CREATE TABLE IF NOT EXISTS recruit_templates(project TEXT,key TEXT,bot TEXT,enabled INTEGER)')
        store.db.execute("INSERT INTO recruit_templates VALUES('demo','engineer',?,1)", (bot,))
    runner = FakeRunner(store)
    delivery = delivery_module.Delivery(store, runner)

    def access(value):
        current, revision = store.access(room, bot)
        if current != value:
            store.set_bot_access(room, owner, owner, {'operationId':uid(),'actorId':bot,'access':value,'expectedRevision':revision})
        return store.access(room, bot)

    def add_work(work_id, epoch, source_id, status='running'):
        with store.transaction(True):
            seq = store.db.execute('SELECT seq FROM rooms WHERE id=?',(room,)).fetchone()[0]
            stamp = now()
            store.db.execute('''INSERT INTO group_work(id,room,bot,source,requested_by,lane,seq,depth,status,epoch,created,updated)
                VALUES(?,?,?,?,?,'main',?,0,?,?,?,?)''', (work_id,room,bot,source_id,owner,seq,status,epoch,stamp,stamp))

    def notices(viewer):
        suffix = 'could not run this tool: group authorization has expired or does not allow this action.'
        page = store.page(room, {'all':'true'}, viewer)
        return [m for m in page if m.get('authorId')==bot and len(m.get('content',[]))==1
                and m['content'][0].get('text','').endswith(suffix)]

    access('chat')
    add_work('work-1', 1, source1['id'])
    body = {'executorId':'runner-1','epoch':1}
    expect('GROUP_AUTHORIZATION_REQUIRED', lambda: delivery.gate(grant, 'work-1', body))
    assert len(notices(owner)) == 1 and len(notices(member)) == 1
    text = notices(owner)[0]['content'][0]['text']
    assert store.actor(bot)['name'] in text
    expect('GROUP_AUTHORIZATION_REQUIRED', lambda: delivery.gate(grant, 'work-1', body))
    assert len(notices(owner)) == 1
    assert access('tools')[0] == 'tools'
    delivery.gate(grant, 'work-1', body)
    assert access('none')[0] == 'none'
    row = store.db.execute('SELECT status FROM group_work WHERE id=?', ('work-1',)).fetchone()
    assert row['status'] == 'cancelled', row['status']
    assert store.work.next_job(bot, room=room) is None
    assert len(notices(owner)) == 1, 'revoking must not invent a notice'
    assert access('chat')[0] == 'chat'
    add_work('work-2', 2, source2['id'])
    expect('GROUP_AUTHORIZATION_REQUIRED', lambda: delivery.gate(grant, 'work-2', {'executorId':'runner-1','epoch':2}))
    assert len(notices(owner)) == 2 and len(notices(member)) == 2
    assert access('tools')[0] == 'tools'
    delivery.gate(grant, 'work-2', {'executorId':'runner-1','epoch':2})
    add_work('work-3', 1, source3['id'])
    expect('GRANT_EXPIRED', lambda: delivery.gate(grant, 'work-3', {'executorId':'runner-1','epoch':0}))
    assert len(notices(owner)) == 2, 'expiry is not a group authorization decision'
    expect('ACTOR_NOT_OWNED', lambda: store.set_bot_access(room, member, member, {
        'operationId':uid(),'actorId':bot,'access':'tools','expectedRevision':store.access(room,bot)[1]}))
    assert access('chat')[0] == 'chat'
    expect('GROUP_AUTHORIZATION_REQUIRED', lambda: delivery.actions(grant, 'work-2', {
        'executorId':'runner-1','epoch':2,'operationId':'op-1','tool':'list_files','arguments':{}}))
    assert access('tools')[0] == 'tools'
    expect('DELIVERY_NOT_CONFIGURED', lambda: delivery.actions(grant, 'work-2', {
        'executorId':'runner-1','epoch':2,'operationId':'op-2','tool':'list_files','arguments':{}}))
    out = {
        'candidate':'9dd55712471ceb7e8a9986215ae1999388acc8e5',
        'deny': {'code':'GROUP_AUTHORIZATION_REQUIRED','noticeCountPerAttempt':1,
                 'visibleToBothHumans':True,'author':'bot','textIncludesPartnerName':True},
        'allow': {'sameAttemptPassedAfterTools':True},
        'revokeRetry': {'runningWorkStatus':'cancelled','nextJob':None,
                        'noticeCreatedByRevoke':False,'freshAttemptRefused':True,
                        'secondNoticeCount':2},
        'expiry': {'code':'GRANT_EXPIRED','noticeCountUnchanged':2},
        'nonOwnerWrite': 'ACTOR_NOT_OWNED',
        'actionsAccessCheck': {'chat':'GROUP_AUTHORIZATION_REQUIRED',
                               'toolsThenManifest':'DELIVERY_NOT_CONFIGURED'},
        'note':'Partial backend probe with a fake runner; no HTTP route, original UI, or capability card rendered.',
    }
    pathlib.Path(__file__).with_suffix('.json').write_text(json.dumps(out,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(out,ensure_ascii=False,indent=2))
if __name__ == '__main__': main()
