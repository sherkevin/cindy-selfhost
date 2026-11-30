// Used by the native JS bundles AND the Node build helpers. No host or storage IO.
function origin(value) {
  if (typeof value !== 'string' || !/^https:\/\//.test(value))
    throw new Error('Native profile expects a canonical HTTPS origin');
  const url = new URL(value);
  if (value !== url.origin || !url.hostname || url.port === '0' || !/^[a-z0-9.:[\]-]+$/i.test(url.hostname) ||
      url.hostname.endsWith('.') || /(?:^|\.)(?:cindy\.app|cindy\.cn|cindy\.com\.cn)$/.test(url.hostname)) {
    throw new Error('Native profile requires a dedicated self-hosted HTTPS origin without a path');
  }
  return url.origin;
}

export function parseNativeEndpointProfile(raw) {
  if (raw?.mode === 'upstream' && Object.keys(raw).length === 1) return null;
  if (!raw || raw.mode !== 'selfhost' || !Object.hasOwn(raw, 'sharedChatOrigin') ||
      Object.keys(raw).some(key => !['mode','cn','global','sharedChatOrigin','useRegionalMirror'].includes(key)) ||
      typeof raw.useRegionalMirror !== 'boolean')
    throw new Error('Invalid native endpoint profile');
  const cn = origin(raw.cn);
  const global = origin(raw.global);
  return Object.freeze({
    cn, global,
    sharedChatOrigin: raw.sharedChatOrigin === null ? null : origin(raw.sharedChatOrigin),
    useRegionalMirror: raw.useRegionalMirror,
  });
}
