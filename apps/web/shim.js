/**
 * Browser shim for the renderer's `window.electronAPI`.
 *
 * The renderer is reused unchanged: this module publishes the same shape and
 * forwards the channels the host implements to the loopback HTTP API, using the
 * HttpOnly cookie obtained through explicit browser pairing. Unknown actions
 * reject with `HOST_CHANNEL_UNSUPPORTED`; optional reads retain fallback shapes
 * for renderer boot. Shared routes are defined by host-channel-contract.
 */

import { createHostChannelHandlers, unsupportedHostChannel } from '@cindy/maker-shared/host-channel-contract';
import { startHostEventStream } from '@cindy/maker-shared/host-event-stream';
import { TAPDB_EVENT_URL_BY_REGION } from '../desktop/src/shared/endpoints.ts';
import { observeSelfhostConnection } from './selfhost-connection.js';
import { installAnalyticsRegionGuard } from './analytics-region-guard.js';
import { installSelfhostRuntimeControl } from './selfhost-runtime-control.js';

(function installCindyHostShim() {
  // Polyfill Web Crypto randomUUID in insecure contexts (e.g. plain HTTP over LAN IP).
  // Modern browsers (Firefox, Chromium) gate crypto.randomUUID behind [SecureContext],
  // leaving it undefined when Cindy Host is accessed over LAN http://<ip>:<port>.
  if (typeof window !== 'undefined') {
    if (!window.crypto) {
      window.crypto = {};
    }
    if (typeof window.crypto.randomUUID !== 'function') {
      window.crypto.randomUUID = function() {
        if (typeof window.crypto.getRandomValues === 'function') {
          return '10000000-1000-4000-8000-100000000000'.replace(/[018]/g, function(c) {
            return (+c ^ (window.crypto.getRandomValues(new Uint8Array(1))[0] & (15 >> (+c / 4)))).toString(16);
          });
        }
        return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, function(c) {
          var r = (Math.random() * 16) | 0;
          var v = c === 'x' ? r : (r & 0x3) | 0x8;
          return v.toString(16);
        });
      };
    }
  }

  // Polyfill clipboard copy in insecure contexts where navigator.clipboard is unavailable.
  if (typeof navigator !== 'undefined') {
    try {
      if (!navigator.clipboard || typeof navigator.clipboard.writeText !== 'function') {
        const fallbackClipboard = {
          writeText: function(text) {
            return new Promise(function(resolve, reject) {
              try {
                var ta = document.createElement('textarea');
                ta.value = text;
                ta.style.position = 'fixed';
                ta.style.opacity = '0';
                document.body.appendChild(ta);
                ta.focus();
                ta.select();
                var ok = document.execCommand('copy');
                document.body.removeChild(ta);
                if (ok) resolve();
                else reject(new Error('copy_command_failed'));
              } catch (e) {
                reject(e);
              }
            });
          }
        };
        try {
          Object.defineProperty(navigator, 'clipboard', {
            value: fallbackClipboard,
            configurable: true,
            writable: true,
          });
        } catch {
          // If defineProperty fails on navigator, attach to fallback object
          navigator.clipboard = fallbackClipboard;
        }
      }
    } catch {}
  }

  const pending = new Map();

  /**
   * The Desktop's own settings, inlined when the host serves this page. They
   * come from the same files the Desktop main process reads, so the browser and
   * the client show one copy instead of two. Writes below go back to those same
   * files through the host, which is why this is a mirror and not a store.
   */
  const boot = window.__cindyBoot ?? {};
  // 甲-1: the prebuilt renderer's usage statistics leave only for the account's own region.
  installAnalyticsRegionGuard({
    target: window,
    eventUrlByRegion: TAPDB_EVENT_URL_BY_REGION,
    readRealm: () => window.__cindyBoot?.auth?.realm ?? null,
  });
  const settingsMirror = {
    appearance: boot.appearance ?? {},
    layout: boot.layout ?? null,
    analytics: boot.analytics ?? {},
    appShortcuts: boot.appShortcuts ?? { overrides: {}, platform: 'linux' },
    sidebar: null,
    voiceInput: boot.voiceInput ?? { settings: {}, history: [] },
  };
  const ownerStamp = () => ({
    dataOwnerId: boot.auth?.ownerId ?? null,
    ownerGeneration: boot.auth?.ownerGeneration ?? 1,
  });
  const blankSidebar = () => ({ pinnedOrder: [], hiddenProjectKeys: [], hiddenMainViewGhostIds: [] });
  const sidebarStorageKey = (ownerId = boot.auth?.ownerId ?? 'anon') =>
    'cindy-selfhost-sidebar:' + ownerId;
  function loadSidebarPinned(ownerId) {
    try {
      const saved = JSON.parse(localStorage.getItem(sidebarStorageKey(ownerId)) || 'null');
      return Array.isArray(saved?.pinnedOrder) ? saved.pinnedOrder.filter((id) => typeof id === 'string') : null;
    } catch { return null; }
  }
  let pairedSidebar = false;
  let hostPins = [];
  let hostSidebarSignature = null;
  let sidebarEpoch = 0;
  function resetSidebarForOwner(ownerId, hostSidebar) {
    sidebarEpoch++;
    hostPins = hostSidebar?.pinnedOrder ?? [];
    const localPins = boot.selfhostWeb && ownerId ? loadSidebarPinned(ownerId) : null;
    settingsMirror.sidebar = {
      ...blankSidebar(), ...hostSidebar,
      ...(localPins ? { pinnedOrder: localPins } : {}),
    };
  }
  resetSidebarForOwner(boot.auth?.ownerId, boot.sidebar);
  const pinnedOrder = () => Array.from(settingsMirror.sidebar.pinnedOrder ?? []);
  async function saveSidebar(next) {
    const epoch = sidebarEpoch;
    const onlyPinned = Object.keys(next).length === 1 && Object.hasOwn(next, 'pinnedOrder');
    if (boot.selfhostWeb && onlyPinned) {
      settingsMirror.sidebar = { ...settingsMirror.sidebar, ...next };
      try {
        localStorage.setItem(sidebarStorageKey(), JSON.stringify({ pinnedOrder: pinnedOrder() }));
      } catch {}
      return settingsMirror.sidebar;
    }
    // Only send the changed hidden list to the paired Host. Browser pins never
    // replace the owner's Host pins, even when the local order is explicitly empty.
    const saved = pairedSidebar
      ? await requestHost('/selfhost-web/rpc', { action: 'sidebarSet', args: [{ ownerId: boot.auth.ownerId, ...next }] })
      : await rpc('/settings/sidebar/set', {
        value: { ...settingsMirror.sidebar, ...next, ...(boot.selfhostWeb ? { pinnedOrder: hostPins } : {}) },
      });
    if (epoch !== sidebarEpoch) throw new Error('Sidebar account changed');
    settingsMirror.sidebar = {
      ...settingsMirror.sidebar, ...next, ...saved,
      ...(boot.selfhostWeb ? { pinnedOrder: pinnedOrder() } : {}),
    };
    if (pairedSidebar) {
      hostSidebarSignature = JSON.stringify(saved ?? null);
      try {
        localStorage.setItem('cindy-selfhost-sidebar-refresh:' + boot.auth.ownerId, String(Date.now()));
      } catch {}
    }
    return settingsMirror.sidebar;
  }
  function requireOwner() {
    if (!ownerStamp().dataOwnerId) throw new Error('sidebar settings require an active account');
  }

  /**
   * A typed Host error body as the desktop window receives it: `[CODE] message`, with `code` set, so
   * the renderer's shared decoders (ipcError.ts, the send-failure banner) read it the same way.
   * `{ error: 'CODE', message }` is a typed handler error (server.mjs); a start refused because a
   * Cindy desktop app running on its own uses this data answers `owner_runtime_unavailable` with a
   * reason (host-ipc-proxy.ts does the same for the window). Any other body stays as before.
   */
  function typedHostError(detail) {
    let body;
    try { body = JSON.parse(detail); } catch { return null; }
    if (!body || typeof body !== 'object') return null;
    const message = typeof body.message === 'string' ? body.message.trim() : '';
    if (body.error === 'owner_runtime_unavailable' && body.reason === 'HOST_PROFILE_IN_USE_BY_DESKTOP') {
      return Object.assign(new Error(`[PRECONDITION_FAILED] HOST_PROFILE_IN_USE_BY_DESKTOP_AT_START: ${message || 'a Cindy desktop app uses this data'}`),
        { code: 'PRECONDITION_FAILED' });
    }
    if (typeof body.error !== 'string' || !/^[A-Z][A-Z0-9_]*$/.test(body.error) || !message) return null;
    const prefix = `[${body.error}]`;
    return Object.assign(new Error(message.startsWith(prefix) ? message : `${prefix} ${message}`), { code: body.error });
  }

  async function requestHost(path, args, method = 'POST', signal) {
    const headers = { 'content-type': 'application/json' };
    const response = await fetch(path, {
      method,
      signal,
      headers,
      body: method === 'GET' ? undefined : JSON.stringify(args ?? null),
      credentials: 'same-origin',
    });
    if (!response.ok) {
      if (boot.selfhostWeb) {
        if (path === '/selfhost-web/rpc' && args?.action !== 'state' && [401, 403].includes(response.status)) {
          void eventConnection?.reconnect();
        }
      } else if (response.status === 401) {
        eventConnection?.authorizationRequired();
      }
      const detail = await response.text().catch(() => '');
      const typed = typedHostError(detail);
      if (typed) throw typed;
      throw Object.assign(new Error(detail || `host ${path} failed`), { code: `HTTP_${response.status}` });
    }
    const text = await response.text();
    return text ? JSON.parse(text) : null;
  }

  const rpc = (path, args) => requestHost(`/api${path}`, args);
  const hostChannels = createHostChannelHandlers(requestHost);

  /**
   * Frozen singletons for the channels the host answers with a constant.
   * Several renderer stores compare snapshots by identity; a fresh object per
   * read makes React re-render forever (#185).
   */
  const STATIC = Object.freeze({
    remoteDesktopState: Object.freeze({ enabled: false, active: null }),
    ghosts: Object.freeze({ ghosts: [] }),
    ghostRecommendations: Object.freeze({ items: [] }),
    layout: Object.freeze({ layout: null }),
    sidebarSettings: Object.freeze({
      dataOwnerId: null, ownerGeneration: 0,
      pinnedOrderIsAuthoritative: false,
      pinnedOrder: Object.freeze([]), hiddenProjectKeys: Object.freeze([]),
      hiddenMainViewGhostIds: Object.freeze([]),
    }),
    pluginRuns: Object.freeze({ runs: [] }),
    emptyList: Object.freeze([]),
    memorySettings: Object.freeze({ maker: true, claudeCode: true, codex: true, pi: true }),
    gitSafetyOff: Object.freeze({ mode: 'off' }),
    claimDenied: Object.freeze({ claimed: false }),
    emptyOverrides: Object.freeze({}),
    emptyRecord: Object.freeze({}),
    botGroupsEmpty: Object.freeze({ ok: true, groups: Object.freeze([]) }),
    deviceLinkState: Object.freeze({
      remoteControlEnabled: false, keepAwake: false, linkStatus: 'stopped',
      connectionIssue: null, standby: false,
      controlledBy: Object.freeze([]), revokedControllers: Object.freeze([]),
      disabledControlDeviceIds: Object.freeze([]), unresponsiveDeviceIds: Object.freeze([]),
    }),
    voiceNotReady: Object.freeze({
      ok: false, serviceMode: Object.freeze({}), provider: 'openai-realtime-whisper',
      providerModel: '', auth: 'api-key', settingsTab: 'api-keys', error: 'not_available_on_host',
    }),
    rightSidebarTabs: Object.freeze({ tabs: Object.freeze([]), activeTabId: null }),
    localThemes: Object.freeze({ success: true, themes: Object.freeze([]), diagnostics: Object.freeze([]) }),
    ghostsUnread: Object.freeze({ entries: Object.freeze([]) }),
    ghostRecentUsage: Object.freeze({ ids: Object.freeze([]) }),
    companionCloud: Object.freeze({ enabled: false, selfDeviceId: null, humanActorId: null, actors: Object.freeze([]), demotedBotIds: Object.freeze([]) }),
    pluginMarketSnapshot: Object.freeze({ items: Object.freeze([]), unavailableReason: null, customSourceNames: Object.freeze([]), unavailableCustomSourceNames: Object.freeze([]), organizationAccessError: null }),
    workdirPrefs: Object.freeze({ disabled: Object.freeze([]) }),
    localCliDetections: Object.freeze({ detections: Object.freeze([]) }),
    llamaCppStatus: Object.freeze({ installed: false, supported: false, running: false, models: Object.freeze([]) }),
    localModelStatus: Object.freeze({ runtime: 'ollama', kind: 'not-installed', appInstalled: false }),
    creditUsage: Object.freeze({
      available: '0',
      plan: Object.freeze({ remaining: '0', used: null, total: null }),
      purchased: Object.freeze({ remaining: '0', used: null, total: null }),
      promotional: Object.freeze({ remaining: '0', used: null, total: null }),
      promotionalGrants: Object.freeze([]),
      promotionalGrantsComplete: true,
      promotionalGrantConsistency: 'OBSERVED',
      ledgerUpdatedAt: null,
      scale: 9,
      observedAt: '2026-11-06T00:00:00.000Z',
    }),
    billingOrders: Object.freeze({ orders: Object.freeze([]), nextCursor: null }),
    billingSubscription: Object.freeze({ subscription: null }),
    billingCatalog: Object.freeze({ products: Object.freeze([]), plans: Object.freeze([]) }),
    billingBalance: Object.freeze({ available: '0' }),
    deviceLinkDevices: Object.freeze({ devices: Object.freeze([]) }),
    remoteSshHosts: Object.freeze({ hosts: Object.freeze([]) }),
    usageHistory: Object.freeze({
      generatedAt: Date.now(),
      todayKey: '2026-11-06',
      estimatesPending: false,
      days: Object.freeze([]),
      modelDaily: Object.freeze([]),
      models: Object.freeze([]),
      streak: Object.freeze({ current: 0, longest: 0 }),
      totals: Object.freeze({
        today: Object.freeze({ currency: 'CNY', amount: 0, text: '¥0.00' }),
        last30Days: Object.freeze({ currency: 'CNY', amount: 0, text: '¥0.00' }),
        last30DaysWithEstimatedValue: Object.freeze({ currency: 'CNY', amount: 0, text: '¥0.00' }),
        last30DaysEstimatedValue: Object.freeze({ currency: 'CNY', amount: 0, text: '¥0.00' }),
        todayTokens: 0,
        last30DaysTokens: 0,
      }),
      anomaly: Object.freeze({ isAnomalous: false, trailing7DayAvg: null }),
      devices: Object.freeze([]),
      taskDaily: Object.freeze([]),
      tasks: Object.freeze([]),
    }),
    mediaStorageStats: Object.freeze({
      success: true,
      blobs: Object.freeze({ totalCount: 0, totalBytes: 0, cacheCount: 0, cacheBytes: 0 }),
      legacy: Object.freeze({ bytes: 0, fileCount: 0 }),
      fixedCaches: Object.freeze({
        legacyImages: Object.freeze({ bytes: 0, fileCount: 0 }),
        chatAttachments: Object.freeze({ bytes: 0, fileCount: 0 }),
      }),
      deadDirs: Object.freeze([]),
    }),
    piKernelState: Object.freeze({
      currentVersion: null,
      restartRequired: false,
      official: Object.freeze({ release: null, checkedAt: null, error: false }),
      upstream: Object.freeze({ release: null, checkedAt: null, error: false }),
      operation: null,
    }),
    voiceModelSelection: Object.freeze({ serviceMode: null, asrProvider: null, refinerProvider: null, refinerModel: null }),
    appShortcuts: Object.freeze({ overrides: Object.freeze({}), platform: 'linux', globalFailures: Object.freeze([]) }),
  });

  function accountSwitcherSnapshot() {
    const user = window.__cindyBoot?.auth?.user;
    if (!user) return { accounts: [], mutationAllowed: false };
    return {
      accounts: [{
        accountKey: String(user.id ?? 'owner'),
        displayName: user.name ?? 'Cindy',
        email: user.email ?? null,
        avatarUrl: user.avatar ?? null,
        kind: user.membershipKind === 'org' ? 'org' : 'personal',
        orgName: user.orgName ?? null,
        orgLogoUrl: user.orgLogoUrl ?? null,
        isCurrent: true,
      }],
      mutationAllowed: false,
    };
  }

  // Browser Files have no privileged host path; a synthetic path keeps the
  // original composer's attachment flow and maps back to the File's bytes.
  const attachmentFiles = new Map();
  const attachmentPaths = new WeakMap();
  let attachmentSequence = 0;
  function attachmentPathOf(file) {
    if (!file || typeof file.arrayBuffer !== 'function') return '';
    let found = attachmentPaths.get(file);
    if (!found) {
      attachmentSequence += 1;
      found = 'browser-file:' + attachmentSequence;
      attachmentPaths.set(file, found);
      attachmentFiles.set(found, file);
    }
    return found;
  }
  async function attachmentBase64(file) {
    const bytes = new Uint8Array(await file.arrayBuffer());
    let binary = '';
    for (let index = 0; index < bytes.length; index += 0x8000) {
      binary += String.fromCharCode(...bytes.subarray(index, index + 0x8000));
    }
    return btoa(binary);
  }
  function attachmentFile(path) {
    if (typeof path !== 'string') return null;
    return attachmentFiles.get(path) || null;
  }
  async function attachmentBlob(path) {
    const file = attachmentFile(path);
    if (file) return file;
    if (typeof path === 'string' && (path.startsWith('/selfhost-web/media/') || /^https?:/i.test(path))) {
      const response = await fetch(path, { credentials: 'same-origin' });
      if (!response.ok) throw new Error('HTTP_' + response.status);
      return await response.blob();
    }
    return null;
  }

  function subscribeEvent(channel, args) {
    const callback = args?.[0];
    if (typeof callback !== 'function') return () => {};
    const set = listeners.get(channel) ?? new Set();
    set.add(callback); listeners.set(channel, set);
    return () => { set.delete(callback); if (!set.size) listeners.delete(channel); };
  }

  // Channel table: electronAPI paths the host actually implements.
  const routes = {
    'getFilePath': (args) => attachmentPathOf(args?.[0]),
    // The original sessionsStore subscribes to the preload's sessionsPush event
    // namespace; expose that event surface to the browser.
    'localDb.sessionsPush.onPatched': (args) => subscribeEvent('localDb.sessionsPush.onPatched', args),
    'localDb.sessionsPush.onCreated': (args) => subscribeEvent('localDb.sessionsPush.onCreated', args),
    'peekFileHeader': async (args) => {
      const { filePath, bytes } = args?.[0] || {};
      const file = attachmentFile(filePath);
      if (!file) return { success: false, actualBytes: 0 };
      const slice = file.slice(0, Number.isInteger(bytes) ? bytes : 64 * 1024);
      return { success: true, actualBytes: slice.size, data: await attachmentBase64(slice) };
    },
    'readFileForAttachment': async (args) => {
      const { filePath, encoding } = args?.[0] || {};
      try {
        const file = attachmentFile(filePath);
        if (file) {
          if (encoding === 'base64') return { success: true, data: await attachmentBase64(file) };
          return { success: true, data: await file.text() };
        }
        if (typeof filePath === 'string' && /^(\/selfhost-web\/media\/|https?:)/i.test(filePath)) {
          const response = await fetch(filePath, { credentials: 'same-origin' });
          if (!response.ok) return { success: false, error: 'HTTP_' + response.status };
          if (encoding === 'base64') {
            const blob = await response.blob();
            const data = await attachmentBase64(blob);
            return { success: true, data };
          }
          return { success: true, data: await response.text() };
        }
        return { success: false, error: 'not_found' };
      } catch (error) {
        return { success: false, error: String(error?.message || error) };
      }
    },
    'readTextFilePreview': async (args) => {
      const { filePath } = args?.[0] || {};
      try {
        const file = attachmentFile(filePath);
        if (file) return { success: true, data: await file.text(), size: file.size };
        if (typeof filePath === 'string' && /^(\/selfhost-web\/media\/|https?:)/i.test(filePath)) {
          const response = await fetch(filePath, { credentials: 'same-origin' });
          if (!response.ok) return { success: false, reason: 'read_failed', size: 0 };
          const text = await response.text();
          return { success: true, data: text, size: text.length };
        }
        return { success: false, reason: 'not_found', size: 0 };
      } catch {
        return { success: false, reason: 'read_failed', size: 0 };
      }
    },
    'cacheImageFromPath': async (args) => {
      const { sourcePath } = args?.[0] || {};
      const file = attachmentFile(sourcePath);
      if (!file) throw new Error('not_found');
      return { url: 'data:' + (file.type || 'image/png') + ';base64,' + await attachmentBase64(file) };
    },
    'cacheImageFromBuffer': async (args) => {
      const { buffer, mimeType } = args?.[0] || {};
      const blob = new Blob([buffer], { type: mimeType || 'image/png' });
      return { url: 'data:' + (mimeType || 'image/png') + ';base64,' + await attachmentBase64(blob) };
    },
    'stageChatAttachment': async (args) => {
      const { sourcePath } = args?.[0] || {};
      return attachmentFile(sourcePath)
        ? { success: true, path: sourcePath }
        : { success: false, code: 'not_found' };
    },
    'cleanupStagedChatAttachments': () => undefined,
    'cleanupCachedImages': () => undefined,
    'saveChatAttachmentAs': async (args) => {
      const { sourcePath, suggestedName } = args?.[0] || {};
      try {
        const blob = await attachmentBlob(sourcePath);
        if (!blob) return { status: 'error', code: 'not_found' };
        const href = URL.createObjectURL(blob);
        const anchor = document.createElement('a');
        anchor.href = href;
        anchor.download = String(suggestedName || 'attachment');
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
        setTimeout(() => URL.revokeObjectURL(href), 30000);
        return { status: 'saved', savedPath: anchor.download };
      } catch (error) {
        return { status: 'error', code: String(error?.message || 'copy_failed') };
      }
    },
    'openPath': async (args) => {
      const target = args?.[0];
      if (typeof target !== 'string') return;
      if (target.startsWith('/selfhost-web/media/') || /^https?:/i.test(target)) {
        window.open(target, '_blank', 'noopener,noreferrer');
        return;
      }
      const file = attachmentFile(target);
      if (file) window.open(URL.createObjectURL(file), '_blank', 'noopener,noreferrer');
    },
    'showItemInFolder': () => undefined,
    'maker.openSessionInNewWindow': ([sessionId, deviceId]) => {
      if (typeof sessionId !== 'string' || !sessionId || deviceId) {
        return unsupported('maker.openSessionInNewWindow');
      }
      const url = new URL(location.href);
      url.hash = `/cc-agent/${encodeURIComponent(sessionId)}`;
      window.open(url.href, '_blank', 'noopener,noreferrer');
    },
    ...hostChannels,
    'hostConnection.retry': () => eventConnection?.reconnect(),
    // Host-side telemetry sink: the browser already logs to its console.
    'logToMain': (args) => {
      const [, scope, message] = args ?? [];
      window.__cindyErrors?.push(`${scope}: ${String(message).slice(0, 400)}`);
      return undefined;
    },
    // Startup diagnostics are telemetry: the preload sends them and ignores the
    // result, so the browser must not answer with a rejected promise.
    'reportStartupGateStall': () => undefined,
    // Boot-time snapshot; the host has no microphone permission surface.
    // Voice settings/history come from owners/<key>/voice-input-data.v1.json.
    'voiceInput.getDataSnapshot': () => settingsMirror.voiceInput,
    // Renderer boot gates: answer with the host defaults instead of stalling.
    'maker.send': async (args) => {
      const [sessionId, message, createOpts] = args ?? [];
      const prompt = typeof message === 'string' ? message : (message?.content ?? '');
      const body = {
        prompt: typeof prompt === 'string' ? prompt : JSON.stringify(prompt),
        sessionId: typeof sessionId === 'string' ? sessionId : undefined,
        workDir: createOpts?.workingDir,
        model: createOpts?.model,
        agentKind: createOpts?.agentKind ?? 'claude-code',
      };
      const headers = { 'content-type': 'application/json' };
        const response = await fetch('/chat', {
        method: 'POST',
        headers,
        body: JSON.stringify(body),
        credentials: 'same-origin',
      });
      if (!response.ok || !response.body) return { accepted: false, reason: `HTTP_${response.status}` };
      void (async () => {
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          let index;
          while ((index = buffer.indexOf('\n\n')) !== -1) {
            const chunk = buffer.slice(0, index);
            buffer = buffer.slice(index + 2);
            const line = chunk.split('\n').find((l) => l.startsWith('data: '));
            if (!line) continue;
            const payload = line.slice(6);
            if (payload === '{}') continue;
            try { emit('maker.onEvent', JSON.parse(payload)); } catch { /* ignore partial */ }
          }
        }
      })();
      return { accepted: true };
    },
    // The host has no provider-sharing service: report "not ready" in the real
    // shapes instead of fabricating shares.
    'providerShare.command': (args) => {
      const action = args?.[0]?.action ?? '';
      switch (action) {
        case 'owned':
          return { ready: false, shares: [] };
        case 'received':
          return [];
        case 'shared-provider-ids':
          return { ready: false, providerIds: [] };
        case 'get-run-limits':
          return { limits: null, ready: false };
        default: {
          const error = new Error(`provider sharing is not available on cindy-host yet (${action})`);
          error.code = 'HOST_CHANNEL_UNSUPPORTED';
          return Promise.reject(error);
        }
      }
    },
    'maker.getCapabilities': (args) => {
      // Store consumers compare the descriptor by identity; a fresh object on
      // every read can keep a subscribing component re-rendering forever.
      const key = String(args?.[0] ?? '');
      capabilitiesCache ??= new Map();
      if (!capabilitiesCache.has(key)) {
        capabilitiesCache.set(
          key,
          hostChannels['maker.getCapabilities']([key]).catch(error => {
            capabilitiesCache.delete(key);
            throw error;
          }),
        );
      }
      return capabilitiesCache.get(key);
    },
    'maker.input.getProjection': (args) => {
      if (window.__noProjection === true) return Promise.reject(new Error('projection disabled for diagnosis'));
      return hostChannels['maker.input.getProjection'](args);
    },
    'maker.input.enqueue': (args) => {
      ensureEventStream();
      return hostChannels['maker.input.enqueue'](args);
    },
    'maker.input.updateContent': (args) => rpc('/input/update-content', { sessionId: args?.[0], clientId: args?.[1], item: args?.[2] }),
    'maker.input.updateText': (args) => rpc('/input/update-text', { sessionId: args?.[0], clientId: args?.[1], newText: args?.[2] }),
    'maker.input.move': (args) => rpc('/input/move', { sessionId: args?.[0], clientId: args?.[1], targetIndex: args?.[2] }),
    'maker.input.setExpanded': (args) => rpc('/input/set-expanded', { sessionId: args?.[0], expanded: args?.[1] }),
    'maker.input.setInteractionLock': (args) => rpc('/input/set-interaction-lock', { sessionId: args?.[0], lockId: args?.[1], locked: args?.[2] }),
    'maker.input.setEditLock': (args) => rpc('/input/set-edit-lock', { sessionId: args?.[0], clientId: args?.[1], locked: args?.[2] }),
    'maker.input.clearSession': (args) => rpc('/input/clear-session', { sessionId: args?.[0] }),
    // The desktop's set-permission-mode and set-plan-mode, with their IPC arguments (the Host runs the
    // shared bodies: argument checks, the task's permission queue, rollback, grant revocation).
    'maker.setPermissionMode': (args) => rpc('/sessions/set-permission-mode', { sessionId: args?.[0], mode: args?.[1] }),
    // The desktop's set-model with its own arguments; the answer is the Host's (a user's pick is an
    // intent until the next send: { deferred: true, pendingUntilSend: true }).
    'maker.setModel': (args) => {
      const [sessionId, model, providerId, revision, selection] = args ?? [];
      if (!sessionId) return Promise.resolve({ deferred: false });
      return rpc('/sessions/set-model', { sessionId, model, providerId, revision, selection });
    },
    'maker.switchSessionAgent': async (args) => {
      const [sessionId, targetAgentKind, model, providerId, effort, fastMode, options, thinking] = args ?? [];
      if (!sessionId || !model) {
        return { switched: false, agentKind: targetAgentKind, model, engineReady: true };
      }
      // The desktop IPC's arguments, including its options (agentDeviceId, confirmedContextWindow) and
      // the thinking choice.
      return rpc('/sessions/switch-agent', {
        sessionId,
        targetAgentKind,
        model,
        providerId: providerId ?? null,
        effort,
        fastMode,
        options,
        thinking,
      });
    },
    // The desktop's set-effort and set-fast-mode, with their IPC arguments (the Host runs the shared
    // handler bodies: a live change, or a change staged into a pending pick).
    'maker.setEffort': (args) => rpc('/sessions/set-effort', { sessionId: args?.[0], effort: args?.[1] }),
    'maker.setFastMode': (args) => rpc('/sessions/set-fast-mode', { sessionId: args?.[0], fastMode: args?.[1] }),
    'maker.setPlanMode': (args) => rpc('/sessions/set-plan-mode', { sessionId: args?.[0], enabled: args?.[1] }),
    'maker.setThinkingEnabled': (args) => rpc('/sessions/set-thinking-enabled', { sessionId: args?.[0], enabled: args?.[1] }),
    'maker.listDesktopCommands': () => ({ success: true, commands: STATIC.emptyList }),
    'maker.claimLegacyModelVisibilityOwner': () => ({
      ...ownerStamp(),
      canWriteOwnerScoped: Boolean(window.__cindyBoot?.auth?.ownerId),
      claimed: false,
      claimedByOtherOwner: false,
      canInitialize: false,
      profileOrigin: 'existing',
    }),
    'maker.syncModelVisibility': () => undefined,
    'ghosts.listPickerModels': () => STATIC.emptyList,
    'maker.memoryGetSettings': () => STATIC.memorySettings,
    'maker.memoryGetSettingsState': () => ({ ...STATIC.memorySettings, isCustomized: false, customizedKeys: [], defaults: STATIC.memorySettings }),
    'maker.memoryGet': () => ({ enabled: true, source: 'host-runtime' }),
    'maker.memorySet': () => unsupported('maker.memorySet'),
    'maker.memoryReset': () => unsupported('maker.memoryReset'),
    'maker.makerMemorySetEnabled': () => unsupported('maker.makerMemorySetEnabled'),
    'maker.makerMemoryReset': () => unsupported('maker.makerMemoryReset'),
    'maker.memoryPreserveLegacyMakerDisabled': () => STATIC.memorySettings,
    'voiceInput.getReadinessCached': () => STATIC.voiceNotReady,
    'voiceInput.getMicrophonePermissionCached': () => ({ granted: false, state: 'unsupported' }),
    'voiceInput.getSystemPermissionsCached': () => ({ microphone: 'unsupported' }),
    'voiceInput.getReadiness': () => STATIC.voiceNotReady,
    'voiceInput.getHistory': () => STATIC.emptyList,
    'voiceInput.getHistoryForRefinement': () => STATIC.emptyList,
    'voiceInput.getModelSelection': () => STATIC.voiceModelSelection,
    'voiceInput.onDataChanged': () => () => {},
    'accessibilitySupport.getSync': () => false,
    'ghosts.unreadSync': () => STATIC.ghostsUnread,
    'ghosts.recentUsageSync': () => STATIC.ghostRecentUsage,
    'ghosts.noteSessionFocused': () => undefined,
    'ghosts.markUsed': () => undefined,
    'voiceInput.cancel': () => undefined,
    'rightSidebarWindow.setContext': () => undefined,
    'notificationSetDesktopEnabled': () => undefined,
    'takePendingDeepLink': () => null,
    'safeStorageRead': () => null,
    'providerGroup.command': (args) => {
      const action = args?.[0]?.action ?? '';
      if (action === 'list') return STATIC.emptyRecord;
      if (action === 'candidates') return STATIC.emptyList;
      if (action === 'session-group') return null;
      const error = new Error(`provider groups are not available on cindy-host yet (${action})`);
      error.code = 'HOST_CHANNEL_UNSUPPORTED';
      return Promise.reject(error);
    },
    'maker.listBotGroups': () => STATIC.botGroupsEmpty,
    'maker.botGroupOutbox': () => STATIC.emptyList,
    'maker.schedule.listSidebarIndexRuns': () => STATIC.emptyList,
    'deviceLink.getState': () => STATIC.deviceLinkState,
    'deviceLink.listDevices': () => STATIC.deviceLinkDevices,
    'deviceLink.mirrorCache.getSessionList': () => STATIC.emptyList,
    'deviceLink.mirrorCache.putSessionList': () => undefined,
    'localDb.sessions.setPinnedCardSummaries': () => undefined,
    'localDb.bots.workbench.followScopes': () => STATIC.emptyList,
    'sharedTask.account': () => STATIC.emptyList,
    'sharedTask.host': () => null,
    'companionImport.sources': () => STATIC.emptyList,
    'companionImport.start': () => unsupported('companionImport.start'),
    'localDb.sessionImport.scan': () => ({
      candidates: STATIC.emptyList,
      hiddenCounts: { cindy: 0, temp: 0, internal: 0, imported: 0 },
      sources: STATIC.emptyList,
      sourceErrors: STATIC.emptyList,
      scannedAt: Date.now(),
    }),
    'localDb.sessionImport.start': () => unsupported('localDb.sessionImport.start'),
    'localDb.sessionImport.status': () => null,
    'localDb.sessionImport.cancel': () => null,
    'localDb.sessionImport.relocate': () => null,
    'maker.gitSafetyGet': () => STATIC.gitSafetyOff,
    'maker.gitSafetySet': () => unsupported('maker.gitSafetySet'),
    // The host already opened and migrated the owner database before serving.
    'localDb.ensureReady': () => ({ ready: true }),
    // A Host started with the scoped local-mode flag owns an account-free local
    // session; the normal original login page may enter it without a cloud login.
    'authEnterLocal': async () => {
      if (window.__cindyBoot?.localMode !== true) return unsupported('authEnterLocal');
      const response = await fetch('/api/auth/local', { method: 'POST', credentials: 'same-origin' });
      if (!response.ok) throw new Error('LOCAL_MODE_FAILED_' + response.status);
      const state = await response.json();
      if (!state.canEnterApp || !state.authenticated || state.mode !== 'local' || !state.dataOwnerId
          || !Number.isInteger(state.ownerGeneration)) throw new Error('LOCAL_MODE_UNAVAILABLE');
      // A click can complete before the event stream has subscribed.
      if (boot.auth?.ownerId !== state.dataOwnerId || boot.auth?.ownerGeneration !== state.ownerGeneration) {
        emit('onAuthStateChange', rememberHostAuth(state));
      }
      return state;
    },
    'authExitLocal': () => routes['authInitialize'](),
    'authGetLoginState': () => ({ success: true, state: { step: 'entry' } }),
    'authInitialize': async () => {
      const state = await hostChannels['auth.getState']();
      return boot.localMode ? rememberHostAuth(state) : state;
    },
    'authRefresh': () => hostChannels['auth.refresh'](),
    // The original first-run guide asks the Host shell for its one-time decision.
    // Local mode has no account data to migrate and no cloud-only balance step.
    'setupMigration.state': () => ({ lastRun: null, suggestionDismissed: false }),
    'setupMigration.host.onRequest': () => () => {},
    'setupMigration.host.reply': () => undefined,
    'setupMigration.host.ready': () => undefined,
    'setupMigration.firstRunGuide': () => ({ show: true, migration: false, legacyMigrated: false }),
    'setupMigration.dismiss': () => ({ ok: true }),
    'checkEnvironment': () => {
      const harness = window.__cindyBoot?.harness ?? {};
      const entry = (ready) => (ready ? { status: 'passed' } : { status: 'failed', error: 'Install Claude Code or another supported engine, then restart Cindy.' });
      // Local mode still reports the real bundled harness; the first-run guide
      // gives an actionable missing-engine message instead of inventing one.
      // A Host release may bundle only some agents (build --harnesses); any ready one is enough.
      const allPassed = Boolean(harness['claude-code'] || harness.codex || harness.pi);
      return {
        claudeCode: entry(harness['claude-code']),
        codex: entry(harness.codex),
        pi: harness.pi ? { status: 'passed' } : { status: 'skipped' },
        ripgrep: harness.ripgrep ? { status: 'passed' } : { status: 'skipped' },
        allPassed,
        platform: window.__cindyBoot?.platform ?? navigator.platform,
      };
    },
    'localThemes.listSync': () => STATIC.localThemes,
    'authHasPersistedSessionHintSync': () => Boolean(boot.auth?.user),
    // Appearance comes from <dataDir>/appearance-settings.json, the Desktop's file.
    'appearanceSettings.getSync': () => settingsMirror.appearance,
    'appearanceSettings.get': () => Promise.resolve({ value: settingsMirror.appearance, overrides: {} }),
    'appearanceSettings.setPatch': async (args) => {
      settingsMirror.appearance = await hostChannels['appearanceSettings.setPatch'](args);
      emit('appearanceSettings.onChanged', settingsMirror.appearance);
      return settingsMirror.appearance;
    },
    'appearanceSettings.reset': async () => {
      settingsMirror.appearance = await hostChannels['appearanceSettings.reset']();
      emit('appearanceSettings.onChanged', settingsMirror.appearance);
      return settingsMirror.appearance;
    },
    // Consent + opt-out live in <dataDir>/analytics-settings.json.
    'getAnalyticsSettings': () => ({
      ...settingsMirror.analytics,
      allowed:
        settingsMirror.analytics?.privacyConsentAccepted === true &&
        settingsMirror.analytics?.analyticsEnabled === true,
      analyticsEnabledCustomized: false,
    }),
    'voiceInput.setGlobalShortcut': () => ({ ok: false }),
    'worktreeListAll': () => STATIC.emptyList,
    'localDb.bots.list': () => STATIC.emptyList,
    'localDb.bots.getModelChainSettings': () => ({ chain: [] }),
    'maker.silentEncryptedRetryGet': () => ({ enabled: true }),
    'maker.chatEmbeddingGet': () => ({ enabled: false }),
    'maker.lspModeGet': () => ({ enabled: false }),
    'rsbBrowserBridge.snapshot': () => ({ tabs: [], activeTabId: null }),
    'localDb.maintenance.getStartupProgress': () => null,
    'legacyMigration.getState': () => ({ status: 'none' }),
    'getUpdateStatus': () => ({ status: 'idle' }),
    'checkAppUpdate': () => ({ hasUpdate: false }),
    'modelFavoritesHost.ready': () => undefined,
    'modelFavoritesHost.changed': () => () => {},
    'gitContext.listAllPrRefs': () => [],
    'gitContext.getForSession': () => ({ workdir: null, head: null, source: null }),
    'gitContext.listPrRefs': () => [],
    'gitContext.findLinkedWorktree': () => null,
    'gitContext.watch': () => undefined,
    'gitContext.unwatch': () => undefined,
    'gitContext.onChanged': () => () => {},
    // Layout tree comes from <dataDir>/layout.v1.json.
    'layout.getStateSync': () => ({ layout: settingsMirror.layout }),
    'layout.set': async (args) => {
      const { layout } = await hostChannels['layout.set'](args);
      settingsMirror.layout = layout;
      emit('layout.onChanged', { layout });
      return { layout, persisted: true };
    },
    'layout.reset': async () => {
      const { layout } = await hostChannels['layout.reset']();
      settingsMirror.layout = layout;
      emit('layout.onChanged', { layout });
      return { layout, persisted: true };
    },
    // Preloaded at boot (sync channel): the desktop answers this from memory too.
    'ghosts.listSync': () => ({ ghosts: ghostsCache ?? [] }),
    'ghosts.recommendationsSync': () => STATIC.ghostRecommendations,
    // Sidebar identity state comes from owners/<key>/sidebar-settings.json.
    'sidebarSettings.loadSnapshot': () => ({
      ...ownerStamp(),
      pinnedOrderIsAuthoritative: true,
      pinnedOrder: pinnedOrder(),
      hiddenProjectKeys: Array.from(settingsMirror.sidebar.hiddenProjectKeys ?? []),
      hiddenMainViewGhostIds: Array.from(settingsMirror.sidebar.hiddenMainViewGhostIds ?? []),
    }),
    'sidebarSettings.mutatePinnedOrder': async (args) => {
      requireOwner();
      const mutation = args?.[0] ?? {};
      let next = pinnedOrder();
      if (mutation.kind === 'reorder' || mutation.kind === 'migrate-legacy') {
        next = Array.from(mutation.order ?? []).filter((entry) => typeof entry === 'string');
      } else if (mutation.kind === 'promote' && typeof mutation.entryId === 'string') {
        next = [mutation.entryId, ...next.filter((entry) => entry !== mutation.entryId)];
      } else if (mutation.kind === 'remove' && typeof mutation.entryId === 'string') {
        next = next.filter((entry) => entry !== mutation.entryId);
      }
      const saved = await saveSidebar({ pinnedOrder: next });
      const order = Array.from(saved.pinnedOrder ?? []);
      emit('sidebarSettings.onPinnedOrderChanged', order, ownerStamp());
      return order;
    },
    'sidebarSettings.setProjectHidden': async (args) => {
      requireOwner();
      const projectKey = typeof args?.[0] === 'string' ? args[0] : '';
      const hidden = args?.[1] === true;
      if (!projectKey) return false;
      const current = Array.from(settingsMirror.sidebar.hiddenProjectKeys ?? []);
      const next = hidden
        ? [...current.filter((key) => key !== projectKey), projectKey]
        : current.filter((key) => key !== projectKey);
      const saved = await saveSidebar({ hiddenProjectKeys: next });
      emit('sidebarSettings.onHiddenProjectKeysChanged', Array.from(saved.hiddenProjectKeys ?? []), ownerStamp());
      return hidden;
    },
    'sidebarSettings.setMainViewHidden': async (args) => {
      requireOwner();
      const ghostId = typeof args?.[0] === 'string' ? args[0] : '';
      const hidden = args?.[1] === true;
      if (!ghostId) return Array.from(settingsMirror.sidebar.hiddenMainViewGhostIds ?? []);
      const current = Array.from(settingsMirror.sidebar.hiddenMainViewGhostIds ?? []);
      const next = hidden
        ? [...current.filter((id) => id !== ghostId), ghostId]
        : current.filter((id) => id !== ghostId);
      const saved = await saveSidebar({ hiddenMainViewGhostIds: next });
      const ids = Array.from(saved.hiddenMainViewGhostIds ?? []);
      emit('sidebarSettings.onHiddenMainViewGhostIdsChanged', ids, ownerStamp());
      return ids;
    },
    // Application shortcut overrides come from <dataDir>/app-shortcuts.v1.json.
    'appShortcuts.getState': () => settingsMirror.appShortcuts,
    'appShortcuts.setOverride': async (args) => {
      const id = String(args?.[0] ?? '');
      const combo = args?.[1] ?? null;
      const overrides = { ...(settingsMirror.appShortcuts.overrides ?? {}) };
      if (id) overrides[id] = combo;
      settingsMirror.appShortcuts = await rpc('/settings/shortcuts/set', { overrides });
      emit('appShortcuts.onChanged', settingsMirror.appShortcuts);
      return { overrides: settingsMirror.appShortcuts.overrides ?? {} };
    },
    'appShortcuts.clearOverride': async (args) => {
      const id = String(args?.[0] ?? '');
      const overrides = { ...(settingsMirror.appShortcuts.overrides ?? {}) };
      delete overrides[id];
      settingsMirror.appShortcuts = await rpc('/settings/shortcuts/set', { overrides });
      emit('appShortcuts.onChanged', settingsMirror.appShortcuts);
      return { overrides: settingsMirror.appShortcuts.overrides ?? {} };
    },
    'appShortcuts.resetAll': async () => {
      settingsMirror.appShortcuts = await rpc('/settings/shortcuts/set', { overrides: {} });
      emit('appShortcuts.onChanged', settingsMirror.appShortcuts);
      return { overrides: {} };
    },
    'sidebarSettings.claimLegacyRendererOwner': () => STATIC.claimDenied,
    'setUpdateRelaunchTheme': () => undefined,
    'theme.applyVibrancy': () => undefined,
    'syncWorkerCreationPrefs': () => undefined,
    'syncDesktopCcPrefs': () => undefined,
    'syncNewMakerDraft': () => undefined,
    'syncProviderModelMemory': () => undefined,
    'setClassicalReplyStyle': () => undefined,
    'setApplicationMenuLocale': () => undefined,
    'localDb.sessions.delete': (args) => rpc('/sessions/delete', { sessionId: args?.[0] }),
    'localDb.sessions.messages': async (args) => rpc('/sessions/messages', args),
    'localDb.rightSidebarTabs.list': () => STATIC.rightSidebarTabs,
    'localDb.messages.workDetails': (args) => rpc('/messages/work-details', { sessionId: args?.[0], ref: args?.[1], after: args?.[2]?.after ?? null }),
    'voiceConversation.publishCallStatus': () => undefined,
    'voiceConversation.callStatus': () => null,
    'voiceInput.prewarm': () => undefined,
    'voiceInput.consumeShortcutRecoveryFailure': () => ({ failed: false }),
    'maker.schedule.list': () => STATIC.emptyList,
    'maker.schedule.getRuntimeState': () => ({ state: 'idle', activeRunCount: 0 }),
    'maker.browser.status': () => ({ running: false, available: false }),
    'browserBackend.getState': () => ({ mode: 'none', backend: 'none' }),
    'browserBackend.getHealth': () => ({ ready: false }),
    'browserBackend.setKind': () => unsupported('browserBackend.setKind'),
    'browserBackend.setUseRealProfile': () => unsupported('browserBackend.setUseRealProfile'),
    'browserBackend.recover': () => unsupported('browserBackend.recover'),
    'browserBackend.probeSourceRead': () => ({ ok: false }),
    'maker.computer.status': () => ({ available: false, running: false, error: null, permissions: {} }),
    'maker.computer.restart': () => undefined,
    'maker.computer.checkUpdate': () => ({ updateAvailable: false }),
    'maker.computer.installDriver': () => ({ ok: false }),
    'maker.computer.updateDriver': () => ({ ok: false }),
    'maker.computer.cancelPermissionGrant': () => undefined,
    'maker.computer.grantPermissions': () => ({ ok: false }),
    'maker.android.getConfig': () => ({
      value: { defaultDeviceSerial: null, adbPathOverride: null },
      defaults: { defaultDeviceSerial: null, adbPathOverride: null },
      isCustomized: false,
      customizedKeys: [],
    }),
    'maker.android.setDefaultDevice': () => unsupported('maker.android.setDefaultDevice'),
    'maker.android.setAdbPath': () => unsupported('maker.android.setAdbPath'),
    'maker.android.prepareAdb': () => ({
      supported: true,
      ready: false,
      platform: window.__cindyBoot?.platform ?? navigator.platform,
      path: null,
      source: null,
    }),
    'maker.android.status': () => ({
      adb_available: false,
      devices: [],
      default_device: null,
      active_device: null,
      configured: false,
      running: false,
    }),
    'maker.plugins.getState': () => ({ activePlugins: [], effectiveEnabled: false }),
    'maker.plugins.list': () => STATIC.emptyList,
    'maker.plugins.setEnabled': () => unsupported('maker.plugins.setEnabled'),
    'maker.plugins.setProjectEnabled': () => unsupported('maker.plugins.setProjectEnabled'),
    'maker.plugins.clearEnabled': () => unsupported('maker.plugins.clearEnabled'),
    'maker.plugins.clearProjectEnabled': () => unsupported('maker.plugins.clearProjectEnabled'),
    'billing.getBalance': () => STATIC.billingBalance,
    'billing.getCreditUsage': () => STATIC.creditUsage,
    'billing.getCatalog': () => STATIC.billingCatalog,
    'billing.listOrders': () => STATIC.billingOrders,
    'billing.getCurrentSubscription': () => STATIC.billingSubscription,
    'authListAccounts': () => accountSwitcherSnapshot(),
    'authSyncAccounts': () => accountSwitcherSnapshot(),
    'authSwitchAccount': () => unsupported('authSwitchAccount'),
    'authBeginAddAccount': () => ({ success: false, code: 'NOT_SUPPORTED', state: null }),
    'authCancelAddAccount': () => undefined,
    'authLogout': async () => { const result = await hostChannels['auth.logout'](); location.replace('/connect'); return result; },
    'authGetAccountDeletionAvailability': () => ({ success: true, value: { available: false, reason: 'not_supported' } }),
    'authRequestAccountDeletionChallenge': () => ({ success: false, code: 'NOT_SUPPORTED' }),
    'authConfirmAccountDeletion': () => ({ success: false, code: 'NOT_SUPPORTED' }),
    'authGetAccountDeletionStatus': () => ({ success: true, value: { status: 'none' } }),
    'authClearAccountDeletionReceipt': () => undefined,
    'authConsumeAccountDeletionRestoredNotice': () => false,
    'profileGetState': () => {
      const user = window.__cindyBoot?.auth?.user;
      return {
        name: user?.name ?? 'Cindy',
        avatarUrl: user?.avatar ?? null,
      };
    },
    'profileChooseAvatar': () => ({ canceled: true }),
    'profileUpdate': () => unsupported('profileUpdate'),
    'windowBehavior.getLinuxCloseBehavior': () => 'minimize',
    'sidebarSettings.getProjectOrder': () => STATIC.emptyList,
    'workLouderCodex.publishTasks': () => undefined,
    'notificationClearSessionAttention': () => undefined,
    'notificationMarkSessionAttention': () => undefined,
    // Task lifecycle presentation only; there is no native notification surface.
    'notificationShowSessionEvent': () => undefined,
    'maker.autoTitle': (args) => rpc('/sessions/auto-title', args?.[0] ?? {}),
    'notificationSetAppAttentionCount': () => undefined,
    'localDb.orcaWorkflows.getCollaborationSettings': () => ({ enabled: false }),
    'maker.agentResourceSettingsGet': () => ({ maxProcesses: 4, memoryLimitMb: 4096 }),
    'remoteSsh.list': () => STATIC.remoteSshHosts,
    'remoteSsh.ccMgrListPendingUpgrades': () => STATIC.emptyList,
    'localDb.databaseSizeWarning.getSettings': () => ({ enabled: false, warningThresholdMb: 1024 }),
    'localDb.databaseSizeWarning.getStatus': () => ({ status: 'normal', sizeMb: 10, databaseBytes: 0 }),
    'localDb.databaseSizeWarning.measure': () => ({ databaseBytes: 0 }),
    'localThemes.list': () => [],
    'workLouderCodex.getState': () => ({ available: false, connected: false, tasks: [] }),
    'workLouderCodex.probe': () => ({ available: false, connected: false }),
    'workLouderCodex.setEnabled': () => unsupported('workLouderCodex.setEnabled'),
    'xboxGamepad.getState': () => ({ available: false, connected: false }),
    'xboxGamepad.probe': () => ({ available: false, connected: false }),
    'xboxGamepad.setEnabled': () => unsupported('xboxGamepad.setEnabled'),
    'selfHostedRelay.command': () => ({ ok: false, unsupported: true }),
    'dialogueWorkspace.get': () => ({ path: null }),
    'dialogueWorkspace.set': () => unsupported('dialogueWorkspace.set'),
    'projectsRoot.get': () => ({ path: null }),
    'projectsRoot.set': () => unsupported('projectsRoot.set'),
    'worktreeRecycle.list': () => [],
    'worktreeRecycle.clean': () => unsupported('worktreeRecycle.clean'),
    'worktreeRecycle.restore': () => unsupported('worktreeRecycle.restore'),
    'getAutoUpdateSettings': () => ({ autoUpdate: false, channel: 'stable' }),
    'setAutoUpdateSettings': () => unsupported('setAutoUpdateSettings'),
    'ccSetDebugNet': () => undefined,
    'getLogUploadSettings': () => ({ enabled: false }),
    'setLogUploadSettings': () => unsupported('setLogUploadSettings'),
    'worktreeRecycle.empty': () => unsupported('worktreeRecycle.empty'),
    'remoteSsh.listHosts': () => [],
    'localDb.maintenance.getLastResult': () => null,
    'localDb.maintenance.chooseBackupDirectory': () => ({ canceled: true }),
    'localDb.maintenance.scan': () => ({ sessions: 0, messages: 0, estimatedBytes: 0 }),
    'localDb.maintenance.schedule': () => unsupported('localDb.maintenance.schedule'),
    'localDb.maintenance.openLastBackupDirectory': () => unsupported('localDb.maintenance.openLastBackupDirectory'),
    'cindyMediaStorage.stats': () => STATIC.mediaStorageStats,
    'cindyMediaStorage.scan': () => ({ totalCount: 0, totalBytes: 0, candidateCount: 0, candidateBytes: 0 }),
    'cindyMediaStorage.cleanup': () => unsupported('cindyMediaStorage.cleanup'),
    'cindyMediaStorage.reconcile': () => unsupported('cindyMediaStorage.reconcile'),
    'cindyMediaStorage.openLegacyImagesDir': () => unsupported('cindyMediaStorage.openLegacyImagesDir'),
    'cindyMediaStorage.clearLegacyImagesDir': () => unsupported('cindyMediaStorage.clearLegacyImagesDir'),
    'cindyMediaStorage.openChatAttachmentsDir': () => unsupported('cindyMediaStorage.openChatAttachmentsDir'),
    'cindyMediaStorage.clearChatAttachmentsDir': () => unsupported('cindyMediaStorage.clearChatAttachmentsDir'),
    'getUpdateChannelSettings': () => ({ channel: 'stable', autoUpdate: false }),
    'maker.chatDisplayCache': () => STATIC.emptyRecord,
    'agentIsland.setCompanionChats': () => undefined,
    'agentIsland.setRemoteSessions': () => undefined,
    'agentIsland.setVisibleSession': () => undefined,
    'pluginContributions.reviewUpdates': () => STATIC.emptyList,
    'pluginMarket.snapshot': () => STATIC.pluginMarketSnapshot,
    'ghosts.workdirPrefsSync': () => STATIC.workdirPrefs,
    'ghosts.workdirPrefs': () => STATIC.workdirPrefs,
    'worktreeRestoreStatus': () => ({}),
    'feishuBot.getState': () => ({
      service: 'feishu',
      appId: '',
      appSecret: '',
      status: 'idle',
      errorMessage: null,
      hasSavedCreds: false,
      ownerOpenId: null,
      lifecycleAnnouncement: true,
    }),
    'feishuBot.save': () => unsupported('feishuBot.save'),
    'feishuBot.clear': () => unsupported('feishuBot.clear'),
    'feishuBot.reconnect': () => unsupported('feishuBot.reconnect'),
    'feishuBot.setLifecycleAnnouncement': () => unsupported('feishuBot.setLifecycleAnnouncement'),
    'feishuBot.registrationBegin': () => ({ success: false }),
    'feishuBot.registrationCancel': () => undefined,
    'dingtalkBot.getState': () => ({ appKey: null, hasSecret: false, ownerUserId: null, status: { kind: 'idle' } }),
    'dingtalkBot.save': () => unsupported('dingtalkBot.save'),
    'dingtalkBot.reconnect': () => unsupported('dingtalkBot.reconnect'),
    'dingtalkBot.clear': () => unsupported('dingtalkBot.clear'),
    'discordBot.getStatus': () => ({ status: { kind: 'idle' }, ownerUserId: '', lifecycleAnnouncement: true }),
    'discordBot.setConfig': () => unsupported('discordBot.setConfig'),
    'discordBot.reconnect': () => unsupported('discordBot.reconnect'),
    'discordBot.disconnect': () => unsupported('discordBot.disconnect'),
    'discordBot.setLifecycleAnnouncement': () => unsupported('discordBot.setLifecycleAnnouncement'),
    'discordBot.listChannels': () => ({ status: { kind: 'idle' }, guilds: [] }),
    'discordBot.getChannelAccess': () => ({ channels: [] }),
    'discordBot.setChannelAccess': () => unsupported('discordBot.setChannelAccess'),
    'telegramBot.getStatus': () => ({ status: { kind: 'idle' }, ownerUserId: '', botUsername: null }),
    'telegramBot.setConfig': () => unsupported('telegramBot.setConfig'),
    'telegramBot.disconnect': () => unsupported('telegramBot.disconnect'),
    'telegramBot.setOnline': () => unsupported('telegramBot.setOnline'),
    'wecomBot.getStatus': () => ({ status: { kind: 'idle' }, botId: '', ownerUserId: '' }),
    'wecomBot.setConfig': () => unsupported('wecomBot.setConfig'),
    'wecomBot.reconnect': () => unsupported('wecomBot.reconnect'),
    'wecomBot.disconnect': () => unsupported('wecomBot.disconnect'),
    'wechatBot.getState': () => ({ status: 'idle', botAccount: null, loginQrCode: null }),
    'wechatBot.getChannelSettings': () => ({ defaultAgentKind: 'claude-code', defaultModel: '', defaultWorkingDir: null, companionBotId: null }),
    'wechatBot.authorize': () => ({ success: false }),
    'wechatBot.cancelAuthorization': () => undefined,
    'wechatBot.unbind': () => unsupported('wechatBot.unbind'),
    'wechatBot.chooseWorkingDirectory': () => undefined,
    'wechatBot.resetWorkingDirectory': () => unsupported('wechatBot.resetWorkingDirectory'),
    'wechatBot.setCompanion': () => unsupported('wechatBot.setCompanion'),
    'maker.imDefaultSettingsGet': () => ({
      agentKind: 'claude-code',
      agents: {
        'claude-code': { model: '' },
        'codex': { model: '' },
        'pi': { model: '' },
      },
    }),
    'maker.imDefaultSettingsSet': () => unsupported('maker.imDefaultSettingsSet'),
    'wecomGroupNotification.getState': () => ({ enabled: false }),
    'maker.projectAutomation.listPendingImports': () => STATIC.emptyList,
    'appearanceSettings.ensureWallpaperImage': () => null,
    'appReadyForBot': () => true,
    'sidebarTabWindow.getState': () => ({ visible: false }),
    'rightSidebarWindow.getState': () => ({ visible: false }),
    'performanceTrace.command': () => ({ phase: 'idle', startedAt: null, reportId: null, uploaded: false, partial: false, durationMs: 0 }),
    'maker.listSessionBackgroundActivity': () => STATIC.emptyList,
    'getCindyMakeState': () => ({ active: false }),
    'ghosts.uiPrompts': () => STATIC.emptyList,
    'ghosts.takePendingInstall': () => ({ filePath: null }),
    'fetchReleaseNotes': () => ({
      version: appVersion,
      date: '2026-11-06',
      contributors: ['Cindy Team'],
      topics: [{
        title: 'Cindy Host Web',
        text: '通过 Web 界面远程控制 Cindy 智能体服务。',
        contributors: ['Cindy Team'],
      }],
    }),
    'fetchReleaseNotesIndex': () => [appVersion],
    'pluginMarket.consumeRemovalNotice': () => null,
    'regionScreenshotCompose.take': () => null,
    'binding.listAttached': () => STATIC.emptyList,
    'maker.getCompanionCloudState': () => STATIC.companionCloud,
    'ghosts.legacyRecoveryStatus': () => ({ inProgress: false }),
    'maker.requestProviderModelsAutoRefresh': () => undefined,
    'maker.scanLocalCli': () => STATIC.localCliDetections,
    ...(boot.localMode === true ? {
      'maker.testProviderConnection': args => rpc('/providers/local', { action: 'test', args }),
      'maker.createCustomProvider': args => rpc('/providers/local', { action: 'create', args }),
      'maker.updateCustomProvider': args => rpc('/providers/local', { action: 'update', args }),
      'maker.deleteCustomProvider': args => rpc('/providers/local', { action: 'delete', args }),
    } : {}),
    'maker.llamaCppStatus': () => STATIC.llamaCppStatus,
    'maker.localModelStatus': () => STATIC.localModelStatus,
    'maker.prewarmSession': () => undefined,
    'maker.piKernel.getState': () => STATIC.piKernelState,
    'maker.piKernel.install': () => unsupported('maker.piKernel.install'),
    'maker.agent.getBinaryVersion': (args) => ({
      kind: args?.[0] ?? 'claude-code',
      binaryPath: args?.[0] ?? null,
      version: '1.4.0',
      latestVersion: null,
      updateAvailable: false,
      latestCheckFailed: false,
    }),
    'maker.getGoalStatus': () => null,
    'maker.setGoal': () => unsupported('maker.setGoal'),
    'maker.clearGoal': () => unsupported('maker.clearGoal'),
    'maker.pauseGoal': () => unsupported('maker.pauseGoal'),
    'maker.resumeGoal': () => unsupported('maker.resumeGoal'),
    'maker.listCustomMcpServers': () => ({ servers: STATIC.emptyList }),
    'maker.createCustomMcpServer': () => unsupported('maker.createCustomMcpServer'),
    'maker.updateCustomMcpServer': () => unsupported('maker.updateCustomMcpServer'),
    'maker.deleteCustomMcpServer': () => unsupported('maker.deleteCustomMcpServer'),
    'maker.refreshCustomMcpCodex': () => unsupported('maker.refreshCustomMcpCodex'),
    'prepareHarnessUpdate': () => unsupported('prepareHarnessUpdate'),
    'anyActivityBlockingRelaunch': () => false,
    'relaunchForHarnessUpdate': () => unsupported('relaunchForHarnessUpdate'),
    'maker.updateGoal': () => unsupported('maker.updateGoal'),
    'localAgent.developerConnection': () => ({ state: 'stopped' }),
    'localAgent.connections': () => STATIC.emptyList,
    'localAgent.answerConfirmation': () => unsupported('localAgent.answerConfirmation'),
    'localAgent.setCreateVisibleSessions': () => unsupported('localAgent.setCreateVisibleSessions'),
    'localAgent.revoke': () => unsupported('localAgent.revoke'),
    'remoteDesktop.state': () => ({ enabled: false, active: null, overlay: false, permissionGuide: false, windowsSupport: 'unavailable' }),
    'remoteDesktop.permissions': () => ({ screen: 'granted', accessibility: 'granted', inputMonitoring: 'granted' }),
    'remoteDesktop.openPermission': () => undefined,
    'remoteDesktop.dismissPermissionGuide': () => undefined,
    'remoteDesktop.enable': () => unsupported('remoteDesktop.enable'),
    'remoteDesktop.windowsSupport': () => undefined,
    'remoteDesktop.stop': () => unsupported('remoteDesktop.stop'),
    'maker.usage.getHistory': () => ({
      ...STATIC.usageHistory,
      todayKey: new Date().toISOString().slice(0, 10),
    }),
    'maker.usage.getToday': () => null,
    'maker.usage.getAccount': () => null,
    'maker.usage.getCodexRateLimits': () => ({ available: false }),
    'maker.usage.getClaudeSubscription': () => null,
    'maker.usage.getXaiSubscription': () => null,
    'maker.getSessionAgentSwitchIntent': (args) => (
      rpc('/sessions/agent-switch-intent', { sessionId: args?.[0] })
    ),
    'maker.getSessionContextWindowBounds': () => null,
    'maker.getModelContextLimit': () => null,
    'maker.getSessionTurnActive': () => ({ active: false }),
    'maker.listSessionBackgroundTasks': () => [],
    'maker.getSessionBackgroundActivity': () => null,
    'maker.listSideChats': () => [],
    'binding.resolveSession': () => null,
    'resolvePathBatch': () => [],
    'maker.claudeOAuthStatus': () => ({ connected: false }),
    'maker.claudeSessionRouteGet': () => null,
    'learn.listRuns': () => [],
  };

  /**
   * Channels the preload answers synchronously (sendSync or an in-memory read).
   * Getting this wrong hands the renderer a Promise where it expects a value,
   * which makes snapshot stores re-render forever.
   */
  const SYNC_CHANNEL = /(Sync$|getSync$|listSync$|getDataSnapshot$)/;
  const SYNC_CHANNELS = {
    'getFilePath': true,
    'localDb.sessionsPush.onPatched': true,
    'localDb.sessionsPush.onCreated': true,
    'sidebarSettings.loadSnapshot': true,
    'layout.getStateSync': true,
    'appearanceSettings.getSync': true,
    'appShortcuts.getState': true,
    'voiceInput.getReadinessCached': true,
    'voiceInput.getSystemPermissionsCached': true,
  };

  function unsupported(path) {
    (window.__cindyRpcFailures ??= []).push({ path, error: 'unsupported' });
    if (window.__cindyRpcFailures.length > 200) window.__cindyRpcFailures.shift();
    // Read-only fallback shapes keep optional desktop panels from breaking boot.
    // Match the method, not its namespace (settings.set must remain a write).
    const method = path.split('.').at(-1);
    if (/^(list|get|load|read|fetch|find|search|scan|query|check|status|state|preview|connections|hosts|devices|models|items|tabs|providers|records)/i.test(method)) {
      if (/(list|all|items|rows|history|notes|channels|devices|tasks|runs|sessions|plugins|commands|skills|refs|scopes|candidates|prompts|updates|shares|connections|hosts|tabs|records)/i.test(path)) {
        return Promise.resolve([]);
      }
      if (/(status|state|config|settings|info)/i.test(path)) {
        return Promise.resolve({});
      }
      return Promise.resolve(null);
    }
    return Promise.reject(unsupportedHostChannel(path));
  }

  const appVersion = window.__cindyBoot?.appVersion ?? '0.1.124';
  const SYNC_VALUES = {
    platform: window.__cindyBoot?.platform ?? navigator.platform,
    windowBackdropMaterial: 'none',
    appVersion,
    isPackaged: true,
    locale: window.__cindyBoot?.locale ?? navigator.language,
  };

  /**
   * One long-lived SSE connection carries every runtime event; `maker.onEvent`
   * subscribers receive them through the same fan-out the preload provides.
   */
  let eventConnection = null;
  let receiveSelfhostAuth, refreshSelfhostRoom;
  // 甲-1: the account realm only while signed in (as the boot values); signed out blocks every
  // usage-statistics collector. Host auth states always carry the stored realm.
  const signedInRealm = (state) => (state?.authenticated === true ? state.realm ?? null : null);
  function rememberHostAuth(auth) {
    boot.auth = { user: auth.user, ownerId: auth.dataOwnerId, ownerGeneration: auth.ownerGeneration, realm: signedInRealm(auth) };
    return auth;
  }
  let connectionState = { status: 'connecting', connection: 0, recovery: 0 };
  function ensureEventStream() {
    if (eventConnection) return;
    if (boot.selfhostWeb) {
      eventConnection = observeSelfhostConnection({
        readState: signal => requestHost('/selfhost-web/rpc', { action: 'state', args: [] }, 'POST', signal),
        online: () => navigator.onLine !== false,
        onAuth: state => receiveSelfhostAuth(state),
        onStatus: state => {
          connectionState = state;
          emit('hostConnection.onStateChanged', state);
        },
        onRecovery: () => refreshSelfhostRoom?.(),
      });
      window.addEventListener('offline', () => eventConnection.offline());
      window.addEventListener('online', () => { void eventConnection.reconnect(); });
      return;
    }
    eventConnection = startHostEventStream({
      confirmations: true,
      open: (query, signal) => fetch(`/events${query}`, { credentials: 'same-origin', signal }),
      beforeEvents: async (signal) => {
        const auth = await requestHost('/api/auth/state', null, 'POST', signal);
        if (signal.aborted) return;
        rememberHostAuth(auth);
        emit('onAuthStateChange', auth);
      },
      onState: (state) => {
        connectionState = state;
        emit('hostConnection.onStateChanged', state);
      },
      onEvent: (parsed) => {
        (window.__hostEvents ??= []).push(parsed);
        if (window.__hostEvents.length > 200) window.__hostEvents.shift();
        // Interaction traffic has its own preload channels; everything
        // else stays on the shared event stream.
        if (parsed.type === 'auth_changed') {
          rememberHostAuth(parsed);
          emit('onAuthStateChange', parsed);
        } else if (parsed.type === 'interaction_request') {
          emit('maker.onInteractionRequest', { sessionId: parsed.sessionId, request: parsed.request });
        } else if (parsed.type === 'interaction_dismissed') {
          emit('maker.onInteractionDismissed', {
            sessionId: parsed.sessionId,
            requestId: parsed.requestId,
            reason: parsed.reason,
          });
        } else if (parsed.type === 'plugin_push') {
          const subscriber = {
            'ghosts:changed': 'ghosts.onChanged',
            'ghosts:runtime-changed': 'ghosts.onRuntimeChanged',
            'ghosts:card-updated': 'ghosts.onCardUpdated',
            'ghosts:notify': 'ghosts.onNotify',
            'ghosts:user-message-blocked': 'ghosts.onUserMessageBlocked',
            'ghosts:user-message-rewritten': 'ghosts.onUserMessageRewritten',
            'ghosts:hook-fused': 'ghosts.onHookFused',
            'ghosts:confirm-request': 'ghosts.onConfirmRequest',
            'ghosts:confirm-dismissed': 'ghosts.onConfirmDismissed',
            'ghosts:install-consent:request': 'ghosts.onInstallConsentRequest',
            'ghosts:install-consent:dismissed': 'ghosts.onInstallConsentDismissed',
            'maker:provider:changed': 'maker.onProvidersChanged',
            'maker:auth:state-changed': 'maker.auth.onStateChanged',
            'maker:auth:login-progress': 'maker.auth.onLoginProgress',
            'model-access:status-change': 'modelAccess.onStatusChange',
            'maker:codex-runtime-route-changed': 'maker.onCodexRuntimeRouteChanged',
            'maker:session-credential-switch-applied': 'maker.onSessionCredentialSwitchApplied',
            'maker:session-credential-switch-failed': 'maker.onSessionCredentialSwitchFailed',
            'maker:draft-pref:apply': 'onMakerDraftPrefApply',
            'local-db:recent-workdirs:changed': 'localDb.recentWorkdirs.onChanged',
          }[parsed.channel];
          if (subscriber) emit(subscriber, parsed.payload);
        } else if (parsed.type === 'settings_changed') {
          if (parsed.domain === 'appearance') {
            settingsMirror.appearance = parsed.value;
            emit('appearanceSettings.onChanged', parsed.value);
          } else if (parsed.domain === 'layout') {
            settingsMirror.layout = parsed.value;
            emit('layout.onChanged', { layout: parsed.value });
          } else if (parsed.domain === 'shortcuts') {
            settingsMirror.appShortcuts = parsed.value;
            emit('appShortcuts.onChanged', parsed.value);
          } else if (parsed.domain === 'sidebar') {
            settingsMirror.sidebar = parsed.value;
            syncSnapshots.delete('sidebarSettings.loadSnapshot\u0000[]');
            if (Array.isArray(parsed.value?.pinnedOrder)) {
              emit('sidebarSettings.onPinnedOrderChanged', parsed.value.pinnedOrder, ownerStamp());
            }
            if (Array.isArray(parsed.value?.hiddenProjectKeys)) {
              emit('sidebarSettings.onHiddenProjectKeysChanged', parsed.value.hiddenProjectKeys, ownerStamp());
            }
          }
        } else if (parsed.type === 'appearance_changed') {
          settingsMirror.appearance = parsed.appearance;
          emit('appearanceSettings.onChanged', parsed.appearance);
        } else if (parsed.type === 'task_tags_changed') {
          emit('localDb.taskTags.onChanged', parsed.payload, parsed.ownerStamp);
        } else if (parsed.type === 'session_changed') {
          if (parsed.action === 'create') {
            emit('localDb.sessions.onCreated', parsed.session);
          } else if (parsed.action === 'update' || parsed.patch) {
            emit('localDb.sessions.onPatched', { sessionId: parsed.sessionId, patch: parsed.patch });
          } else if (parsed.action === 'discard_provisional' || parsed.status === 'deleted') {
            emit('localDb.sessions.onPatched', { sessionId: parsed.sessionId, patch: { status: 'deleted' } });
          } else if (parsed.status) {
            emit('localDb.sessions.onPatched', { sessionId: parsed.sessionId, patch: { status: parsed.status } });
          }
        } else if (parsed.type === 'message_created') {
          emit('localDb.messages.onCreated', { sessionId: parsed.sessionId, message: parsed.message });
        } else if (parsed.type === 'message_deleted') {
          emit('localDb.messages.onDeleted', parsed);
        } else if (parsed.type === 'error_persisted') {
          emit('localDb.messages.onErrorPersisted', { sessionId: parsed.sessionId, persistId: parsed.persistId });
        } else if (parsed.type === 'subagent_runs_changed') {
          emit('localDb.subagentRuns.onChanged', parsed);
        } else if (parsed.type === 'input_projection') {
          emit('maker.onInputProjection', parsed.projection);
        } else if (parsed.type === 'input_receipt') {
          // /chat uses this transport receipt to end an interrupted input's
          // stream. The renderer already receives the queue projection; this
          // is not a model event and must not flush or alter its text stream.
          return;
        } else if (parsed.type === 'project_aliases_changed') {
          emit('localDb.projectAliases.onChanged');
        } else {
          const event = parsed.event ?? {
            type: parsed.type,
            data: parsed.data,
            source: parsed.source,
            agentMeta: parsed.agentMeta,
            turnContinuationId: parsed.turnContinuationId,
            turnScope: parsed.turnScope,
            turnOrigin: parsed.turnOrigin,
          };
          emit('maker.onEvent', {
            sessionId: parsed.sessionId,
            event,
            persistId: parsed.persistId,
            resolvedContent: parsed.resolvedContent,
          });
          if (event.type === 'status' && event.data?.status === 'closed') {
            emit('maker.onStatusChanged', { sessionId: parsed.sessionId, status: 'closed' });
          }
        }
      },
    });
  }

  /** Event listeners registered through `onX` members. */
  const listeners = new Map();
  function emit(channel, ...args) {
    // Both local writes and SSE events invalidate before notifying subscribers.
    const snapshot = channel === 'appearanceSettings.onChanged' ? 'appearanceSettings.getSync'
      : channel === 'layout.onChanged' ? 'layout.getStateSync'
        : channel === 'appShortcuts.onChanged' ? 'appShortcuts.getState'
          : channel.startsWith('sidebarSettings.on') ? 'sidebarSettings.loadSnapshot' : null;
    if (snapshot) syncSnapshots.delete(`${snapshot}\u0000[]`);
    for (const cb of listeners.get(channel) ?? []) {
      try { cb(...args); } catch (error) { console.error('[cindy-web] listener failed', channel, error); }
    }
    const pushChannel = channel === 'localDb.sessions.onPatched' ? 'localDb.sessionsPush.onPatched'
      : channel === 'localDb.sessions.onCreated' ? 'localDb.sessionsPush.onCreated' : null;
    if (pushChannel) for (const cb of listeners.get(pushChannel) ?? []) {
      try { cb(...args); } catch (error) { console.error('[cindy-web] listener failed', pushChannel, error); }
    }
  }

  /**
   * React's useSyncExternalStore compares snapshots by identity. A shim that
   * builds a fresh array on every call never settles, so sync reads keep the
   * first value they produced for the same channel and arguments.
   */
  const syncSnapshots = new Map();
  /** Installed plugins, fetched once at boot for the synchronous list channel. */
  let ghostsCache = null;
  void (async () => {
    try {
      const installed = await hostChannels['ghosts.listSync']();
      ghostsCache = Array.isArray(installed) ? installed : [];
    } catch {
      ghostsCache = [];
    }
  })();
  let capabilitiesCache = null;

  /** Non-function members the preload exposes as plain values. */
  const VALUE_CHANNELS = Object.freeze({
    'hostConnection.client': 'browser',
    'osRelease': window.__cindyBoot?.osRelease ?? '',
    'clientEndpoints.websiteUrl': boot.selfhostWeb ? location.origin : 'https://cindy.app',
    'appDisplayVersion': appVersion,
    'appDisplayVersionDetail': `cindy-host (${appVersion})`,
    'preferredSystemLocale': 'zh-CN',
  });

  /**
   * The preload exposes plain objects with stable identities; renderer code
   * memoizes on them (`useMemo([api, …])`, store subscriptions). Building a new
   * Proxy per property read makes every one of those memo keys change on each
   * render, which re-subscribes external stores forever.
   */
  const nodeCache = new Map();

  function makeNode(path) {
    if (nodeCache.has(path)) return nodeCache.get(path);
    const node = function shimCall(...args) {
      window.__cindyCalls?.push(path);
      const handler = routes[path];
      if (!handler) return unsupported(path);
      const sync = SYNC_CHANNEL.test(path) || SYNC_CHANNELS[path] === true
        || path === 'maker.claimLegacyModelVisibilityOwner';
      // File objects all serialize to {}; a cached path would alias every dropped file.
      const cacheKey = sync && path !== 'getFilePath' && !path.includes('.on')
        && path !== 'maker.claimLegacyModelVisibilityOwner'
        ? `${path}\u0000${JSON.stringify(args)}` : null;
      if (cacheKey !== null && syncSnapshots.has(cacheKey)) return syncSnapshots.get(cacheKey);
      let value;
      try {
        value = handler(args);
        (window.__cindyRpc ??= []).push({ path, ok: true });
        if (window.__cindyRpc.length > 200) window.__cindyRpc.shift();
      } catch (error) {
        (window.__cindyRpcFailures ??= []).push({ path, error: String(error && error.message ? error.message : error) });
        if (window.__cindyRpcFailures.length > 200) window.__cindyRpcFailures.shift();
        throw error;
      }
      if (cacheKey !== null) syncSnapshots.set(cacheKey, value);
      // Mirror the preload: sync channels return values, the rest are promises.
      return sync ? value : Promise.resolve(value);
    };
    const proxy = new Proxy(node, {
      get(_target, prop) {
        if (path === '' && prop in SYNC_VALUES) return SYNC_VALUES[prop];
        const full = path ? `${path}.${String(prop)}` : String(prop);
        if (full in VALUE_CHANNELS && path !== '') return VALUE_CHANNELS[full];
        if (path === '' && full in VALUE_CHANNELS) return VALUE_CHANNELS[full];
        if (boot.selfhostWeb && (full==='maker.botGroupOutboxCommand' || full==='maker.botGroupOutbox')) return undefined;
        if (prop === 'then') return undefined;
        if (typeof prop === 'symbol') return undefined;
        // Keep Function.prototype members intact: callers legitimately use
        // `fn.call(...)` on the preload functions.
        if (prop === 'call' || prop === 'apply' || prop === 'bind' || prop === 'name' || prop === 'length') {
          return Reflect.get(_target, prop, _target);
        }
        // Event registrations return an unsubscribe function, like the preload.
        if (prop.startsWith('on') && prop.length > 2 && prop[2] === prop[2].toUpperCase()) {
          const channel = path ? `${path}.${String(prop)}` : String(prop);
          return (callback) => {
            ensureEventStream();
            const set = listeners.get(channel) ?? new Set();
            set.add(callback);
            listeners.set(channel, set);
            if (channel === 'hostConnection.onStateChanged') callback(connectionState);
            return () => set.delete(callback);
          };
        }
        return makeNode(path ? `${path}.${String(prop)}` : String(prop));
      },
    });
    nodeCache.set(path, proxy);
    return proxy;
  }

  function botModelChainKey() {
    const owner = boot.auth?.ownerId;
    if (!owner) throw Object.assign(new Error('Sign in required'), { code: 'AUTH_REQUIRED' });
    return 'cindy-selfhost-bot-model-chain:' + encodeURIComponent(owner);
  }

  function canonicalSessionMapKey() {
    const owner = boot.auth?.ownerId;
    return 'cindy-selfhost-bot-canonical:' + encodeURIComponent(owner || '');
  }
  function canonicalSessionMap() {
    try {
      const value = JSON.parse(localStorage.getItem(canonicalSessionMapKey()) || '{}');
      return value && typeof value === 'object' && !Array.isArray(value) ? value : {};
    } catch { return {}; }
  }
  function canonicalBotForSession(sessionId) {
    const map = canonicalSessionMap();
    return Object.keys(map).find((botId) => map[botId] === sessionId) || null;
  }
  function canonicalSessionIdFor(botId) {
    const value = canonicalSessionMap()[botId];
    return typeof value === 'string' && value ? value : undefined;
  }
  function ensureCanonicalSession(botId) {
    const found = canonicalSessionIdFor(botId);
    if (found) return found;
    const id = 'bot-session-' + crypto.randomUUID();
    const map = canonicalSessionMap();
    map[botId] = id;
    try { localStorage.setItem(canonicalSessionMapKey(), JSON.stringify(map)); } catch {}
    return id;
  }
  function showPartnerDenied() {
    let node=document.querySelector('[data-selfhost-partner-denied]');
    if(!node){
      node=document.createElement('div');
      node.setAttribute('data-selfhost-partner-denied','');
      node.textContent='无权访问这个伙伴（NOT_FOUND）';
      node.style.cssText='position:fixed;left:50%;bottom:24px;transform:translateX(-50%);z-index:2147483647;background:#7f1d1d;color:#fff;padding:10px 14px;border-radius:10px;font:13px system-ui;box-shadow:0 8px 30px rgba(0,0,0,.3)';
      document.body.append(node);
      setTimeout(()=>node.remove(),9000);
    }
  }
  function canonicalSessionRow(botId) {
    const id = ensureCanonicalSession(botId);
    const now = Date.now();
    return {
      id, userId: boot.auth?.ownerId ?? null, title: '伙伴任务', workingDir: null,
      projectDir: null, workspaceKind: 'dialogue', model: '', effort: 'medium',
      permissionMode: 'default', sdkSessionId: null, totalTokenUsage: 0,
      totalCostUsd: 0, contextTokens: 0, contextWindow: 0, fastMode: false,
      status: 'active', createdAt: now, updatedAt: now, tags: [],
      runtimeGeneration: 1,
    };
  }

  function readSelfhostBotModelChain() {
    try {
      const stored=JSON.parse(localStorage.getItem(botModelChainKey())||'null');
      return Array.isArray(stored)?stored.filter(route=>route&&typeof route==='object'
        &&typeof route.harness==='string'&&typeof route.model==='string'&&route.model.trim()):[];
    } catch { return []; }
  }
  if (boot.selfhostWeb) {
    let watcher=null, watched=null, lastCursor='0', retryTimer=null;
    let identity;
    let roomEpoch = 0;
    receiveSelfhostAuth = state => {
      const auth = state ?? { authenticated: false, isAuthenticated: false, canEnterApp: false,
        user: null, dataOwnerId: null, owner: null, mode: 'signed-out', realm: null };
      const realm = signedInRealm(auth);
      const next = JSON.stringify([auth.dataOwnerId, auth.authenticated, auth.canEnterApp, realm, auth.ownerGeneration]);
      const oldOwner = boot.auth?.ownerId;
      if (oldOwner && oldOwner !== auth.dataOwnerId) {
        clearInbox(oldOwner);
        try { localStorage.removeItem(sidebarStorageKey(oldOwner)); } catch {}
      }
      const paired = Boolean(auth.dataOwnerId && auth.sidebar);
      const sidebarSignature = JSON.stringify(auth.sidebar ?? null);
      if (oldOwner !== auth.dataOwnerId || paired !== pairedSidebar
          || (paired && sidebarSignature !== hostSidebarSignature)) {
        pairedSidebar = paired;
        hostSidebarSignature = sidebarSignature;
        resetSidebarForOwner(auth.dataOwnerId ?? null, auth.sidebar);
        syncSnapshots.delete('sidebarSettings.loadSnapshot\u0000[]');
      }
      boot.auth = { ...boot.auth, user: auth.user, ownerId: auth.dataOwnerId, realm };
      if (next === identity) return;
      identity = next;
      roomEpoch++;
      const former = watcher;
      watcher = null;
      watched = null;
      lastCursor = '0';
      clearTimeout(retryTimer);
      former?.close();
      emit('onAuthStateChange', auth);
    };
    const changed=()=>{if(watched) emit('maker.onBotGroupChanged',{groupId:watched,change:'message'});};
    function connect() {
      watcher?.close();
      clearTimeout(retryTimer);
      if(!watched || !navigator.onLine) return;
      const stream=new EventSource('/selfhost-web/events?room='+encodeURIComponent(watched)+'&after='+encodeURIComponent(lastCursor));
      watcher=stream;
      stream.onmessage=event=>{
        if(watcher!==stream) return;
        if(/^[0-9]{1,19}$/.test(event.lastEventId)) lastCursor=event.lastEventId;
        changed();
      };
      stream.onerror=()=>{
        if(watcher===stream && stream.readyState===EventSource.CLOSED && navigator.onLine) {
          retryTimer=setTimeout(connect,1800);
        }
      };
    }
    window.addEventListener('offline',()=>{watcher?.close();clearTimeout(retryTimer);});
    refreshSelfhostRoom=()=>{connect();changed();};
    const call=(action,args=[])=>requestHost('/selfhost-web/rpc',{action,args});
    window.addEventListener('storage', event => {
      if (!event.key || !event.key.startsWith('cindy-selfhost-sidebar-refresh:')) return;
      if (event.key !== 'cindy-selfhost-sidebar-refresh:' + boot.auth?.ownerId) return;
      void call('state').then(receiveSelfhostAuth).catch(() => {});
    });
    installSelfhostRuntimeControl({ call });
    const pendingWebImports = new Map();
    const cacheKey = owner => 'cindy-selfhost-inbox-cache:' + owner;
    const pendingPrefix = owner => 'cindy-selfhost-inbox-pending:' + owner + ':';
    const inboxOwner = () => boot.auth?.ownerId;
    function cachedTasks(owner) {
      try { return JSON.parse(localStorage.getItem(cacheKey(owner)) || '[]'); } catch { return []; }
    }
    function pendingKeys(owner) {
      try { return Object.keys(localStorage).filter(key => key.startsWith(pendingPrefix(owner))).sort(); } catch { return []; }
    }
    function clearInbox(owner) {
      try { localStorage.removeItem(cacheKey(owner)); } catch {}
      for (const key of pendingKeys(owner)) localStorage.removeItem(key);
    }
    function pendingItems(owner) {
      return pendingKeys(owner).map(key => [key, JSON.parse(localStorage.getItem(key))]).filter(([, item]) => item);
    }
    function overlayPending(rows, owner) {
      const copy = new Map(rows.map(row => [row.id, row]));
      for (const [, item] of pendingItems(owner)) {
        if (copy.has(item.taskId)) copy.set(item.taskId, { ...copy.get(item.taskId), ...item.patch, pendingLocalWrite: true });
      }
      return [...copy.values()];
    }
    const pickInboxPatch = patch => Object.fromEntries(
      Object.entries(patch || {}).filter(([key]) => ['status', 'pinnedAt', 'snoozedUntil', 'snoozedAt', 'archivedAt'].includes(key)));
    function inboxNetworkError(error) {
      return !navigator.onLine || error instanceof TypeError || /^HTTP_5/.test(error?.code || '');
    }
    function publishInboxTask(owner, task) {
      if (inboxOwner() !== owner) return;
      const rows = cachedTasks(owner).map(row => row.id === task.id ? task : row);
      try { localStorage.setItem(cacheKey(owner), JSON.stringify(rows)); } catch {}
      emit('localDb.sessions.onPatched', { sessionId: task.id, patch: task });
    }
    async function patchWebTask(taskId, patch) {
      const accountId = inboxOwner();
      if (!accountId) throw new Error('Sign in required');
      const clean = pickInboxPatch(patch);
      if (!Object.keys(clean).length) return { id: taskId };
      const operationId = crypto.randomUUID?.() ?? Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('');
      const item = { accountId, taskId, patch: clean, operationId };
      const observed = overlayPending(cachedTasks(accountId), accountId).find(row => row.id === taskId);
      try {
        const result = await call('taskInboxPatch', [item]);
        if (!result?.ok) throw Object.assign(new Error(result?.errorCode || 'PATCH_FAILED'), { code: result?.errorCode });
        publishInboxTask(accountId, result.task);
        return result.task;
      } catch (error) {
        if (!inboxNetworkError(error) || !observed || inboxOwner() !== accountId) throw error;
        item.replayFrom = { planRevision: observed.planRevision, latestPlanNote: observed.latestPlanNote,
          status: observed.status, snoozedUntil: observed.snoozedUntil };
        const key = pendingPrefix(accountId) + String(Date.now()) + ':' + operationId;
        localStorage.setItem(key, JSON.stringify(item));
        const optimistic = { ...observed, ...clean, pendingLocalWrite: true };
        publishInboxTask(accountId, optimistic);
        return optimistic;
      }
    }
    const flushing = new Map();
    function flushInboxQueue() {
      const owner = inboxOwner();
      if (!owner || !navigator.onLine) return;
      if (flushing.has(owner)) return flushing.get(owner);
      const job = (async () => {
        for (const [key, item] of pendingItems(owner)) {
          if (owner !== inboxOwner()) break;
          let result;
          try { result = await call('taskInboxPatch', [item]); } catch { break; }
          if (owner !== inboxOwner()) break;
          if (!result?.ok && !['NOT_FOUND', 'INVALID_PARAMS', 'OPERATION_CONFLICT'].includes(result?.errorCode)) break;
          localStorage.removeItem(key);
          if (result?.task) publishInboxTask(owner, result.task);
        }
      })().finally(() => flushing.delete(owner));
      flushing.set(owner, job);
      return job;
    }
    window.addEventListener('online', () => { void flushInboxQueue(); });
    // A Web task lives in an original group plan. Clicking its row opens that exact
    // group at the plan's source message (or the room when the source is gone); the
    // original plan card and timeline are the task detail, so there is no fallback UI.
    const openInboxTask = (event) => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey
          || event.shiftKey || event.altKey) return;
      const target = event.target instanceof Element ? event.target : null;
      const row = target?.closest('[data-session-id^="web-plan:"]');
      if (!row) return;
      if (target.closest('button, a, input, textarea, select, [role="menuitem"], [role="menu"], [contenteditable="true"]')) return;
      const id = row.getAttribute('data-session-id') || '';
      const parsed = /^web-plan:([0-9a-f-]{36}):([\w-]{1,128})$/i.exec(id);
      if (!parsed) return;
      const owner = inboxOwner();
      const task = owner ? cachedTasks(owner).find((item) => item.id === id) : null;
      event.preventDefault();
      event.stopPropagation();
      const query = task?.sourceAvailable && task?.sourceMessageId
        ? '?messageId=' + encodeURIComponent(task.sourceMessageId) : '';
      if (task && task.sourceAvailable === false) {
        setTimeout(() => {
          try {
            window.alert('这条任务的来源消息较早或已不可用，当前只能打开来源群；请在群内向上翻阅或使用搜索。');
          } catch {}
        }, 0);
      }
      location.hash = '#/bots/groups/' + parsed[1] + query;
    };
    window.addEventListener('click', openInboxTask, true);
    // Read-only execution association status for this account's partners. The operator CLI
    // creates the grant; the page only renders the resulting state and the exact next command.
    const executionStatus=async()=>{
      try {
        const result=await call('partnerExecution');
        return result&&result.ok&&result.executions ? result.executions : {};
      } catch { return {}; }
    };
    const executionDescription=(exec)=>{
      if(!exec) return '';
      if(exec.state==='runnable')
        return '执行配置：可运行 · '+(exec.model||'已批准模型')+
          (exec.runnerIndex!=null?'（runner #'+exec.runnerIndex+'）':'');
      if(exec.state==='revoked')
        return '执行配置：已撤权 — 该伙伴的 runner 授权已被撤销，不会按可用处理。请让操作员重新运行：'+
          (exec.command||'original-web.py link-partner --partner-actor <actor-id>');
      if(exec.state==='expired')
        return '执行配置：已过期 — runner 授权已过期，不会按可用处理。请让操作员重新运行：'+
          (exec.command||'original-web.py link-partner --partner-actor <actor-id>');
      if(exec.state==='model-mismatch')
        return '执行配置：模型不一致 — 关联模型与操作员批准的模型不一致，网页选择的其他模型并未生效。请让操作员重新运行：'+
          (exec.command||'original-web.py link-partner --partner-actor <actor-id>');
      if(exec.state==='runner-offline'){
        const reasons={
          'process-not-running':'已关联 runner，但进程未运行或已停止。',
          'process-identity-unverified':'运行记录中的 PID/启动时间/命令行无法确认属于该伙伴，不会当作可用。',
          'runner-record-mismatch':'运行记录与关联的伙伴/索引/模型/授权不一致，不会当作可用。'
        };
        return '执行配置：待运行 — '+(reasons[exec.reason]||'runner 状态无法验证。')+
          ' 请让操作员运行：'+(exec.command||'original-web.py status --profile <profile>');
      }
      if(exec.state==='needs-config'){
        const reasons={
          'operator-link-required':'尚未关联操作员批准的模型执行器。',
          'legacy-link-reconfirm':'现有配置来自旧版本，授权无法确认，不会自动多签（需加 --reconfirm 重新确认）。',
          'grant-check-unavailable':'暂时无法核验 runner 授权（数据库不可读），不会显示为可运行。',
          'grant-unapproved':'项目尚未批准该伙伴。',
          'grant-missing':'找不到关联的 runner 授权。',
          'project-mismatch':'关联的项目与当前预览项目不一致。',
          'grant-project-mismatch':'runner 授权不属于当前项目。',
          'grant-bot-mismatch':'runner 授权不属于该伙伴。',
          'account-scope-mismatch':'关联不属于当前登录账号，不会跨账号显示。'
        };
        return '执行配置：待配置 — '+(reasons[exec.reason]||'尚未关联操作员批准的模型执行器。')+
          ' 命令：'+(exec.command||'original-web.py link-partner --partner-actor <actor-id>');
      }
      return '执行配置：待确认 — '+(exec.reason||'状态不可用');
    };
    const withExecution=async(row)=>{
      if(!row) return row;
      const executions=await executionStatus();
      const exec=executions[row.id];
      return {...row, description:executionDescription(exec)||row.description||'',
        needsAttention:Boolean(exec&&exec.state!=='runnable')};
    };
    const state=async()=>{
      const info=await call('state');
      receiveSelfhostAuth(info);
      return info;
    };
    function webImportNotice(message) {
      try {
        const notice = document.createElement('div');
        notice.setAttribute('data-web-import-notice', '');
        notice.textContent = message;
        notice.style.cssText = 'position:fixed;left:50%;bottom:24px;transform:translateX(-50%);z-index:2147483647;background:#1f2937;color:#fff;padding:10px 14px;border-radius:10px;font-size:13px;max-width:80vw;box-shadow:0 8px 30px rgba(0,0,0,.3)';
        document.body.append(notice);
        setTimeout(() => notice.remove(), 9000);
      } catch {}
    }
    function importErrorMessage(code) {
      const messages = {
        TARGET_REQUIRED: '请选择导入目标群。',
        TARGET_NOT_FOUND: '目标群已不存在，请重新选择。',
        TARGET_NO_BOT: '目标群没有可用伙伴，请重新选择。',
        TARGET_BUSY: '目标群正在运行计划，暂时不能导入；请选择其他群。',
        TARGET_REVOKED: '目标群或伙伴权限已变化，导入未完成；已创建的计划会保留，但不会向你无权访问的群返回任务。',
        IMPORT_FENCED: '另一个导入进程已接管；本次旧请求已停止，请刷新后重试。',
        IMPORT_RESPONSE_LOST: '计划已创建但响应丢失；重试会复用同一任务。',
        IMPORT_CLEANUP_FAILED: '导入失败且清理未完成；已保留恢复记录，请稍后重试。',
        IMPORT_IN_PROGRESS: '同一内容正在导入中，请稍后刷新。',
        IMPORT_FAILED: '导入失败；没有创建可见任务，请稍后重试。',
        ALREADY_IMPORTED: '这条内容已导入过，将打开已有任务。',
        UNSUPPORTED_FORMAT: 'Web 版只支持 cindy.web-task/1 JSON；二进制或加密 .cshare 请在原版桌面导入。',
      };
      return messages[code] || ('导入失败：' + (code || '未知错误'));
    }
    function chooseImportTarget(candidates) {
      return new Promise((resolve) => {
        // A top-layer <dialog> stays above the original share wizard's modal.
        const overlay = document.createElement('dialog');
        overlay.setAttribute('data-web-import-target', '');
        overlay.style.cssText = 'position:fixed;inset:0;width:100vw;height:100vh;max-width:none;max-height:none;margin:0;padding:0;border:0;background:rgba(0,0,0,.45);display:flex;align-items:center;justify-content:center;pointer-events:auto';
        const panel = document.createElement('div');
        panel.style.cssText = 'background:var(--surface-panel,#fff);color:var(--text-primary,#111);border-radius:12px;padding:18px;min-width:320px;max-width:90vw;box-shadow:0 18px 50px rgba(0,0,0,.35);display:flex;flex-direction:column;gap:12px;pointer-events:auto';
        const title = document.createElement('p');
        title.textContent = '选择导入目标群';
        title.style.cssText = 'margin:0;font-weight:600';
        const hint = document.createElement('p');
        hint.textContent = '只列出当前账号可读、已有伙伴且当前没有运行中计划的群。';
        hint.style.cssText = 'margin:0;font-size:12px;color:var(--text-secondary,#555)';
        const select = document.createElement('select');
        select.setAttribute('data-web-import-target-select', '');
        select.style.cssText = 'height:34px;border-radius:8px;border:1px solid var(--border-default,#ccc);padding:0 8px;pointer-events:auto';
        for (const item of candidates) {
          const option = document.createElement('option');
          option.value = item.group.id;
          option.textContent = item.group.name;
          select.append(option);
        }
        const actions = document.createElement('div');
        actions.style.cssText = 'display:flex;gap:8px;justify-content:flex-end';
        const cancel = document.createElement('button');
        cancel.type = 'button'; cancel.textContent = '取消';
        cancel.setAttribute('data-web-import-target-cancel', ''); cancel.style.pointerEvents='auto';
        const confirm = document.createElement('button');
        confirm.type = 'button'; confirm.textContent = '导入到所选群';
        confirm.setAttribute('data-web-import-target-confirm', ''); confirm.style.pointerEvents='auto';
        const close = (value) => { try { overlay.close(); } catch {} overlay.remove(); resolve(value); };
        cancel.onclick = () => close(null);
        confirm.onclick = () => close(select.value || null);
        actions.append(cancel, confirm);
        panel.append(title, hint, select, actions);
        overlay.append(panel);
        document.body.append(overlay);
        try { overlay.showModal(); } catch { overlay.setAttribute('open', ''); }
        select.focus();
      });
    }
    // Original group page entry for the preview.4 delivery review. The drawer reads
    // real delivery show/diff data through the fixed worktree CLI; decisions use the
    // signed-in user's own account token in the Host (never exposed here).
    let worktreeButton = null, worktreeBusy = false, worktreeRoom = null;
    const worktreeEscape = (value) => String(value ?? '').replace(/[&<>"']/g, (ch) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
    const worktreeDecisionLabel = { rejected: '拒绝', needs_changes: '退修', accepted: '通过' };
    function ensureWorktreeButton() {
      if (worktreeButton) return worktreeButton;
      const button = document.createElement('button');
      button.type = 'button';
      button.setAttribute('data-worktree-open', '');
      button.textContent = '审查交付变更';
      button.style.cssText = 'position:fixed;right:18px;bottom:18px;z-index:2147482000;padding:8px 14px;border-radius:10px;background:#1f2937;color:#fff;font-size:13px;box-shadow:0 8px 24px rgba(0,0,0,.3)';
      button.onclick = () => void openWorktreeDrawer(worktreeRoom);
      document.body.append(button);
      worktreeButton = button;
      return button;
    }
    async function refreshWorktreeEntry() {
      const match = /^#\/bots\/groups\/([0-9a-f-]{36})/i.exec(location.hash || '');
      if (!match) { worktreeButton?.remove(); worktreeButton = null; worktreeRoom = null; return; }
      const room = match[1];
      if (worktreeBusy || (worktreeRoom === room && worktreeButton)) return;
      worktreeBusy = true;
      try {
        const result = await call('worktreeList');
        const items = (result?.ok && Array.isArray(result.items)) ? result.items : [];
        const current = worktreeRoom;
        if (location.hash !== '#/bots/groups/' + room && !location.hash.startsWith('#/bots/groups/' + room + '?')) {
          worktreeBusy = false; return;
        }
        if (items.some((item) => item.roomId === room)) {
          worktreeRoom = room;
          ensureWorktreeButton();
        } else if (current === room) {
          worktreeButton?.remove(); worktreeButton = null; worktreeRoom = null;
        }
      } catch { /* keep the current entry */ }
      worktreeBusy = false;
    }
    function closeWorktreeDrawer() { document.querySelector('[data-worktree-drawer]')?.remove(); }
    async function openWorktreeDrawer(room) {
      closeWorktreeDrawer();
      const drawer = document.createElement('div');
      drawer.setAttribute('data-worktree-drawer', '');
      drawer.style.cssText = 'position:fixed;inset:0;z-index:2147482100;background:rgba(0,0,0,.45);display:flex;align-items:center;justify-content:center';
      const panel = document.createElement('div');
      panel.style.cssText = 'background:var(--surface-panel,#fff);color:var(--text-primary,#111);border-radius:14px;padding:16px;width:min(960px,94vw);max-height:88vh;overflow:auto;box-shadow:0 20px 60px rgba(0,0,0,.4);display:flex;flex-direction:column;gap:10px';
      drawer.append(panel);
      drawer.addEventListener('click', (event) => { if (event.target === drawer) closeWorktreeDrawer(); });
      document.body.append(drawer);
      panel.innerHTML = '<p style="margin:0;font-weight:600">审查交付变更</p><p data-worktree-status style="margin:0;font-size:12px;color:#666">加载中…</p>';
      let items = [];
      try {
        const listed = await call('worktreeList');
        items = (listed?.ok && Array.isArray(listed.items)) ? listed.items.filter((item) => item.roomId === room) : [];
      } catch { items = []; }
      if (items.length === 0) {
        panel.querySelector('[data-worktree-status]').textContent = '当前群没有可审查的交付。';
        return;
      }
      const select = document.createElement('select');
      select.setAttribute('data-worktree-delivery', '');
      select.style.cssText = 'height:32px;border-radius:8px;border:1px solid #ccc;padding:0 8px';
      for (const item of items) {
        const option = document.createElement('option');
        option.value = item.delivery;
        option.textContent = (item.developerName || '开发者') + ' · ' + (item.branch || item.delivery);
        select.append(option);
      }
      const body = document.createElement('div');
      body.setAttribute('data-worktree-body', '');
      body.style.cssText = 'display:flex;flex-direction:column;gap:8px';
      const close = document.createElement('button');
      close.type = 'button'; close.textContent = '关闭';
      close.setAttribute('data-worktree-close', '');
      close.onclick = closeWorktreeDrawer;
      close.style.cssText = 'align-self:flex-end;padding:6px 12px;border-radius:8px;border:1px solid #ccc;background:transparent';
      panel.append(select, body, close);
      async function load(delivery) {
        body.innerHTML = '<p data-worktree-status style="font-size:12px;color:#666">读取交付…</p>';
        let detail = null;
        try {
          const result = await call('worktreeDetail', [{ delivery }]);
          if (result?.ok) detail = result.delivery;
          else body.innerHTML = '<p data-worktree-status style="color:#b91c1c">读取失败：' + (result?.errorCode || '未知错误') + '</p>';
        } catch (error) {
          body.innerHTML = '<p data-worktree-status style="color:#b91c1c">读取失败：' + String(error?.message || error) + '</p>';
        }
        if (!detail) return;
        const diff = detail.diff || {};
        const reviews = Array.isArray(detail.reviews) ? detail.reviews : [];
        const esc = worktreeEscape;
        body.innerHTML =
          '<div data-worktree-meta style="font-size:12px;line-height:1.7;color:#333">' +
          '<div>来源项目：<span data-worktree-project>' + esc(detail.projectId) + '</span> · 群：' + esc(detail.roomId) + '</div>' +
          '<div>开发者：' + esc(detail.developerName || detail.developerId) + ' · 分支：' + esc(detail.branch) + '</div>' +
          '<div>基线提交：<code>' + esc(detail.baseCommit) + '</code> · 交付提交：<code data-worktree-head>' + esc(detail.headCommit) + '</code></div>' +
          '<div>状态：' + esc(detail.state) + ' · 仓库：' + esc(detail.repo) + '</div></div>' +
          '<div data-worktree-stat style="font-size:12px;white-space:pre-wrap;background:#f6f8fa;padding:8px;border-radius:8px">' + esc(diff.stat) + '</div>' +
          '<pre data-worktree-diff style="max-height:320px;overflow:auto;background:#0d1117;color:#c9d1d9;padding:10px;border-radius:8px;font-size:12px;white-space:pre-wrap">' + esc(diff.diff) + '</pre>' +
          '<div data-worktree-reviews style="font-size:12px;white-space:pre-wrap">' + (reviews.length ? reviews.map((review) => worktreeDecisionLabel[review.decision] + ' · ' + esc(review.reviewerName) + ' · ' + esc(review.note) + ' · ' + esc(review.createdAt)).join('\n') : '尚无审阅记录') + '</div>' +
          '<textarea data-worktree-note placeholder="审阅说明（必填）" style="min-height:56px;border-radius:8px;border:1px solid #ccc;padding:8px;font-size:13px"></textarea>' +
          '<div style="display:flex;gap:8px;flex-wrap:wrap">' +
          ['rejected', 'needs_changes', 'accepted'].map((decision) => '<button type="button" data-worktree-decision="' + decision + '" style="padding:7px 12px;border-radius:8px;border:1px solid #ccc;background:' + (decision === 'accepted' ? '#15803d' : decision === 'rejected' ? '#b91c1c' : '#b45309') + ';color:#fff">' + worktreeDecisionLabel[decision] + '</button>').join('') +
          '</div><p data-worktree-hint style="font-size:11px;color:#666">合入由操作员使用既有 manager 凭据完成；网页只提交评审决定。</p>';
        for (const button of body.querySelectorAll('[data-worktree-decision]')) {
          button.addEventListener('click', async () => {
            const note = body.querySelector('[data-worktree-note]')?.value?.trim() || '';
            if (!note) { body.querySelector('[data-worktree-hint]').textContent = '请填写审阅说明。'; return; }
            button.disabled = true;
            try {
              const result = await call('worktreeReview', [{ delivery,
                decision: button.getAttribute('data-worktree-decision'), note,
                expectCommit: detail.headCommit }]);
              if (!result?.ok) body.querySelector('[data-worktree-hint]').textContent = '审阅失败：' + (result?.errorCode || '未知错误');
              else { body.querySelector('[data-worktree-hint]').textContent = '已记录：' + worktreeDecisionLabel[button.getAttribute('data-worktree-decision')]; await load(delivery); }
            } catch (error) {
              body.querySelector('[data-worktree-hint]').textContent = '审阅失败：' + String(error?.message || error);
            } finally { button.disabled = false; }
          });
        }
      }
      select.addEventListener('change', () => void load(select.value));
      await load(select.value);
    }
    if (typeof setInterval === 'function') setInterval(() => { void refreshWorktreeEntry(); }, 1800);
    window.addEventListener('hashchange', () => { void refreshWorktreeEntry(); });
    // The self-hosted server posts a companion's authorization failure as its own text
    // notice; the original renderer draws the capability card only for `kind: 'notice'`.
    const CAPABILITY_NOTICE_TEXT = [
      [/ could not run this tool: group authorization has expired or does not allow this action\.$/, 'GROUP_AUTHORIZATION_REQUIRED'],
      [/ could not be verified, so this tool did not run\. Try again after the connection recovers\.$/, 'GROUP_AUTHORIZATION_UNAVAILABLE'],
    ];
    function projectCapabilityNotices(group) {
      for (const message of Array.isArray(group?.messages) ? group.messages : []) {
        if (message?.authorKind !== 'bot' || message.deleted === true
          || typeof message.content !== 'string') continue;
        const match = CAPABILITY_NOTICE_TEXT.find(([text]) => text.test(message.content));
        if (match) { message.kind = 'notice'; message.capabilityNoticeCode = match[1]; }
      }
      return group;
    }
    Object.assign(routes,{
      // Normal message links use the same external-open contract as the Desktop preload.
      // Keep the Web bridge to web/mail URLs; never navigate the privileged page itself.
      openExternal:async url=>{
        try {
          const parsed=new URL(String(url));
          if(!['http:','https:','mailto:'].includes(parsed.protocol)) return {success:false};
          window.open(parsed.href,'_blank','noopener,noreferrer');
          return {success:true};
        } catch { return {success:false}; }
      },
      authGetLoginState:()=>window.__cindyBoot?.localMode===true
        ? {success:true,state:{step:'entry'}} : call('loginState'),
      authInitialize:window.__cindyBoot?.localMode===true
        ? (()=>hostChannels['auth.getState']()) : state,
      authRefresh:state,
      authDispatchLoginAction:async args=>{
        const result=await call('login',args);
        if(result.success && result.state.step==='completed') {
          await state(); location.reload();
        }
        return result;
      },
      authLogout:async()=>{await call('logout');receiveSelfhostAuth(null);location.reload();},
      'maker.listBotGroups':async()=>{
        const result=await call('groups');
        if(result?.ok) for(const group of result.groups||[]) projectCapabilityNotices(group);
        return result;
      },
      'maker.getBotGroup':async args=>{
        const epoch = roomEpoch;
        const result=await call('group',args);
        if (epoch !== roomEpoch) return { ok: false, errorCode: 'AUTH_REQUIRED' };
        if(result.ok) projectCapabilityNotices(result.group);
        if(result.ok && watched!==args[0]) {
          watched=args[0];lastCursor=result.group.selfhostCursor||'0';connect();
        }
        return result;
      },
      'maker.sendBotGroupMessage':async args=>{
        const input=args?.[0];
        let prepared=args;
        if(input&&Array.isArray(input.attachments)&&input.attachments.length){
          const attachments=[];
          for(const attachment of input.attachments){
            const file=attachmentFile(attachment?.path);
            attachments.push(file
              ? {...attachment,base64:await attachmentBase64(file),
                  size:Number.isInteger(attachment.size)?attachment.size:file.size,
                  mimeType:attachment.mimeType||file.type||'application/octet-stream'}
              : attachment);
          }
          prepared=[{...input,attachments},...args.slice(1)];
        }
        const result=await call('send',prepared);
        if(result.ok) emit('maker.onBotGroupChanged',{groupId:input.groupId,change:'message'});
        return result;
      },
      // Task inbox: one row per selfhost group plan, with per-account pin/snooze/archive
      // state stored by the Host. Offline writes keep an operation id and flush exactly once.
      'localDb.sessions.list': async () => {
        const accountId = inboxOwner();
        if (!accountId) return [];
        try {
          await flushInboxQueue();
          const result = await call('taskInboxList', [{ accountId }]);
          if (!result?.ok || inboxOwner() !== accountId) return [];
          let rows = result.tasks;
          try {
            const tags = await call('taskTagsExecute', [{ action: 'get', sessionIds: rows.map(row => row.id) }]);
            if (tags?.ok) {
              const byId = new Map((tags.sessions || []).map(row => [row.sessionId, row.tags]));
              rows = rows.map(row => ({ ...row, tags: byId.get(row.id) || [] }));
            }
          } catch { /* tags are optional decoration */ }
          try { localStorage.setItem(cacheKey(accountId), JSON.stringify(rows)); } catch {}
          return overlayPending(rows, accountId);
        } catch (error) {
          if (inboxOwner() !== accountId || !inboxNetworkError(error)) return [];
          return overlayPending(cachedTasks(accountId), accountId);
        }
      },
      'localDb.sessions.get':async args=>{
        const id=args?.[0];
        const botId=canonicalBotForSession(id);
        if(botId){
          const bot=(await routes['localDb.bots.list']().catch(()=>[])).find(row=>row.id===botId);
          return {...canonicalSessionRow(botId),title:bot?.name||'伙伴任务'};
        }
        const rows=await routes['localDb.sessions.list']();
        return rows.find(row=>row.id===id)??null;
      },
      'localDb.sessions.getMany':async args=>{
        const ids=new Set(Array.isArray(args?.[0])?args[0]:[]);
        const rows=(await routes['localDb.sessions.list']()).filter(row=>ids.has(row.id));
        for(const id of ids){
          if(rows.some(row=>row.id===id)) continue;
          const botId=canonicalBotForSession(id);
          if(botId){ const bot=(await routes['localDb.bots.list']().catch(()=>[])).find(row=>row.id===botId); rows.push({...canonicalSessionRow(botId),title:bot?.name||'伙伴任务'}); }
        }
        return rows;
      },
      'localDb.sessions.patchMeta':(args)=>patchWebTask(args?.[0],args?.[1]||{}),
      'localDb.sessions.update':(args)=>patchWebTask(args?.[0],pickInboxPatch(args?.[1]||{})),
      'localDb.sessions.restoreIfArchived':(args)=>patchWebTask(args?.[0],
        {status:'active',archivedAt:null,snoozedUntil:null,snoozedAt:null}),
      'localDb.sessions.touchUserSend':async()=>{},
      // Project settings and task tags are stored on the self-hosted Host profile,
      // scoped to the signed-in account. The original renderer consumes these routes.
      'localDb.recentWorkdirs.list': async () => {
        const result = await call('projectInfoSnapshot');
        if (!result?.ok) return [];
        const now = new Date().toISOString();
        const seen = new Set();
        const out = [];
        for (const [projectKey, rows] of Object.entries(result.directories || {})) {
          const primary = Array.isArray(rows) ? rows[0]?.path : null;
          if (!primary || seen.has(primary)) continue;
          const alias = (result.aliases || []).find(row => row.projectKey === projectKey)?.alias || null;
          seen.add(primary);
          out.push({ path: primary, lastUsedAt: now, exists: true,
            knownAgentKinds: ['cc'], ...(alias ? { projectKey, displayName: alias } : {}) });
        }
        return out;
      },
      'localDb.projectAliases.snapshot': async () => {
        const result = await call('projectInfoSnapshot');
        if (!result?.ok) throw Object.assign(new Error(result?.errorCode || 'PROJECT_INFO_FAILED'), { code: result?.errorCode });
        const { ok, ...snapshot } = result;
        return snapshot;
      },
      'localDb.projectAliases.list': async () => {
        const result = await call('projectAliasList');
        if (!result?.ok) throw Object.assign(new Error(result?.errorCode || 'PROJECT_ALIAS_FAILED'), { code: result?.errorCode });
        return result.aliases || [];
      },
      'localDb.projectAliases.set': async (args) => {
        const result = await call('projectAliasSet', [args?.[0] || {}]);
        if (!result?.ok) throw Object.assign(new Error(result?.errorCode || 'PROJECT_ALIAS_FAILED'), { code: result?.errorCode });
        emit('localDb.projectAliases.onChanged');
        return result.alias;
      },
      'localDb.projectAliases.delete': async (args) => {
        const result = await call('projectAliasDelete', [{ projectKey: args?.[0] }]);
        if (!result?.ok) throw Object.assign(new Error(result?.errorCode || 'PROJECT_ALIAS_FAILED'), { code: result?.errorCode });
        emit('localDb.projectAliases.onChanged');
      },
      'localDb.projectAliases.updateInfo': async (args) => {
        const result = await call('projectInfoUpdate', [args?.[0] || {}]);
        if (!result?.ok) throw Object.assign(new Error(`[${result?.errorCode || 'PROJECT_UPDATE_FAILED'}] project update failed`), { code: result?.errorCode || 'PROJECT_UPDATE_FAILED' });
        emit('localDb.projectAliases.onChanged');
        if (result.createdRoomId) emit('maker.onBotGroupChanged', { groupId: result.createdRoomId, change: 'created' });
        const { ok, ...snapshot } = result;
        return snapshot;
      },
      'localDb.projectAliases.autoIcon': async (args) => {
        const result = await call('projectAutoIcon', [args?.[0] || {}]);
        return result?.result ?? null;
      },
      'localDb.projectAliases.iconImage': async (args) => {
        const result = await call('projectIconImage', [args?.[0] || {}]);
        return result?.result ?? null;
      },
      'localDb.taskTags.execute': async (args) => {
        const result = await call('taskTagsExecute', [args?.[0] || {}]);
        if (!result?.ok) throw Object.assign(new Error(`[${result?.errorCode || 'TASK_TAG_FAILED'}] task tag failed`), { code: result?.errorCode || 'TASK_TAG_FAILED' });
        const { ok, ...payload } = result;
        emit('localDb.taskTags.onChanged', { tags: payload.tags || [] }, ownerStamp());
        for (const session of payload.sessions || []) emit('localDb.sessions.onPatched', { sessionId: session.sessionId, patch: { tags: session.tags } });
        return payload;
      },
      // History, search and the portable Web task package. The original search box,
      // export dialog and share-import wizard drive these entries; nothing grants access.
      'localDb.conversations.search': async (args) => {
        const request = args?.[0] ?? {};
        const result = await call('taskSearch', [request]);
        if (!result?.ok) throw Object.assign(new Error(result?.errorCode || 'SEARCH_FAILED'), { code: result?.errorCode });
        const { ok, ...response } = result;
        return response;
      },
      'localDb.sessionShare.export': async (args) => {
        const request = args?.[0] ?? {};
        if (request.password) throw Object.assign(new Error('Encrypted export is not supported by the Web entry'),
          { code: 'WEB_EXPORT_ENCRYPTION_UNSUPPORTED' });
        const result = await call('taskExport', [{ taskId: request.sessionId }]);
        if (!result?.ok) throw Object.assign(new Error(result?.errorCode || 'EXPORT_FAILED'), { code: result?.errorCode });
        const text = JSON.stringify(result.package, null, 2) + '\n';
        const blob = new Blob([text], { type: 'application/json' });
        const url = URL.createObjectURL(blob);
        const anchor = document.createElement('a');
        anchor.href = url;
        anchor.download = result.filename;
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
        setTimeout(() => URL.revokeObjectURL(url), 2000);
        return { status: 'done', filePath: result.filename, bytes: blob.size };
      },
      'localDb.sessionShare.inspect': async () => {
        const file = await new Promise((resolve) => {
          const input = document.createElement('input');
          input.type = 'file';
          input.accept = '.json,application/json';
          input.setAttribute('data-cindy-web-import', '');
          input.style.display = 'none';
          document.body.appendChild(input);
          let settled = false;
          const finish = (value) => { if (settled) return; settled = true; input.remove(); resolve(value); };
          input.addEventListener('change', () => finish(input.files?.[0] ?? null));
          input.addEventListener('cancel', () => finish(null));
          input.click();
        });
        if (!file) return { status: 'canceled' };
        let value;
        try { value = JSON.parse(await file.text()); }
        catch { webImportNotice(importErrorMessage('UNSUPPORTED_FORMAT')); throw Object.assign(new Error('Unsupported import format'), { code: 'UNSUPPORTED_FORMAT' }); }
        if (!value || value.schema !== 'cindy.web-task/1' || value.version !== 1) {
          webImportNotice(importErrorMessage('UNSUPPORTED_FORMAT'));
          throw Object.assign(new Error('Unsupported import format'), { code: 'UNSUPPORTED_FORMAT' });
        }
        const draftId = 'web-import-' + (crypto.randomUUID?.() ?? String(Date.now()));
        pendingWebImports.set(draftId, value);
        return {
          draftId, encrypted: false,
          preview: {
            title: typeof value.title === 'string' ? value.title : 'Web task',
            agentKind: 'cc', workspaceKind: 'dialogue',
            messageCount: Array.isArray(value.messages) ? value.messages.length : 0,
            exportedAt: value.exportedAt || new Date().toISOString(),
            orcaWorkerCount: 0, fidelity: 'db-only', originalWorkingDir: null,
          },
        };
      },
      'localDb.sessionShare.unlock': async () => {
        throw Object.assign(new Error('Encrypted import is not supported by the Web entry'),
          { code: 'WEB_IMPORT_ENCRYPTION_UNSUPPORTED' });
      },
      'localDb.sessionShare.commit': async (args) => {
        const request = args?.[0] ?? {};
        const value = pendingWebImports.get(request.draftId);
        if (!value) throw Object.assign(new Error('Import draft expired'), { code: 'SHARE_DRAFT_MISSING' });
        const listed = await call('groups');
        if (!listed?.ok) throw Object.assign(new Error(listed?.errorCode || 'IMPORT_TARGET_UNAVAILABLE'), { code: listed?.errorCode });
        const candidates = (listed.groups || []).map((group) => ({
          group,
          bot: (group.members || []).find((member) => member.actorKind === 'bot' && member.status === 'active'),
        })).filter((item) => item.bot
          && !(item.group.plans || []).some((plan) => plan.status === 'running' || plan.status === 'waiting'));
        if (candidates.length === 0) throw Object.assign(new Error('没有可导入的授权群'),
          { code: 'NO_IMPORT_TARGET' });
        const targetGroupId = await chooseImportTarget(candidates);
        if (!targetGroupId) throw Object.assign(new Error('Import canceled'), { code: 'IMPORT_CANCELED' });
        const submit = () => call('taskImport', [{ package: value, targetGroupId }]);
        let result;
        try { result = await submit(); }
        catch { result = await submit().catch(() => null); }
        if (result?.errorCode === 'IMPORT_RESPONSE_LOST') { webImportNotice(importErrorMessage('IMPORT_RESPONSE_LOST')); result = await submit(); }
        if (!result?.ok) {
          webImportNotice(importErrorMessage(result?.errorCode));
          throw Object.assign(new Error(result?.errorCode || 'IMPORT_FAILED'), { code: result?.errorCode });
        }
        pendingWebImports.delete(request.draftId);
        setTimeout(() => emit('maker.onBotGroupChanged', { groupId: result.roomId, change: 'message' }), 0);
        return { sessionId: result.taskId, fidelity: 'db-only', orcaWorkers: 0, notes: [] };
      },
      'localDb.sessionShare.cancel': async (args) => {
        pendingWebImports.delete(args?.[0]?.draftId);
        return { canceled: true };
      },
      // Partners (owned companions) and groups. The renderer's partner/group surfaces call
      // these directly; each one is a documented Chat Server route (selfhost-web-groups.mjs).
      'maker.createBotGroup':(args)=>call('createGroup',args),
      'maker.updateBotGroup':(args)=>call('updateGroup',args),
      'maker.ownedBots':()=>call('ownedBots'),
      // Partner roster: the Desktop renderer reads the same profile rows from its local
      // database; on the self-hosted server they are the account's bot actors.
      'localDb.bots.list':async()=>{
        const result=await call('ownedBots');
        if(!result.ok) return [];
        const executions=await executionStatus();
        return result.bots.map(bot=>{
          const exec=executions[bot.actorId];
          return {
            id:bot.actorId,name:bot.name,description:executionDescription(exec),
            avatar:bot.avatar||'🤖',avatarColor:'violet',
            enabled:bot.enabled!==false,status:bot.status||(bot.enabled===false?'archived':'active'),
            canonicalSessionId:canonicalSessionIdFor(bot.actorId),
            needsAttention:Boolean(exec&&exec.state!=='runnable'),
            skills:[],capabilities:bot.capabilities??{},createdAt:0,
          };
        });
      },
      'localDb.bots.createCanonicalSession':async args=>{
        const input=args?.[0]??{};
        const id=ensureCanonicalSession(input.botId);
        return {session:{...canonicalSessionRow(input.botId),id}};
      },
      'localDb.bots.get':async args=>{
        const result=await call('getPartner',[args?.[0]]);
        if(!result.ok && result.errorCode==='NOT_FOUND') showPartnerDenied();
        return result.ok ? await withExecution(result.partner) : null;
      },
      'localDb.bots.create':async args=>{
        const result=await call('createPartner',[args?.[0]??{}]);
        if(!result.ok) throw Object.assign(new Error(result.errorCode||'CREATE_FAILED'),{code:result.errorCode});
        ensureCanonicalSession(result.partner.id);
        return await withExecution(result.partner);
      },
      'localDb.bots.update':async args=>{
        const result=await call('updatePartner',[args?.[0]??{}]);
        if(!result.ok) throw Object.assign(new Error(result.errorCode||'UPDATE_FAILED'),{code:result.errorCode});
        // The association is keyed by actor id, so a rename keeps the same execution link.
        return await withExecution(result.partner);
      },
      // The original portrait picker reads a local file and then sends cropped bytes. In the
      // browser the picker is a normal file input; the Host stores the bounded data image.
      'localDb.bots.chooseAvatarSource':()=>new Promise(resolve=>{
        const input=document.createElement('input');
        input.type='file'; input.accept='image/png,image/jpeg,image/webp';
        input.onchange=()=>{
          const file=input.files&&input.files[0];
          if(!file){resolve({canceled:true});return;}
          const reader=new FileReader();
          reader.onload=()=>resolve({canceled:false,previewDataUrl:String(reader.result||'')});
          reader.onerror=()=>resolve({canceled:true});
          reader.readAsDataURL(file);
        };
        input.click();
      }),
      'localDb.bots.chooseAvatar':async args=>{
        const input=args?.[0]??{};
        const result=await call('updatePartner',[{id:input.botId,avatarImageBase64:input.avatarImageBase64}]);
        if(!result.ok) throw Object.assign(new Error(result.errorCode||'UPDATE_FAILED'),{code:result.errorCode});
        return {canceled:false,profile:await withExecution(result.partner)};
      },
      'companionImport.sources':async()=>{
        const result=await call('companionImportSources');
        if(!result.ok) throw Object.assign(new Error(result.errorCode||'IMPORT_UNAVAILABLE'),{code:result.errorCode});
        return result.sources;
      },
      'companionImport.preview':async args=>{
        const result=await call('companionImportPreview',[args?.[0]]);
        if(!result.ok) throw Object.assign(new Error(result.errorCode||'IMPORT_UNAVAILABLE'),{code:result.errorCode});
        return result.preview;
      },
      'companionImport.start':async args=>{
        const result=await call('companionImportStart',[args?.[0]??{}]);
        if(!result.ok) throw Object.assign(new Error(result.errorCode||'IMPORT_FAILED'),{code:result.errorCode});
        const canonicalSessionId=ensureCanonicalSession(result.result.botId);
        if(result.result.duplicate) webImportNotice('该目录已导入过，复用已有伙伴');
        return {...result.result,canonicalSessionId};
      },
      'companionImport.status':async args=>{
        const result=await call('companionImportStatus',[args?.[0]]);
        if(!result.ok) throw Object.assign(new Error(result.errorCode||'IMPORT_FAILED'),{code:result.errorCode});
        return result.result||undefined;
      },
      // Bot model-chain settings are per-owner rows in the Desktop's local database. This
      // self-hosted Web profile has no Desktop database, so the operator-configured chain is
      // kept per signed-in owner in this browser (the same "this computer's choice" idea as the Desktop's own bot
      // settings). It is the value the roster's model picker edits and the create call uses.
      'localDb.bots.getModelChainSettings':async()=>{
        const chain=readSelfhostBotModelChain();
        return {modelChain:chain,isCustomized:chain.length>0};
      },
      'localDb.bots.setModelChainSettings':async args=>{
        const chain=Array.isArray(args?.[0]?.modelChain)?args[0].modelChain:[];
        if(!chain.length) throw Object.assign(new Error('Choose at least one Bot model route'),{code:'INVALID_PARAMS'});
        localStorage.setItem(botModelChainKey(),JSON.stringify(chain));
        return {modelChain:chain,isCustomized:true};
      },
      'localDb.bots.resetModelChainSettings':async()=>{
        localStorage.removeItem(botModelChainKey());
        return {modelChain:[],isCustomized:false};
      },
      // The renderer's model picker reads the provider catalog through maker.listProviders.
      // The operator passes an explicit, non-secret catalog to the Host (CINDY_SELFHOST_BOT_CATALOG);
      // project every configured provider/model name and id into the normal picker. A missing or
      // malformed catalog rejects with the Host's actionable message, so the picker shows an error
      // instead of invented options.
      'maker.listProviders':async()=>{
        if(window.__cindyBoot?.localMode===true)
          return {dataOwnerId:boot.auth?.ownerId??null,ownerGeneration:1,providers:[],providerOrder:[]};
        const result=await call('modelCatalog');
        if(!result||result.ok!==true){
          throw Object.assign(new Error(result?.message||'The operator bot model catalog is unavailable'),
            {code:result?.errorCode||'MODEL_CATALOG_UNAVAILABLE'});
        }
        const providers=[],byProvider=new Map();
        for(const route of result.routes){
          const agent=route.harness==='codex'?'codex':route.harness==='pi'?'pi':'claude-code';
          let provider=byProvider.get(route.providerId);
          if(!provider){
            provider={id:route.providerId,name:route.providerName||route.providerId,source:'user',agents:[],
              auth:{method:'none'},routing:{},models:{},connected:true};
            byProvider.set(route.providerId,provider);
            providers.push(provider);
          }
          if(!provider.agents.includes(agent)) provider.agents.push(agent);
          provider.routing[agent]={wireProtocol:agent==='claude-code'?'anthropic-messages':agent==='codex'?'openai-responses':'openai-chat'};
          (provider.models[agent]??=[]).push({
            id:route.model,name:route.modelName||route.model,mode:'chat',contextWindow:200000,efforts:[],
          });
        }
        return {dataOwnerId:boot.auth?.ownerId??null,ownerGeneration:1,providers,
          providerOrder:providers.map(provider=>provider.id)};
      },
      // The model picker's catalog refresh also reads the available agents and each agent's
      // capability descriptor. Derive both from the same operator catalog; the picker's models
      // come from maker.listProviders above.
      'maker.listAvailableAgents':async()=>{
        if(window.__cindyBoot?.localMode===true){
          const h=window.__cindyBoot?.harness??{};
          return ['claude-code','codex','pi'].filter(k=>h[k]===true);
        }
        try {
          const result=await call('modelCatalog');
          if(!result||result.ok!==true) return [];
          const agents=[];
          for(const route of result.routes){
            const agent=route.harness==='codex'?'codex':route.harness==='pi'?'pi':'claude-code';
            if(!agents.includes(agent)) agents.push(agent);
          }
          return agents;
        } catch { return []; }
      },
      'maker.getCapabilities':async()=>({
        availableModels:[],hasFastMode:false,effortLevels:[],permissionModes:[],
      }),
      // 分工: start / dismiss / continue / retry a plan, and edit one proposed step.
      'maker.createBotGroupPlan':(args)=>call('planCreate',[args[0]??{}]),
      'maker.startBotGroupPlan':(args)=>call('planAction',[{...(args[0]??{}),action:'start'}]),
      'maker.dismissBotGroupPlan':(args)=>call('planAction',[{...(args[0]??{}),action:'dismiss'}]),
      'maker.continueBotGroupPlan':(args)=>call('planAction',[{...(args[0]??{}),action:'continue'}]),
      'maker.retryBotGroupPlan':(args)=>call('planAction',[{...(args[0]??{}),action:'retry'}]),
      'maker.editBotGroupPlanStep':(args)=>call('planAction',[args[0]??{}]),
      'maker.chatServer.status':()=>call('status'),
      'maker.chatServer.ownedBots':()=>call('ownedBots'),
      'maker.chatServer.manage':(args)=>call('manage',args),
      'maker.chatServer.mask':(args)=>call('mask',args),
      'maker.chatServer.mentions':(args)=>call('mentions',args),
      'maker.chatServer.thread':(args)=>call('thread',args),
      'maker.chatServer.followThread':(args)=>call('followThread',args),
      'maker.chatServer.reply':(args)=>call('reply',args),
      'maker.chatServer.react':(args)=>call('react',args),
      'maker.chatServer.reactors':(args)=>call('reactors',args),
      'maker.chatServer.readers':()=>Promise.resolve({ok:false,errorCode:'UNSUPPORTED_CAPABILITY'}),
      'maker.chatServer.refreshProfile':()=>call('refreshProfile'),
    });
  }
  window.electronAPI = makeNode('');
  window.__cindyShim = true;
  /**
   * A browser tab has the browser's own window chrome. Renderer code checks this
   * flag to skip the desktop minimize/maximize/close cluster; the style below is
   * the same rule for bundles built before that check existed, which the host
   * serves from the Desktop's last build.
   */
  window.__CINDY_HOST_WEB__ = true;
  {
    const style = document.createElement('style');
    style.dataset.cindyHostWeb = 'window-controls';
    style.textContent = [
      '[data-tooltip-exempt="windows-system-control"]{display:none!important}',
    ].join('\n');
    document.head.appendChild(style);
  }
  window.__cindyCalls = [];
  window.__cindyErrors = [];
  window.addEventListener('error', (event) => {
    window.__cindyErrors.push(String(event.message ?? event.error ?? 'error'));
  });
  window.addEventListener('unhandledrejection', (event) => {
    window.__cindyErrors.push('rejection: ' + String(event.reason));
  });

  // Renderer diagnostics land in the browser console; the host never sees them.
  window.addEventListener('error', (event) => {
    console.error('[cindy-web] renderer error', event.error ?? event.message);
  });
  window.addEventListener('focus', () => {
    if (connectionState.status === 'authorization-required') eventConnection?.reconnect();
  });
  if (typeof BroadcastChannel !== 'undefined') {
    const pairing = new BroadcastChannel('cindy-host-pairing');
    pairing.onmessage = () => {
      if (connectionState.status === 'authorization-required') eventConnection?.reconnect();
    };
    window.addEventListener('pagehide', event => { if (!event.persisted) pairing.close(); });
  }
  window.addEventListener('pagehide', event => { if (!event.persisted) eventConnection?.stop(); });
  window.addEventListener('pageshow', event => { if (event.persisted) eventConnection?.reconnect(); });
  // Scoped first-run entry for a Host explicitly started in empty local mode.
  // The original login page cannot own an account-free session; this single
  // button activates the Host's local owner and lets the normal first-run guide
  // take over after the auth_change event.
  if (window.__cindyBoot?.localMode === true) {
    const installLocalEntry = () => {
      if (!document.body || document.querySelector('[data-testid=local-mode-entry]')) return;
      const entry = document.createElement('button');
      entry.type = 'button';
      entry.textContent = '进入本地模式（离线）';
      entry.setAttribute('data-testid', 'local-mode-entry');
      entry.style.cssText = 'position:fixed;left:50%;bottom:88px;transform:translateX(-50%);z-index:2147483000;padding:10px 18px;border-radius:999px;border:1px solid #1f2937;background:#1f2937;color:#fff;font-size:14px;cursor:pointer;box-shadow:0 8px 24px rgba(0,0,0,.2)';
      entry.addEventListener('click', async () => {
        entry.disabled = true;
        try {
          await routes.authEnterLocal();
          entry.remove();
        } catch (error) {
          entry.disabled = false;
          entry.textContent = '本地模式启动失败，重试';
          window.__cindyErrors?.push('local-mode-entry: ' + String(error));
        }
      });
      document.body.appendChild(entry);
    };
    // A click before startup auth settles looks like a restored login to the
    // first-run guide. Wait for both its host and the signed-out decision.
    let guideReady = false;
    let authReady = false;
    let offered = false;
    const offer = () => {
      if (!offered && guideReady && authReady) {
        offered = true;
        installLocalEntry();
      }
    };
    routes['setupMigration.host.ready'] = () => {
      guideReady = true;
      offer();
    };
    const initialize = routes.authInitialize;
    routes.authInitialize = async (...args) => {
      const state = await initialize(...args);
      authReady = !state.canEnterApp;
      offer();
      return state;
    };
  }
  // Start event stream immediately on boot
  ensureEventStream();
  void pending;
})();
