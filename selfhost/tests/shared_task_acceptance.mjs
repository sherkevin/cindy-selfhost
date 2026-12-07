/**
 * S05 / D07-04 acceptance: shared task invitations over the self-hosted domain.
 *
 * The relay's sharing authority is `createSharedTaskService` and every host
 * operation is fenced by `authorizeSharedTaskOperation`. This test drives those
 * production entry points through the same four states required by the matrix:
 * read, collaborate, revoke and expire, checking both the owner and guest views.
 *
 * It uses an in-memory durable repository so no account, relay or network is
 * required; the service is otherwise the exact implementation the self-hosted
 * Agent-Net relay loads. Run with:
 *
 *   node --import tsx --test selfhost/tests/shared_task_acceptance.mjs
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createSharedTaskService } from '../../packages/device-link-sharing/src/sharedTasks.ts';
import { authorizeSharedTaskOperation } from '../../packages/device-link/src/sharedTask.ts';

function memoryRepository() {
  let state = { tasks: new Map(), invitations: new Map() };
  let chain = Promise.resolve();
  const clone = (value) => structuredClone(value);
  const transaction = (owner, work, guestAccountId) => {
    const run = async () => {
      const draft = {
        tasks: new Map([...state.tasks].map(([id, task]) => [id, clone(task)])),
        invitations: new Map([...state.invitations].map(([digest, invite]) => [digest, clone(invite)])),
      };
      const tx = {
        async get(id) {
          const task = draft.tasks.get(id);
          return task?.ownerAccountId === owner ? clone(task) : null;
        },
        async listActive() {
          return [...draft.tasks.values()]
            .filter((task) => task.ownerAccountId === owner && task.status === 'active')
            .map(clone);
        },
        async countJoinedActive() {
          assert.equal(typeof guestAccountId, 'string', 'a guest account is required for the joined count');
          return [...draft.tasks.values()].filter((task) => task.status === 'active'
            && task.guests.some((guest) => guest.accountId === guestAccountId && guest.status === 'joined')).length;
        },
        async save(task) {
          assert.equal(task.ownerAccountId, owner);
          draft.tasks.set(task.sharedTaskId, clone(task));
        },
        async invite(invite) {
          assert.equal(invite.ownerAccountId, owner);
          draft.invitations.set(invite.digest, clone(invite));
        },
      };
      const result = await work(tx);
      state = draft;
      return result;
    };
    const result = chain.then(run, run);
    chain = result.then(() => undefined, () => undefined);
    return result;
  };
  return {
    async listActivePage(after, limit) {
      return [...state.tasks.values()]
        .filter((task) => task.status === 'active' && (!after || task.sharedTaskId > after))
        .sort((a, b) => a.sharedTaskId.localeCompare(b.sharedTaskId))
        .slice(0, limit)
        .map((task) => ({ sharedTaskId: task.sharedTaskId, ownerAccountId: task.ownerAccountId, hostDeviceId: task.hostDeviceId }));
    },
    async find(id) {
      const task = state.tasks.get(id);
      return task ? clone(task) : null;
    },
    async findInvitation(digest) {
      const invite = state.invitations.get(digest);
      return invite ? clone(invite) : null;
    },
    async listForActor(actor) {
      return [...state.tasks.values()]
        .filter((task) => task.ownerAccountId === actor.accountId
          || task.guests.some((guest) => guest.accountId === actor.accountId && guest.status === 'joined'))
        .map(clone);
    },
    transaction,
  };
}

test('S05 shared task read, collaborate, revoke and expire states change both ends', async (t) => {
  const clock = { value: 1_700_000_000_000 };
  const service = createSharedTaskService(memoryRepository(), () => clock.value);
  const owner = { accountId: 'owner-account', deviceId: 'owner-device' };
  const guest = { accountId: 'guest-account', deviceId: 'guest-device' };
  const outsider = { accountId: 'outsider-account', deviceId: 'outsider-device' };

  const task = await service.create(owner, 'session-default-private', 'Default private task');
  const taskId = task.sharedTaskId;

  await t.test('the task is private until the owner shares it', async () => {
    assert.deepEqual(await service.list(outsider), []);
    await assert.rejects(() => service.get(outsider, taskId), { code: 'NOT_FOUND' });
    assert.equal((await service.get(owner, taskId)).guests.length, 0);
  });

  let readInvite;
  let readMember;
  await t.test('read state grants reading but not collaboration', async () => {
    readInvite = await service.invite(owner, taskId, { permission: 'read', expiresInMs: 60_000 });
    assert.equal(readInvite.permission, 'read');
    assert.equal(readInvite.expiresAt, clock.value + 60_000);
    assert.equal((await service.get(owner, taskId)).guests.length, 0, 'creating a link does not join anyone');

    const joined = await service.join(guest, readInvite.invitation, 'Guest One');
    readMember = joined.memberId;
    assert.equal(joined.created, true);
    assert.equal(joined.permission, 'read');

    const ownerView = await service.get(owner, taskId);
    const guestView = await service.get(guest, taskId);
    assert.equal(ownerView.guests.length, 1);
    assert.equal(ownerView.guests[0].permission, 'read');
    assert.equal(guestView.status, 'active');
    assert.equal(guestView.guests.find((member) => member.accountId === guest.accountId).permission, 'read');
    assert.equal((await service.list(guest)).length, 1);
    assert.equal((await service.list(guest))[0].permission, 'read');
    assert.deepEqual(await service.list(outsider), []);

    for (const operation of ['history.read', 'events.subscribe', 'attachment.read', 'file.read']) {
      assert.equal(authorizeSharedTaskOperation(guestView, guest, task.sessionId, operation).allowed, true, operation);
    }
    for (const operation of ['file.write', 'input.send', 'attachment.upload', 'agent.stop', 'approval.resolve']) {
      assert.deepEqual(authorizeSharedTaskOperation(guestView, guest, task.sessionId, operation), {
        allowed: false, reason: 'read-only',
      }, operation);
    }
    assert.deepEqual(authorizeSharedTaskOperation(guestView, guest, task.sessionId, 'agent.configure'), {
      allowed: false, reason: 'owner-required',
    });
    assert.deepEqual(authorizeSharedTaskOperation(guestView, outsider, task.sessionId, 'history.read'), {
      allowed: false, reason: 'not-a-member',
    });
    assert.equal(authorizeSharedTaskOperation(guestView, owner, task.sessionId, 'file.write').allowed, true);
    assert.ok(await service.connectDevice(guest, taskId, readMember, owner.deviceId));
    assert.equal(await service.connectDevice(outsider, taskId, readMember, owner.deviceId), null);
  });

  await t.test('collaborate state adds messages and edits without owner management', async () => {
    const promoted = await service.setPermission(owner, taskId, readMember, 'collaborate');
    assert.deepEqual(promoted, { memberId: readMember, permission: 'collaborate' });
    const view = await service.get(guest, taskId);
    assert.equal(view.guests.find((member) => member.accountId === guest.accountId).permission, 'collaborate');
    assert.equal(authorizeSharedTaskOperation(view, guest, task.sessionId, 'input.send').allowed, true);
    assert.equal(authorizeSharedTaskOperation(view, guest, task.sessionId, 'file.write').allowed, true);
    assert.deepEqual(authorizeSharedTaskOperation(view, guest, task.sessionId, 'agent.configure'), {
      allowed: false, reason: 'owner-required',
    });
  });

  await t.test('an expired invitation cannot join and leaves no membership behind', async () => {
    const expiring = await service.invite(owner, taskId, { permission: 'read', expiresInMs: 1_000 });
    clock.value += 1_000;
    await assert.rejects(() => service.join(outsider, expiring.invitation, 'Late Guest'), {
      code: 'SHARED_TASK_INVITATION_EXPIRED',
    });
    assert.deepEqual(await service.list(outsider), []);
  });

  await t.test('the owner can revoke an unused link', async () => {
    const revocable = await service.invite(owner, taskId, 'read');
    assert.deepEqual(await service.revokeInvitation(owner, taskId, revocable.invitation), {
      sharedTaskId: taskId, revoked: true,
    });
    await assert.rejects(() => service.join(outsider, revocable.invitation, 'Revoked Guest'), { code: 'NOT_FOUND' });
    await assert.rejects(() => service.revokeInvitation(guest, taskId, revocable.invitation), { code: 'PERMISSION_DENIED' });
  });

  await t.test('revoking the guest immediately changes both ends and blocks the old invitation', async () => {
    assert.deepEqual(await service.depart(owner, taskId, readMember), { memberId: readMember, status: 'removed' });
    await assert.rejects(() => service.get(guest, taskId), { code: 'NOT_FOUND' });
    assert.deepEqual(await service.list(guest), []);
    assert.equal(await service.connectDevice(guest, taskId, readMember, owner.deviceId), null);
    assert.equal((await service.get(owner, taskId)).guests.length, 0);
    await assert.rejects(() => service.join(guest, readInvite.invitation, 'Guest One'), { code: 'PERMISSION_DENIED' });
  });

  await t.test('closing the share expires its invitation for both ends', async () => {
    const closing = await service.create(owner, 'session-explicit-close', 'Close task');
    const invite = await service.invite(owner, closing.sharedTaskId, 'collaborate');
    const joined = await service.join(guest, invite.invitation, 'Guest Close');
    assert.equal(joined.permission, 'collaborate');
    assert.equal((await service.get(owner, closing.sharedTaskId)).status, 'active');
    assert.deepEqual(await service.close(owner, closing.sharedTaskId), {
      sharedTaskId: closing.sharedTaskId, status: 'closed',
    });
    await assert.rejects(() => service.get(guest, closing.sharedTaskId), { code: 'NOT_FOUND' });
    assert.deepEqual(await service.list(guest), []);
    await assert.rejects(() => service.join(outsider, invite.invitation, 'Late Guest'), { code: 'NOT_FOUND' });
    assert.equal((await service.get(owner, closing.sharedTaskId)).status, 'closed');
  });

  await t.test('host offline expiry closes the share and invalidates its invitation', async () => {
    const offline = await service.create(owner, 'session-offline-close', 'Offline task');
    const invite = await service.invite(owner, offline.sharedTaskId, 'read');
    await service.join(guest, invite.invitation, 'Guest Offline');
    assert.deepEqual(await service.closeHostedByDevice(owner, async () => true, [offline.sharedTaskId]), [offline.sharedTaskId]);
    await assert.rejects(() => service.get(guest, offline.sharedTaskId), { code: 'NOT_FOUND' });
    assert.deepEqual(await service.list(guest), []);
    await assert.rejects(() => service.join(outsider, invite.invitation, 'Late Guest'), { code: 'NOT_FOUND' });
    assert.equal((await service.get(owner, offline.sharedTaskId)).status, 'closed');
  });
});
