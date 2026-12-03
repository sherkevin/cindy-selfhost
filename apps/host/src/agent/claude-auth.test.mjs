import assert from 'node:assert/strict';
import test from 'node:test';
import os from 'node:os';
import fs from 'node:fs';
import path from 'node:path';

import { configureHostOwner } from './claude-auth.mjs';
import { getActiveAppSession, LOCAL_DATA_OWNER_ID } from '../../../desktop/src/main/appSessionState.ts';
import { activeDataOwnerId, isOwnerBoundaryPending, ownerScopedPath } from '../../../desktop/src/main/ownerContext.ts';

test('host owner facts are installed explicitly and fail closed without an owner', async () => {
  configureHostOwner({ userDataDir: '/tmp/cindy-host-owner-test', ownerId: 'owner-x' });
  assert.equal(activeDataOwnerId(), 'owner-x');
  assert.equal(isOwnerBoundaryPending(), false);
  assert.match(ownerScopedPath('file.json'), /owners[\\/][0-9a-f]{20}[\\/]file\.json$/);

  configureHostOwner({ userDataDir: '/tmp/cindy-host-owner-test', ownerId: null });
  assert.equal(activeDataOwnerId(), null);
  assert.throws(() => ownerScopedPath('file.json'), /no active owner/);
});

// A cloud-to-local switch after construction invalidates every owner-bound provider.
test('local first run opens the reserved owner directly and rejects conflicting owners', t => {
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'host-local-catalog-'));
  t.after(() => fs.rmSync(userDataDir, { recursive: true, force: true }));
  configureHostOwner({ userDataDir, ownerId: LOCAL_DATA_OWNER_ID, localMode: true });
  assert.equal(getActiveAppSession().mode, 'local');
  assert.equal(activeDataOwnerId(), LOCAL_DATA_OWNER_ID);
  assert.throws(() => configureHostOwner({ userDataDir, ownerId: 'cloud-other', localMode: true }),
    /local owner/i);
});
