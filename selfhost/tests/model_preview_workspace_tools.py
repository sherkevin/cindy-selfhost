#!/usr/bin/env python3
"""M01 task-local artifact tool validation, including empty check_delivery."""
from __future__ import annotations
import os, pathlib, stat, tempfile, unittest
ROOT=pathlib.Path(__file__).resolve().parents[2]
import sys;sys.path.insert(0,str(ROOT/'selfhost/runner'))
import workspace_tools as wt
class WorkspaceToolsTests(unittest.TestCase):
 def setUp(self):
  self._dir=tempfile.TemporaryDirectory(prefix='m01-tool-',dir=os.environ.get('CINDY_MODEL_PREVIEW_TMP') or None);self.lane=pathlib.Path(self._dir.name);self.store=self.lane/'m01-artifact'
 def tearDown(self): self._dir.cleanup()
 def call(self,tool,args): return wt.invoke(tool,args,'op',store=self.store)
 def test_check_delivery_accepts_its_legal_empty_arguments(self):
  self.assertFalse(self.call('check_delivery',{})['ok'])
  self.call('write_file',{'name':'artifact.md','text':'M01','previousSha256':None})
  result=self.call('check_delivery',{})
  self.assertTrue(result['ok']);self.assertEqual(result['files']['artifact.md'],wt._sha('M01'))
 def test_path_traversal_and_unknown_names_are_rejected(self):
  for name in ('../x.md','sub/x.md','artifact.txt','','ARTIFACT.md'):
   with self.assertRaises(ValueError): self.call('read_file',{'name':name})
 def test_revision_conflict_and_duplicate_create_are_rejected(self):
  self.call('write_file',{'name':'artifact.md','text':'one','previousSha256':None})
  with self.assertRaises(ValueError): self.call('write_file',{'name':'artifact.md','text':'two','previousSha256':None})
  self.call('write_file',{'name':'artifact.md','text':'two','previousSha256':wt._sha('one')})
  with self.assertRaises(ValueError): self.call('write_file',{'name':'artifact.md','text':'three','previousSha256':wt._sha('one')})
 def test_symlinked_artifact_is_not_followed(self):
  self.store.mkdir(mode=0o700);(self.store/'outside.md').write_text('outside')
  (self.store/'artifact.md').symlink_to(self.store/'outside.md')
  self.call('write_file',{'name':'artifact.md','text':'x','previousSha256':None})
  self.assertEqual((self.store/'outside.md').read_text(),'outside')
  self.assertTrue((self.store/'artifact.md').is_file())
  self.assertTrue(self.call('check_delivery',{})['ok'])
if __name__=='__main__': unittest.main(verbosity=2)
