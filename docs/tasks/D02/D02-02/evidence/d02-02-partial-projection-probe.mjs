import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

import { fileURLToPath } from 'node:url';
const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, '../../../../..');
const src = fs.readFileSync(path.join(repo, 'apps/web/shim.js'), 'utf8');
const block = src.match(/const CAPABILITY_NOTICE_TEXT = \[[\s\S]*?\n    \];/)[0];
const fnText = src.match(/function projectCapabilityNotices\(group\) \{[\s\S]*?\n    \}/)[0];
const project = new Function(block + '\n' + fnText + '\nreturn projectCapabilityNotices;')();

function message(content, authorKind = 'bot', deleted = false) {
  return { id: 'm', content, authorKind, deleted, kind: 'message' };
}
const denied = 'B03 Partner could not run this tool: group authorization has expired or does not allow this action.';
const unavailable = "B03 Partner's group authorization could not be verified, so this tool did not run. Try again after the connection recovers.";
const group = { messages: [
  message(denied),
  message(unavailable),
  message(denied, 'user'),
  message(denied, 'bot', true),
  message('ordinary message'),
] };
project(group);
assert.equal(group.messages[0].kind, 'notice');
assert.equal(group.messages[0].capabilityNoticeCode, 'GROUP_AUTHORIZATION_REQUIRED');
assert.equal(group.messages[1].kind, 'notice');
assert.equal(group.messages[1].capabilityNoticeCode, 'GROUP_AUTHORIZATION_UNAVAILABLE');
assert.equal(group.messages[2].kind, 'message');
assert.equal(group.messages[2].capabilityNoticeCode, undefined);
assert.equal(group.messages[3].kind, 'message');
assert.equal(group.messages[3].capabilityNoticeCode, undefined);
assert.equal(group.messages[4].kind, 'message');
const out = {
  candidate: '9dd55712471ceb7e8a9986215ae1999388acc8e5',
  source: 'apps/web/shim.js CAPABILITY_NOTICE_TEXT + projectCapabilityNotices',
  cases: {
    deniedTextMapsTo: group.messages[0].capabilityNoticeCode,
    unavailableTextMapsTo: group.messages[1].capabilityNoticeCode,
    humanAuthorIgnored: group.messages[2].kind === 'message',
    deletedIgnored: group.messages[3].kind === 'message',
    ordinaryIgnored: group.messages[4].kind === 'message',
  },
  note: 'Extracted-function probe only; it does not render the original BotGroupCapabilityNotice card.',
};
fs.writeFileSync(path.join(here, 'd02-02-partial-projection-probe.json'), JSON.stringify(out, null, 2) + '\n');
console.log(JSON.stringify(out, null, 2));
