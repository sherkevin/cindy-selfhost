import { readFileSync } from 'node:fs';
import { isAbsolute } from 'node:path';
import { Agent, fetch as privateFetch } from 'undici';
import { net } from 'electron';
import { nativeEndpointProfile } from '@cindy/maker-shared/client-endpoints';

let owned: { path: string; ca: Buffer; dispatcher: Agent } | undefined;

/** An explicit, process-local private CA for configured native services only. */
function certificateFor(raw: string | URL) {
  const file = process.env.OPEN_CINDY_DESKTOP_CA_FILE;
  if (!nativeEndpointProfile || !file || !isAbsolute(file)) return undefined;
  let target: URL;
  try { target = new URL(raw); } catch { return undefined; }
  if (!['https:', 'wss:'].includes(target.protocol) || target.username || target.password) return undefined;
  const origin = 'https://' + target.host;
  if (![nativeEndpointProfile.cn, nativeEndpointProfile.global, nativeEndpointProfile.sharedChatOrigin].includes(origin)) return undefined;
  if (owned?.path !== file) {
    const ca = readFileSync(file);
    // Node's TLS verifier still checks certificate chain, expiry, EKU and target hostname/IP.
    owned = { path: file, ca, dispatcher: new Agent({connect:{ca,rejectUnauthorized:true}}) };
  }
  return owned;
}

export function nativeSocketTrust(url: string | URL) {
  const trust = certificateFor(url);
  return trust ? { ca: trust.ca, rejectUnauthorized: true as const } : undefined;
}

/** Retain Electron's normal session and proxy behavior unless the operator selects private PKI. */
export const fetchDesktopService: typeof globalThis.fetch = (input, init) => {
  const raw = typeof input === 'string' || input instanceof URL ? input : input.url;
  const trust = certificateFor(raw);
  if (!trust) return net.fetch(input instanceof URL ? input.href : input, init);
  const request = new Request(input, init);
  // Keep the fetch implementation and its dispatcher on the same Undici version.
  const options: Parameters<typeof privateFetch>[1] = {
    method: request.method,
    headers: Array.from(request.headers.entries()),
    signal: request.signal,
    redirect: 'error',
    dispatcher: trust.dispatcher,
    ...(request.body ? {body: request.body as unknown as AsyncIterable<Uint8Array>, duplex:'half' as const} : {}),
  };
  return privateFetch(request.url, options) as unknown as Promise<Response>;
};

export async function fetchPrivateManifest(url: string, timeoutMs: number) {
  const response = await fetchDesktopService(url, { signal:AbortSignal.timeout(timeoutMs) });
  if (response.status !== 200) {
    await response.body?.cancel();
    return { ok:false as const,detail:'http-' + response.status };
  }
  const reader = response.body?.getReader();
  if (!reader) return {ok:false as const,detail:'empty'};
  const chunks: Buffer[] = [];
  let bytes = 0;
  for (;;) {
    const read = await reader.read();
    if (read.done) break;
    bytes += read.value.byteLength;
    if (bytes > 1024 * 1024) {
      await reader.cancel();
      return {ok:false as const,detail:'oversized'};
    }
    chunks.push(Buffer.from(read.value));
  }
  return {ok:true as const,text:Buffer.concat(chunks).toString('utf8')};
}
