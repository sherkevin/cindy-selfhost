#!/usr/bin/env python3
"""Projection from an existing preview model-settings file into the M08 Web page."""
from __future__ import annotations
import importlib.util, json, os, pathlib, tempfile, unittest
ROOT=pathlib.Path(__file__).resolve().parents[2]
def load():
 spec=importlib.util.spec_from_file_location('preview_release',ROOT/'selfhost/deploy/preview-release.py')
 module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module
class ReleaseModelUiTests(unittest.TestCase):
 def setUp(self):
  self._dir=tempfile.TemporaryDirectory(prefix='release-ui-',dir=os.environ.get('CINDY_MODEL_PREVIEW_TMP') or None);self.home=pathlib.Path(self._dir.name);os.chmod(self.home,0o700);(self.home/'runner').mkdir(mode=0o700);self.module=load();self.old={k:os.environ.get(k) for k in ('ANTHROPIC_BASE_URL','ANTHROPIC_AUTH_TOKEN')};os.environ['ANTHROPIC_BASE_URL']='http://127.0.0.1:3425';os.environ['ANTHROPIC_AUTH_TOKEN']='synthetic-unit-token'
 def tearDown(self):
  for k,v in self.old.items():
   if v is None: os.environ.pop(k,None)
   else: os.environ[k]=v
  self._dir.cleanup()
 def test_existing_model_settings_projects_default_page_without_token_value(self):
  (self.home/'runner'/'model-settings.json').write_text(json.dumps({'model':'tencent-cloud/deepseek-v4.1-flash-1017','model_env':'inherit','env':{}}),encoding='utf-8');os.chmod(self.home/'runner'/'model-settings.json',0o600)
  options,reason=self.module.prepare_model_ui(self.home)
  self.assertIsNone(reason);self.assertTrue(options['modelUi']);self.assertEqual(options['modelProfile'],'approved-gateway')
  chain=json.loads(pathlib.Path(options['modelChain']).read_text());self.assertEqual(chain['models'],[{'providerId':'approved-gateway','model':'tencent-cloud/deepseek-v4.1-flash-1017'}])
  profile=json.loads((pathlib.Path(options['modelConfigDir'])/'approved-gateway.json').read_text());self.assertEqual(profile['env']['ANTHROPIC_AUTH_TOKEN'],'${ANTHROPIC_AUTH_TOKEN}');self.assertNotIn('synthetic-unit-token',json.dumps(profile))
 def test_no_model_config_returns_explicit_guidance(self):
  options,reason=self.module.prepare_model_ui(self.home)
  self.assertIsNone(options);self.assertIn('未配置模型页',reason)
if __name__=='__main__': unittest.main(verbosity=2)
