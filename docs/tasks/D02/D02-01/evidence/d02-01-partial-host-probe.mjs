/* Partial, independent D02-01 Host-adapter probe for candidate bf8d9686.
 *
 * This is NOT the P0 acceptance: it drives the candidate's own
 * apps/host/src/selfhost-web-groups.mjs against a mock Chat Server with the
 * server's ownership/duplicate/MIME rules. It does not exercise real HTTP,
 * SQLite, the renderer, or Chromium. The module itself is stdlib-only and is
 * imported unchanged from the fixed worktree.
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { groupAction } from '../../../../../apps/host/src/selfhost-web-groups.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const root = fs.mkdtempSync(path.join(os.tmpdir(), 'd02-qa-import-'));
const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'd02-qa-profile-'));
const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=';
fs.writeFileSync(path.join(root, 'source.json'), JSON.stringify({
  name: 'B01 synthetic directory', externalId: 'b01-directory-partner',
  description: 'Synthetic directory used by the isolated B01 acceptance', avatarBase64: png,
}));
process.env.CINDY_SELFHOST_IMPORT_DIR = root;
process.env.CINDY_SELFHOST_PROFILE_DIR = profile;

const state = { actors: new Map(), next: 0 };
const uid = () => '00000000-0000-4000-8000-' + String(++state.next).padStart(12, '0');
const view = (a) => ({ id: a.id, kind: a.kind, name: a.name, externalId: a.external,
  avatar: a.avatar ?? null, avatarSource: null, homeDeviceId: null, disabled: a.disabled === true });
const owned = (account, id) => {
  const actor = state.actors.get(id);
  if (!actor || actor.owner !== account.id || actor.kind !== 'bot') {
    const error = new Error('ACTOR_NOT_OWNED'); error.code = 'ACTOR_NOT_OWNED'; throw error;
  }
  return actor;
};
const validAvatar = (value) => value === null
  || (typeof value === 'string'
      && /^(?:cindy:\/\/avatar\/(?:preset\/)?[a-zA-Z0-9_-]{1,64}|data:image\/(?:png|jpeg|webp);base64,[A-Za-z0-9+/=]+)$/.test(value)
      && (!value.startsWith('data:') || value.length <= 300000));
async function handle(account, p, method, body) {
  method = method || 'GET';
  if (p === '/v1/actors' && method === 'GET') {
    return [...state.actors.values()].filter((a) => a.owner === account.id).map(view);
  }
  if (p === '/v1/actors' && method === 'POST') {
    let actor = [...state.actors.values()].find((a) => a.owner === account.id && a.external === body.externalId);
    if (!actor) {
      actor = { id: uid(), owner: account.id, kind: 'bot', name: body.name,
        external: body.externalId, avatar: null, disabled: false };
      state.actors.set(actor.id, actor);
    }
    return view(actor);
  }
  let m = /^\/v1\/actors\/([^/]+)\/profile$/.exec(p);
  if (m && method === 'POST') {
    const actor = owned(account, m[1]);
    if (!validAvatar(body.avatar)) {
      const error = new Error('UNSUPPORTED_AVATAR'); error.code = 'UNSUPPORTED_AVATAR'; throw error;
    }
    actor.name = body.name; actor.avatar = body.avatar;
    return view(actor);
  }
  m = /^\/v1\/actors\/([^/]+)$/.exec(p);
  if (m && method === 'PATCH') {
    const actor = owned(account, m[1]);
    actor.disabled = body.disabled === true;
    return view(actor);
  }
  throw new Error('unexpected ' + method + ' ' + p);
}
const owner = { id: 'owner-1' };
const other = { id: 'owner-2' };
const callFor = (account) => (action, args) =>
  groupAction(action, args, account, (p, method, body) => handle(account, p, method, body));

const call = callFor(owner);
const created = await call('createPartner', [{ id: 'bot-1', name: 'B01 Partner',
  avatarImageBase64: png, capabilities: {} }]);
assert.equal(created.ok, true);
assert.equal(created.partner.name, 'B01 Partner');
assert.match(created.partner.avatar, /^data:image\/png;base64,/);
assert.equal(created.partner.status, 'active');
const id = created.partner.id;

const renamed = await call('updatePartner', [{ id, name: 'B01 Partner Renamed' }]);
assert.equal(renamed.partner.name, 'B01 Partner Renamed');
assert.equal(renamed.partner.avatar, created.partner.avatar);

const jpegBytes = Buffer.concat([Buffer.from([0xff, 0xd8, 0xff, 0xe0]), Buffer.alloc(20)]).toString('base64');
const avatar = await call('updatePartner', [{ id, avatarImageBase64: jpegBytes }]);
assert.match(avatar.partner.avatar, /^data:image\/jpeg;base64,/);

const archived = await call('updatePartner', [{ id, enabled: false }]);
assert.equal(archived.partner.status, 'archived');
assert.equal(archived.partner.enabled, false);
const restored = await call('updatePartner', [{ id, enabled: true }]);
assert.equal(restored.partner.status, 'active');
assert.equal(restored.partner.id, id);

const preset = await call('createPartner', [{ id: 'bot-2', name: 'Preset Partner',
  avatar: 'cindy://avatar/preset/dog' }]);
assert.equal(preset.ok, true);
assert.equal(preset.partner.avatar, 'cindy://avatar/preset/dog');

const sources = await call('companionImportSources', []);
assert.equal(sources.ok, true);
assert.equal(sources.sources.length, 1);
const preview = await call('companionImportPreview', [sources.sources[0].id]);
assert.equal(preview.preview.name, 'B01 synthetic directory');
const imported = await call('companionImportStart', [{ requestId: 'req-1', name: 'B01 synthetic directory' }]);
assert.equal(imported.ok, true);
assert.equal(imported.result.duplicate, false);
const importedAgain = await call('companionImportStart', [{ requestId: 'req-2', name: 'B01 synthetic directory' }]);
assert.equal(importedAgain.result.botId, imported.result.botId);
assert.equal(importedAgain.result.duplicate, true);
assert.equal((await call('companionImportStatus', ['req-1'])).result.botId, imported.result.botId);

const listed = await call('ownedBots', []);
assert.equal(listed.bots.filter((b) => b.actorId === id).length, 1);
assert.equal(listed.bots.find((b) => b.actorId === id).status, 'active');

const otherCall = callFor(other);
const otherListed = await otherCall('ownedBots', []);
assert.equal(otherListed.bots.filter((b) => b.actorId === id).length, 0);
const hijack = await otherCall('updatePartner', [{ id, name: 'Hijacked' }]);
assert.equal(hijack.ok, false);
assert.equal(hijack.errorCode, 'NOT_FOUND');

const out = {
  candidate: 'bf8d9686de575d5aacdab22b366040b83f6f317a',
  created: { id, name: created.partner.name, avatarPrefix: created.partner.avatar.slice(0, 30) },
  renamedAvatarPreserved: renamed.partner.avatar === created.partner.avatar,
  jpegSniffedAs: avatar.partner.avatar.slice(0, 23),
  archiveRestore: { archived: archived.partner.status, restored: restored.partner.status,
    sameId: restored.partner.id === id },
  presetAvatar: preset.partner.avatar,
  import: { sameActor: imported.result.botId === importedAgain.result.botId,
    duplicateFlag: importedAgain.result.duplicate, statusLookup: true },
  secondAccount: { listed: 0, update: hijack.errorCode },
  note: 'Partial Host-adapter probe against a mock Chat Server; no real HTTP/UI is claimed.',
};
fs.writeFileSync(path.join(here, 'd02-01-partial-host-probe.json'), JSON.stringify(out, null, 2) + '\n');
console.log(JSON.stringify(out, null, 2));
