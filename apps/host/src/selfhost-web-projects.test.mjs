import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import {
  ensureRoomProject, loadProjectStore, projectForRoom, projectInfoSnapshot,
  setProjectAlias, updateProjectInfo,
} from './selfhost-web-projects.mjs';

test('two rooms get isolated real directories and project metadata survives reload', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'd07-projects-'));
  const profile = path.join(root, 'profile'); fs.mkdirSync(profile, { recursive: true });
  process.env.CINDY_SELFHOST_PROFILE_DIR = profile;
  process.env.CINDY_SELFHOST_PROJECT_ROOT = path.join(root, 'projects');
  try {
    const store = loadProjectStore(profile, '11111111-1111-4111-8111-111111111111');
    const one = ensureRoomProject(store, '22222222-2222-4222-8222-222222222222', 'D07 One');
    const two = ensureRoomProject(store, '33333333-3333-4333-8333-333333333333', 'D07 Two');
    assert.notEqual(one.directory, two.directory);
    assert.equal(fs.statSync(one.directory).isDirectory(), true);
    assert.equal(fs.statSync(two.directory).isDirectory(), true);
    const snapshot = projectInfoSnapshot(store, '11111111-1111-4111-8111-111111111111');
    assert.deepEqual(snapshot.aliases.map((row) => row.alias).sort(), ['D07 One', 'D07 Two']);
    setProjectAlias(store, one.projectKey, 'D07 One Renamed');
    updateProjectInfo(store, { projectKey: one.projectKey, value: { icon: 'text:DO:blue' } },
      '11111111-1111-4111-8111-111111111111');
    const reloaded = loadProjectStore(profile, '11111111-1111-4111-8111-111111111111');
    assert.equal(projectForRoom(reloaded, '22222222-2222-4222-8222-222222222222').alias, 'D07 One Renamed');
    assert.equal(projectInfoSnapshot(reloaded, '11111111-1111-4111-8111-111111111111')
      .icons[one.projectKey], 'text:DO:blue');
    const other = loadProjectStore(profile, '44444444-4444-4444-8444-444444444444');
    assert.equal(Object.keys(other.value.projects).length, 0);
    assert.deepEqual(projectInfoSnapshot(other, '44444444-4444-4444-8444-444444444444').aliases, []);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});
