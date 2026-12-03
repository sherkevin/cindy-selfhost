#!/usr/bin/env python3
"""M08 auxiliary-chain validation, adaptation and one-shot fallback tests.

The fallback execution tests inject a deterministic executor: no provider is
contacted and no credential is read.  The separate live harness exercises the
approved gateway with a synthetic controlled failure.
"""
from __future__ import annotations
import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2];sys.path.insert(0,str(ROOT))
from selfhost.models import auxiliary_models as am
from selfhost.models.model_metadata import build_selector_catalog
class AuxiliaryTests(unittest.TestCase):
    def setUp(self): self._dir=tempfile.TemporaryDirectory(prefix='aux-',dir=os.environ.get('CINDY_MODEL_PREVIEW_TMP') or None);self.root=Path(self._dir.name)
    def tearDown(self): self._dir.cleanup()
    def row(self,identity,*,disabled=False,health='available',context=1000,efforts=None,default=None):
        p,m=identity.split(':',1);return {'identity':identity,'providerId':p,'modelId':m,'disabled':disabled,'blockedReason':None,'selectable':not disabled,'health':{'state':health},'contextWindow':context,'maxOutputTokens':100,'efforts':efforts,'defaultEffort':default}
    def test_disabled_or_unavailable_candidates_are_skipped_in_order(self):
        rows=[self.row('p:a',disabled=True,efforts=['low','medium','high']),self.row('p:b',health='unavailable',efforts=['low','medium','high']),self.row('p:c',efforts=['low','medium','high'])]
        result=am.resolve_auxiliary_chain([{'providerId':'p','model':'a'},{'providerId':'p','model':'b'},{'providerId':'p','model':'c','effort':'low'}],rows,requested_effort='high')
        self.assertEqual(result['model'],'c');self.assertEqual(result['effort'],'high');self.assertEqual([x['state'] for x in result['attempts']],['disabled','unavailable'])
    def test_all_unavailable_refuses_implicit_default(self):
        with self.assertRaises(am.AuxiliaryError) as c: am.resolve_auxiliary_chain([{'providerId':'p','model':'a'}],[self.row('p:a',health='unavailable')])
        self.assertEqual(c.exception.code,'AUXILIARY_CHAIN_UNAVAILABLE')
        with self.assertRaises(am.AuxiliaryError): am.resolve_auxiliary_chain([],[])
    def test_missing_catalog_row_does_not_invent_a_model(self):
        with self.assertRaises(am.AuxiliaryError) as c: am.resolve_auxiliary_chain([{'providerId':'p','model':'missing'}],[self.row('p:a')])
        self.assertIn('missing',c.exception.detail)
    def test_invalid_efforts_and_schema_fail_structured(self):
        row=self.row('p:a',efforts=['low','high'])
        for bad in ([], 'invalid', 4, {'x':1}, True):
            with self.subTest(bad=bad):
                with self.assertRaises(am.AuxiliaryError) as c:
                    am.resolve_auxiliary_chain([{'providerId':'p','model':'a','effort':bad}],[row])
                self.assertEqual(c.exception.code,'AUXILIARY_EFFORT_INVALID')
                self.assertNotIsInstance(c.exception,TypeError)
        with self.assertRaises(am.AuxiliaryError) as c:
            am.resolve_auxiliary_chain([{'providerId':'p','model':'a'}],[row],requested_effort=[])
        self.assertEqual(c.exception.code,'AUXILIARY_EFFORT_INVALID')
        with self.assertRaises(am.AuxiliaryError) as c:
            am.resolve_auxiliary_chain([{'providerId':'p','model':'a'}],[row],requested_effort='invalid')
        self.assertEqual(c.exception.code,'AUXILIARY_EFFORT_INVALID')
        for bad in ([{'providerId':'p','model':'a','extra':1}], [{'providerId':'p','model':'a'}, 'x'], None, {'providerId':'p','model':'a'}):
            with self.subTest(chain=bad):
                with self.assertRaises(am.AuxiliaryError) as c:
                    am.resolve_auxiliary_chain(bad,[row])  # type: ignore[arg-type]
                self.assertEqual(c.exception.code,'AUXILIARY_CHAIN_INVALID')
    def test_same_model_name_uses_provider_identity_context_and_effort_limits(self):
        rows=[self.row('provider-one:same',context=1000,efforts=['low','medium'],default='medium'),self.row('provider-two:same',context=2000,efforts=['low','high'],default='high')]
        first=am.resolve_auxiliary_chain([{'providerId':'provider-one','model':'same'}],rows,requested_effort='high')
        second=am.resolve_auxiliary_chain([{'providerId':'provider-two','model':'same'}],rows,requested_effort='high')
        self.assertEqual((first['identity'],first['contextWindow'],first['effort']),('provider-one:same',1000,'medium'))
        self.assertEqual((second['identity'],second['contextWindow'],second['effort']),('provider-two:same',2000,'high'))
        self.assertEqual(first['efforts'],['low','medium']);self.assertEqual(second['maxOutputTokens'],100)
    def test_projected_catalog_keeps_same_named_specs_separate(self):
        providers={'version':1,'providers':[],'presets':[]}
        provider_models={'schemaVersion':1,'providers':{
            'provider-one':[{'id':'same','name':'One','contextWindow':1000,'maxOutput':100,'efforts':['low','medium'],'defaultEffort':'medium'}],
            'provider-two':[{'id':'same','name':'Two','contextWindow':2000,'maxOutput':200,'efforts':['low','high'],'defaultEffort':'high'}],
        }}
        catalog=build_selector_catalog(providers_document=providers,provider_models_document=provider_models)
        first=am.resolve_auxiliary_chain([{'providerId':'provider-one','model':'same'}],catalog['models'],requested_effort='high')
        second=am.resolve_auxiliary_chain([{'providerId':'provider-two','model':'same'}],catalog['models'],requested_effort='high')
        self.assertEqual((first['identity'],first['contextWindow'],first['maxOutputTokens'],first['effort']),('provider-one:same',1000,100,'medium'))
        self.assertEqual((second['identity'],second['contextWindow'],second['maxOutputTokens'],second['effort']),('provider-two:same',2000,200,'high'))
    def test_execution_failure_advances_to_next_explicit_candidate_with_lightest_effort(self):
        rows=[self.row('p:first',efforts=['high']),self.row('p:second',efforts=['low','medium','high'])]
        calls=[]
        def execute(route):
            calls.append(route)
            if len(calls)==1: raise RuntimeError('synthetic controlled failure')
            return {'text':'AUX_OK','sessionId':'synthetic'}
        result=am.execute_auxiliary_chain([{'providerId':'p','model':'first'},{'providerId':'p','model':'second'}],rows,execute,requested_effort='high')
        self.assertEqual(result['model'],'second');self.assertEqual(result['effort'],'low')
        self.assertEqual([x['state'] for x in result['attempts']],['failed','used'])
        self.assertEqual(result['execution']['text'],'AUX_OK')
        self.assertEqual([r['effort'] for r in calls],['high','low'])
    def test_execution_never_calls_default_after_all_candidates_unavailable(self):
        calls=[]
        with self.assertRaises(am.AuxiliaryError) as c:
            am.execute_auxiliary_chain([{'providerId':'p','model':'missing'}],[self.row('p:a')],lambda route:calls.append(route))
        self.assertEqual(c.exception.code,'AUXILIARY_CHAIN_EXECUTION_FAILED');self.assertEqual(calls,[])
    def test_cli_malformed_chain_and_effort_are_structured(self):
        cli=ROOT/'selfhost/models/model_cli.py'
        bad_chain=self.root/'bad.json';bad_chain.write_text(json.dumps({'models':[{'providerId':'p','model':'a','extra':1}]}))
        for args,expected in (([str(bad_chain)],'AUXILIARY_CHAIN_INVALID'),([str(self.root/'missing.json')],'AUXILIARY_CHAIN_INVALID')):
            r=subprocess.run([sys.executable,str(cli),'auxiliary','--chain',*args],cwd=str(ROOT),stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=60)
            self.assertEqual(r.returncode,2,r.stderr);out=json.loads(r.stderr);self.assertEqual(out['error']['code'],expected)
        chain=self.root/'chain.json';chain.write_text(json.dumps([{'providerId':'p','model':'a'}]))
        bad_effort=self.root/'bad-effort.json';bad_effort.write_text(json.dumps([{'providerId':'p','model':'a','effort':[]}]))
        r=subprocess.run([sys.executable,str(cli),'auxiliary','--chain',str(bad_effort),'--catalog',str(self.root/'catalog.json')],cwd=str(ROOT),stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=60)
        self.assertEqual(r.returncode,2,r.stderr);self.assertEqual(json.loads(r.stderr)['error']['code'],'AUXILIARY_EFFORT_INVALID')
    def test_cli_entry_uses_explicit_chain_and_projected_catalog(self):
        catalog=build_selector_catalog()
        candidate=next(row for row in catalog['models'] if row['selectable'] and not row['disabled'])
        chain=self.root/'chain.json';chain.write_text(json.dumps([{'providerId':candidate['providerId'],'model':candidate['modelId']}]))
        cli=ROOT/'selfhost/models/model_cli.py'
        r=subprocess.run([sys.executable,str(cli),'auxiliary','--chain',str(chain)],cwd=str(ROOT),stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=60)
        self.assertEqual(r.returncode,0,r.stderr)
        out=json.loads(r.stdout);self.assertEqual(out['identity'],candidate['identity']);self.assertEqual(out['source'],'auxiliary-chain')
if __name__=='__main__': unittest.main(verbosity=2)
