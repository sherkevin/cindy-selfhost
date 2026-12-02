"""Opt-in integrated preview acceptance via actual UI HTTP, real model and native runner.
Uses only operator-inherited approved gateway, isolated loopback and temporary data.
The browser HTTP contract is tested; this is not a GUI-click or physical-device test.
"""
import json
import os
from pathlib import Path
import time
import unittest
import uuid
from urllib.parse import urlsplit
from preview_release_real_e2e import ReferencePreviewTest, MODEL


class LivePreviewTest(ReferencePreviewTest):
    def test_real_multi_partner_dispatch_and_restart(self):
        env = {k: os.environ[k] for k in ('ANTHROPIC_BASE_URL', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_API_KEY') if os.environ.get(k)}
        if not env.get('ANTHROPIC_BASE_URL') or not (env.get('ANTHROPIC_AUTH_TOKEN') or env.get('ANTHROPIC_API_KEY')):
            self.skipTest('operator-approved gateway environment unavailable')
        if urlsplit(env['ANTHROPIC_BASE_URL']).hostname not in ('127.0.0.1', 'localhost', '::1'):
            self.fail('this acceptance is limited to the existing local gateway')
        self.init_two_partners()
        started = self.run_preview('start', env=env)
        self.started = True
        self.assertTrue(started['ui']['healthy'])
        self.assertEqual(len(started['real']['runners']), 2)
        self.assertTrue(all(r['running'] for r in started['real']['runners']))
        opener, base = self.login()
        def api(method, path, body=None):
            status, result = self.ui_call(opener, base, method, path, body)
            self.assertEqual(status, 200, 'unexpected UI response for '+path)
            return result
        def create(name, actors):
            return api('POST', '/api/preview/groups', {'name': name, 'participants': actors})['roomId']
        def dispatch(room, actors, marker):
            result = api('POST','/api/rpc',{'action':'send','args':[{'groupId':room,'text':'Reply with text exactly '+marker+' and use an empty mentions array.','clientId':str(uuid.uuid4()),'mentions':{'botIds':actors}}]})
            self.assertEqual({d['partnerId'] for d in result['dispatches']},set(actors))
        def wait_replies(room, actors, marker, deadline=120):
            stop=time.monotonic()+deadline
            while time.monotonic()<stop:
                messages=api('POST','/api/rpc',{'action':'group','args':[room]})['group']['messages']
                replied={m['authorId'] for m in messages if m['authorId'] in actors and marker in m.get('content','')}
                if replied==set(actors):return
                time.sleep(1)
            self.fail('missing actual model reply: '+marker)
        def receipts(index, count):
            stop=time.monotonic()+20
            path=self.home/'logs'/f'runner-{index}-receipt.jsonl'
            while time.monotonic()<stop:
                if path.exists():
                    rows=[json.loads(x) for x in path.read_text().splitlines() if x.strip()]
                    done=[x for x in rows if x.get('status')=='completed']
                    if len(done)>=count:
                        self.assertEqual(len(done),count)
                        self.assertTrue(all(x.get('model')==MODEL and x.get('sessionHash') for x in done))
                        return done
                time.sleep(.5)
            self.fail('missing native model receipt')
        partners=api('GET','/api/preview/partners')['partners']; a,b=[x['id'] for x in partners]
        room=create('Live acceptance A',[a,b]); marker='AINDY_UI_'+uuid.uuid4().hex[:12].upper()
        dispatch(room,[a,b],marker+'_AB');wait_replies(room,[a,b],marker+'_AB')
        first_a=receipts(1,1)[0];first_b=receipts(2,1)[0]
        self.assertNotEqual(first_a['sessionHash'],first_b['sessionHash'])
        initial_pids={r['index']:r['pid'] for r in started['real']['runners']}
        added=api('POST','/api/preview/partners',{'name':'Designer C'})
        self.assertTrue(added['runnerStarted']); self.assertFalse(added['restartRequired']); c=added['partner']['partnerId']
        record=json.loads((self.home/'run.json').read_text())
        live_pids={r['index']:r['pid'] for r in record['runners']}
        for index,pid in initial_pids.items():
            self.assertEqual(live_pids[index],pid,'hot add disturbed existing runner '+str(index))
            self.assertTrue(Path(f'/proc/{pid}').exists())
        self.assertNotIn(live_pids[3],set(initial_pids.values()))
        new_room=create('Live acceptance C',[c]); dispatch(new_room,[c],marker+'_C'); wait_replies(new_room,[c],marker+'_C')
        first_c=receipts(3,1)[0]; self.assertNotIn(first_c['sessionHash'],{first_a['sessionHash'],first_b['sessionHash']})
        restarted=self.run_preview('restart',env=env);self.assertEqual(len(restarted['real']['runners']),3);self.assertTrue(all(r['running'] for r in restarted['real']['runners']))
        restarted_pids={r['index']:r['pid'] for r in restarted['real']['runners']}
        self.assertNotEqual(restarted_pids[1],live_pids[1]); self.assertNotEqual(restarted_pids[3],live_pids[3])
        opener,base=self.login()
        dispatch(room,[a],marker+'_RESUME');wait_replies(room,[a],marker+'_RESUME')
        second_a=receipts(1,2)[1];self.assertEqual(first_a['sessionHash'],second_a['sessionHash'])
        dispatch(new_room,[c],marker+'_C_RESUME');wait_replies(new_room,[c],marker+'_C_RESUME')
        second_c=receipts(3,2)[1];self.assertEqual(first_c['sessionHash'],second_c['sessionHash'])
        stopped=self.run_preview('stop');self.started=False;self.assertTrue(stopped['stopped']);self.assertTrue(stopped.get('hotAddStopped'));self.assertEqual(sorted(stopped['stoppedRunners']),[1,2,3])
        for port in (self.port,self.ui_port):
            import socket
            with self.assertRaises(OSError):socket.create_connection(('127.0.0.1',port),timeout=.5).close()
        result={'result':'PASS','model':MODEL,'mode':'real-native','tasksCompleted':5,'initialPartners':2,'hotAddedPartnerNoRestart':True,'existingRunnersPreserved':True,'runnersAfterRestart':3,'sessionIsolation':True,'sameSessionAcrossRestart':True,'cleanShutdown':True,'scope':'actual UI HTTP routes and real local DeepSeek, not native GUI or physical devices'}
        target=os.environ.get('CINDY_PREVIEW_LIVE_EVIDENCE')
        if target:Path(target).write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
        print('LIVE_PREVIEW_RESULT '+json.dumps(result),flush=True)


if __name__=='__main__':
    suite=unittest.TestSuite([LivePreviewTest('test_real_multi_partner_dispatch_and_restart')])
    result=unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() and result.testsRun==1 and not result.skipped else 1)
