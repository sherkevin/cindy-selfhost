import assert from 'node:assert/strict';
import { test, after } from 'node:test';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { ownedBinaryMirrorBase } from '../../scripts/shared/client-endpoint-build-env.mjs';

const dir = fs.mkdtempSync(path.join(os.tmpdir(),'cindy-build-mirror-'));
fs.mkdirSync(path.join(dir,'config'));
after(() => fs.rmSync(dir,{recursive:true,force:true}));
function base(profile, mirror) {
  fs.writeFileSync(path.join(dir,'config/native-endpoint-profile.json'),JSON.stringify(profile));
  return ownedBinaryMirrorBase({repoRoot:dir,env:{CINDY_AUTH_REGION:'global',XDT_CDN_BASE_URL:mirror}});
}
const upstream = {mode:'upstream'};
const owned = {mode:'selfhost',cn:'https://intranet.example',global:'https://lab.example:9443',
  sharedChatOrigin:null,useRegionalMirror:false};
test('an unconfigured installation cannot fall back to a vendor mirror', () => {
  assert.throws(() => base(upstream,undefined), /No operator binary mirror/);
  for (const url of ['https://hotfix.cindy.app/cindy','https://cdn.cindy.com.cn./app','https://cindy.cn',
                     'http://not-local.example','https://name@assets.example/','https://assets.example/?key=1']) {
    assert.throws(() => base(upstream,url));
  }
});
test('builds only use their configured regional mirror and exact TLS port', () => {
  assert.equal(base(owned,undefined),'https://lab.example:9443/global');
  assert.equal(base(owned,'https://lab.example:9443/packages/'),'https://lab.example:9443/packages');
  assert.throws(() => base(owned,'https://lab.example/packages'));
  assert.throws(() => base(owned,'https://elsewhere.example'));
});
