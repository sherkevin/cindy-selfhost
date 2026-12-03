/**
 * Project identity for the original Web self-hosted workspace.
 *
 * A self-hosted group is the user-visible project. This store gives each visible
 * room one real Host-owned directory, persists the room/project identity across
 * Host restarts, and exposes the same project metadata snapshot the original
 * renderer's ProjectSettingsDialog already consumes. All files are per account
 * and stay under the Host profile on this machine.
 */
import fs from 'node:fs';
import path from 'node:path';
import { randomUUID } from 'node:crypto';

const SCHEMA = 1;
const COLORS = ['red', 'orange', 'yellow', 'green', 'blue', 'purple', 'gray', 'pink', 'coral', 'teal', 'indigo', 'white'];
const normalizeDirectory = (value) => {
  if (typeof value !== 'string') return '';
  const trimmed = value.trim().replace(/\\/g, '/');
  if (!trimmed.startsWith('/')) return '';
  return trimmed.replace(/\/+$/, '') || '/';
};
const projectKeyFor = (directory) => 'local:' + normalizeDirectory(directory);
const safeAccount = (accountId) => /^[0-9a-f-]{8,64}$/i.test(String(accountId ?? '')) ? accountId : 'account';
const slug = (name) => String(name || 'project').trim().toLowerCase()
  .replace(/[^\p{L}\p{N}]+/gu, '-').replace(/^-+|-+$/g, '').slice(0, 48) || 'project';

export function selfhostProjectRoot(profile) {
  const configured = process.env.CINDY_SELFHOST_PROJECT_ROOT;
  return configured && path.isAbsolute(configured)
    ? path.resolve(configured)
    : path.join(profile, 'original-web', 'projects');
}

function storePath(profile, accountId) {
  return path.join(profile, 'original-web', 'd07-projects-' + safeAccount(accountId) + '.json');
}

export function loadProjectStore(profile, accountId) {
  const file = storePath(profile, accountId);
  let value = null;
  try { value = JSON.parse(fs.readFileSync(file, 'utf8')); } catch { /* new account */ }
  if (!value || value.schema !== SCHEMA || !value.projects || typeof value.projects !== 'object') {
    value = { schema: SCHEMA, projects: {}, rooms: {} };
  }
  return { file, value };
}

function saveProjectStore(store) {
  fs.mkdirSync(path.dirname(store.file), { recursive: true, mode: 0o700 });
  const temporary = store.file + '.' + process.pid + '.' + randomUUID() + '.tmp';
  fs.writeFileSync(temporary, JSON.stringify(store.value, null, 2) + '\n', { mode: 0o600 });
  fs.renameSync(temporary, store.file);
}

function ensureDirectory(directory) {
  fs.mkdirSync(directory, { recursive: true, mode: 0o700 });
  const stat = fs.statSync(directory);
  if (!stat.isDirectory()) throw new Error('PROJECT_DIRECTORY_NOT_DIRECTORY');
  return directory;
}

function projectDirectories(project) {
  const rows = Array.isArray(project.directories) ? project.directories : [];
  return rows.length ? rows : [{ path: project.directory, access: 'write' }];
}

export function ensureRoomProject(store, roomId, roomName) {
  const existingKey = store.value.rooms[roomId];
  const existing = existingKey ? store.value.projects[existingKey] : null;
  const root = selfhostProjectRoot(process.env.CINDY_SELFHOST_PROFILE_DIR || process.cwd());
  if (existing) {
    if (!fs.existsSync(existing.directory)) ensureDirectory(existing.directory);
    if (!existing.alias && existing.name !== roomName) {
      existing.name = roomName;
      existing.updatedAt = new Date().toISOString();
      saveProjectStore(store);
    }
    return existing;
  }
  const directory = ensureDirectory(path.join(root, slug(roomName) + '-' + String(roomId).slice(0, 8)));
  const projectKey = projectKeyFor(directory);
  const now = new Date().toISOString();
  const project = {
    projectKey, roomId, directory, name: roomName || path.basename(directory),
    alias: '', icon: null, directories: [{ path: directory, access: 'write' }],
    createdAt: now, updatedAt: now,
  };
  store.value.projects[projectKey] = project;
  store.value.rooms[roomId] = projectKey;
  saveProjectStore(store);
  return project;
}

export function projectForRoom(store, roomId) {
  const key = store.value.rooms[roomId];
  return key ? store.value.projects[key] ?? null : null;
}

export function projectInfoSnapshot(store, accountId, ownerGeneration = 1) {
  const aliases = [];
  const icons = {};
  const directories = {};
  for (const project of Object.values(store.value.projects)) {
    if (!project || typeof project.projectKey !== 'string') continue;
    aliases.push({
      projectKey: project.projectKey,
      alias: project.alias || project.name || path.basename(project.directory),
    });
    if (typeof project.icon === 'string' && project.icon) icons[project.projectKey] = project.icon;
    directories[project.projectKey] = projectDirectories(project);
  }
  return {
    aliases,
    icons,
    settingsSupported: true,
    settingsVersion: 7,
    creationRoot: selfhostProjectRoot(process.env.CINDY_SELFHOST_PROFILE_DIR || process.cwd()),
    directories,
    platform: process.platform,
    ownerStamp: { dataOwnerId: accountId, ownerGeneration },
  };
}

export function listProjectAliases(store) {
  return Object.values(store.value.projects)
    .filter((project) => project && typeof project.projectKey === 'string')
    .map((project) => ({
      projectKey: project.projectKey,
      alias: project.alias || project.name || '',
      updatedAt: project.updatedAt || project.createdAt || new Date(0).toISOString(),
    }));
}

export function setProjectAlias(store, projectKey, alias) {
  const project = store.value.projects[projectKey];
  if (!project) throw new Error('PROJECT_NOT_FOUND');
  project.alias = typeof alias === 'string' ? alias.trim().slice(0, 200) : '';
  project.updatedAt = new Date().toISOString();
  saveProjectStore(store);
  return { projectKey, alias: project.alias || project.name, updatedAt: project.updatedAt };
}

export function deleteProjectAlias(store, projectKey) {
  const project = store.value.projects[projectKey];
  if (project) {
    project.alias = '';
    project.updatedAt = new Date().toISOString();
    saveProjectStore(store);
  }
  return { ok: true };
}

function validDirectories(rows) {
  if (!Array.isArray(rows) || rows.length > 10) throw new Error('INVALID_PROJECT_DIRECTORIES');
  const out = [];
  const seen = new Set();
  for (const row of rows) {
    const directory = normalizeDirectory(row?.path);
    if (!directory || (row.access !== 'read' && row.access !== 'write') || seen.has(directory))
      throw new Error('INVALID_PROJECT_DIRECTORIES');
    const stat = fs.statSync(directory, { throwIfNoEntry: false });
    if (!stat?.isDirectory()) throw new Error('PROJECT_DIRECTORY_MISSING');
    seen.add(directory);
    out.push({ path: directory, access: row.access });
  }
  return out;
}

export function updateProjectInfo(store, input, accountId) {
  if (!input || typeof input !== 'object' || typeof input.projectKey !== 'string')
    throw new Error('INVALID_PARAMS');
  const stamp = input.ownerStamp;
  if (stamp && stamp.dataOwnerId !== accountId) throw new Error('ACCOUNT_CHANGED');
  const project = store.value.projects[input.projectKey];
  if (!project) throw new Error('PROJECT_NOT_FOUND');
  const value = input.value && typeof input.value === 'object' ? input.value : {};
  if (value.name !== undefined) {
    if (typeof value.name !== 'string' || value.name.length > 200) throw new Error('INVALID_PARAMS');
    project.alias = value.name.trim();
  }
  if (value.icon !== undefined) {
    if (value.icon !== null && (typeof value.icon !== 'string' || value.icon.length > 4096))
      throw new Error('INVALID_PROJECT_ICON');
    project.icon = value.icon;
  }
  if (value.directories !== undefined) project.directories = validDirectories(value.directories);
  project.updatedAt = new Date().toISOString();
  saveProjectStore(store);
  return projectInfoSnapshot(store, accountId);
}

export function createProjectRecord(store, roomId, roomName, directory, value = {}) {
  const normalized = ensureDirectory(normalizeDirectory(directory));
  const projectKey = projectKeyFor(normalized);
  if (store.value.rooms[roomId]) return store.value.projects[store.value.rooms[roomId]];
  const now = new Date().toISOString();
  const project = {
    projectKey, roomId, directory: normalized, name: roomName || path.basename(normalized),
    alias: typeof value.name === 'string' ? value.name.trim() : '', icon: null,
    directories: [{ path: normalized, access: 'write' }], createdAt: now, updatedAt: now,
  };
  store.value.projects[projectKey] = project;
  store.value.rooms[roomId] = projectKey;
  if (value.icon !== undefined && (value.icon === null || typeof value.icon === 'string'))
    project.icon = value.icon;
  if (value.directories !== undefined) project.directories = validDirectories(value.directories);
  saveProjectStore(store);
  return project;
}

export { COLORS as PROJECT_TAG_COLORS, projectKeyFor };
