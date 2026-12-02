/**
 * Test-only stubs for the three Electron/desktop services imported by the pinned
 * `apps/desktop/src/main/device-link/relayAccountPreferences.ts`.
 *
 * The build writes this file to those import paths inside the extracted upstream
 * scratch tree, so the discovery smoke executes the real fixed preference client
 * source while a test supplies its account token, chat base URL and fetch.  Nothing
 * here ships with the gateway.
 */
const hosts = (globalThis.__aindyPreferenceHosts ??= new Set());

export function getAccessToken() {
  return globalThis.__aindyClientConfig?.token ?? null;
}

export async function refresh() {
  return false;
}

export function getClientEndpoint(name) {
  if (name !== 'chatApiBaseUrl') return null;
  return globalThis.__aindyClientConfig?.chatBaseUrl ?? null;
}

export function outboundFetch(url, init) {
  try {
    hosts.add(new URL(url).hostname);
  } catch {
    // The client reports the malformed URL itself.
  }
  return fetch(url, init);
}
