"""Independent combined checks for the exact original S04 and N09 criteria.

The provider quota and accounting inputs are controlled fixtures as allowed by
both matrix rows. Real HTTP, SQLite, worker identities and delivery files are
exercised. No real provider quota, paid model, or private user data is used.
"""
import asyncio
import os
from pathlib import Path
import sys
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'selfhost/chat'))
sys.path.insert(0,str(ROOT/'selfhost/tests'))
from test_milestones import StageTests
from model_preview_provider_sharing import ShareBase

class GoalClosure(StageTests):
    async def test_accepted_stage_not_repeated_after_quota(self):
        self.enable_auto_resume(delay=1,backoff=1,attempts=2,resumes=3)
        await self.cmd('start')
        before=await self.stage('draft','Operator first accepted delivery')
        self.assertEqual(before['step'],'refine')
        self.assertEqual(before['attempts'][0]['result'],'accepted')
        accepted=before['attempts'][0].copy()
        original=before['attempts'][1]['origin']
        interrupted=await self.claim(self.lead_token)
        self.assertIsNotNone(interrupted)
        await self.fail_usage(interrupted)
        waiting=await self.api(self.reader,self.route)
        self.assertEqual(waiting['state'],'usage_limited')
        self.assertEqual(waiting['attempts'][0],accepted)
        self.assertIsNone(await self.claim(self.lead_token))
        await asyncio.sleep(1.6)
        resumed=await self.api(self.reader,self.route)
        self.assertEqual(resumed['state'],'active')
        self.assertEqual(resumed['autoResumes'],1)
        self.assertEqual(len(resumed['attempts']),2)
        self.assertEqual(resumed['attempts'][0],accepted)
        self.assertEqual(resumed['attempts'][1]['origin'],original)
        again=await self.api(self.reader,self.route)
        self.assertEqual(again['autoResumes'],1)
        # The prior role slots are no longer active; release them through their
        # existing host operation, as in the baseline restart test.
        from store import uid
        for row in self.store.db.execute('SELECT id,worker FROM recruit_slots WHERE released=0').fetchall():
            await self.api(self.host,'hosts/slots/'+row['id'],{'workerId':row['worker'],'action':'release'})
        final=await self.stage('refine','Operator final after quota')
        self.assertEqual(final['state'],'completed')
        self.assertEqual(len(final['attempts']),2)
        self.assertEqual(final['attempts'][0],accepted)
        self.assertEqual(final['attempts'][1]['origin'],original)
        self.assertEqual([a['result'] for a in final['attempts']],['accepted','accepted'])
        self.assertIsNone(await self.claim(self.lead_token))

class BudgetClosure(ShareBase):
    def test_member_usage_threshold_isolation_and_records(self):
        self.make_share(members=(('member-a',100,'tokens'),('member-b',100,'tokens')))
        self.record('a-one',member='member-a',input_tokens=70,output_tokens=10)
        self.record('b-one',member='member-b',input_tokens=20,output_tokens=10)
        self.record('a-two',member='member-a',input_tokens=20,output_tokens=10)
        self.assertEqual(self.status('member-a')['budget']['used'],110)
        self.assertEqual(self.status('member-b')['budget']['used'],30)
        self.assertEqual(self.select_error('member-a')['code'],'MEMBER_BUDGET_EXCEEDED')
        self.assertEqual(self.select('member-b')['authorization']['used'],30)
        self.record('b-two',member='member-b',input_tokens=4,output_tokens=6)
        self.assertEqual(self.status('member-b')['budget']['used'],40)
        self.assertEqual(self.status('member-a')['budget']['used'],110)
        self.assertEqual(len(self.usage()['receipts']),4)
        self.record('a-two',member='member-a',input_tokens=20,output_tokens=10)
        self.assertEqual(self.status('member-a')['budget']['used'],110)
        self.assertEqual(len(self.usage()['receipts']),4)

if __name__=='__main__':
    suite=unittest.TestSuite([GoalClosure('test_accepted_stage_not_repeated_after_quota'),BudgetClosure('test_member_usage_threshold_isolation_and_records')])
    result=unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() and result.testsRun==2 and not result.skipped else 1)
