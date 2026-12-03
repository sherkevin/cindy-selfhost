#!/usr/bin/env python3
"""M08 auxiliary-chain fallback tests; no model request or credential."""
from __future__ import annotations
import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2];sys.path.insert(0,str(ROOT))
from selfhost.models import auxiliary_models as am
from selfhost.models.model_metadata import build_selector_catalog
class AuxiliaryTests(unittest.TestCase):
    def setUp(self): self._dir=tempfile.TemporaryDirectory(prefix='aux-',dir=os.environ.get('CINDY_MODEL_PREVIEW_TMP') or None);self.root=Path(self._dir.name)
    def tearDown(self): self._dir.cleanup()
    def row(self,identity,*,disabled=False,health='available'):
        p,m=identity.split(':',1);return {'identity':identity,'providerId':p,'modelId':m,'disabled':disabled,'blockedReason':None,'selectable':not disabled,'health':{'state':health}}
    def test_disabled_or_unavailable_candidates_are_skipped_in_order(self):
        rows=[self.row('p:a',disabled=True),self.row('p:b',health='unavailable'),self.row('p:c')]
        result=am.resolve_auxiliary_chain([{'providerId':'p','model':'a'},{'providerId':'p','model':'b'},{'providerId':'p','model':'c','effort':'low'}],rows,requested_effort='high')
        self.assertEqual(result['model'],'c');self.assertEqual(result['effort'],'high');self.assertEqual([x['state'] for x in result['attempts']],['disabled','unavailable'])
    def test_all_unavailable_refuses_implicit_default(self):
        with self.assertRaises(am.AuxiliaryError) as c: am.resolve_auxiliary_chain([{'providerId':'p','model':'a'}],[self.row('p:a',health='unavailable')])
        self.assertEqual(c.exception.code,'AUXILIARY_CHAIN_UNAVAILABLE')
        with self.assertRaises(am.AuxiliaryError): am.resolve_auxiliary_chain([],[])
    def test_missing_catalog_row_does_not_invent_a_model(self):
        with self.assertRaises(am.AuxiliaryError) as c: am.resolve_auxiliary_chain([{'providerId':'p','model':'missing'}],[self.row('p:a')])
        self.assertIn('missing',c.exception.detail)
    def test_cli_entry_uses_explicit_chain_and_projected_catalog(self):
        catalog=build_selector_catalog()
        candidate=next(row for row in catalog['models'] if row['selectable'] and not row['disabled'])
        chain=self.root/'chain.json';chain.write_text(json.dumps([{'providerId':candidate['providerId'],'model':candidate['modelId']}]))
        cli=ROOT/'selfhost/models/model_cli.py'
        r=subprocess.run([sys.executable,str(cli),'auxiliary','--chain',str(chain)],cwd=str(ROOT),stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=60)
        self.assertEqual(r.returncode,0,r.stderr)
        out=json.loads(r.stdout);self.assertEqual(out['identity'],candidate['identity']);self.assertEqual(out['source'],'auxiliary-chain')
if __name__=='__main__': unittest.main(verbosity=2)
