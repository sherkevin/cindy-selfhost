import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { executeTaskTags } from './selfhost-web-tags.mjs';

test('task tags persist per account and attach to a synthetic Web task', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'd07-tags-'));
  try {
    const profile = root;
    const account = '11111111-1111-4111-8111-111111111111';
    const created = executeTaskTags(profile, account, {
      action: 'create', name: 'D07 Tag', color: 'blue',
    });
    assert.equal(created.tags.length, 1);
    const tag = created.tags[0];
    const attached = executeTaskTags(profile, account, {
      action: 'attach', sessionIds: ['web-plan:room:plan'], tagIds: [tag.id],
    });
    assert.deepEqual(attached.sessions[0].tags.map((row) => row.name), ['D07 Tag']);
    const reloaded = executeTaskTags(profile, account, {
      action: 'get', sessionIds: ['web-plan:room:plan'],
    });
    assert.deepEqual(reloaded.sessions[0].tags.map((row) => row.id), [tag.id]);
    const other = executeTaskTags(profile, '22222222-2222-4222-8222-222222222222', { action: 'list' });
    assert.deepEqual(other.tags, []);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});
