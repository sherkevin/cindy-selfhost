import profileFile from '../../../config/native-endpoint-profile.json';
import { parseNativeEndpointProfile } from './nativeEndpointProfile.mjs';
import type { ClientEndpointMap, ClientEndpointRegion } from './clientEndpointSchema';

/** The build artifact owns these anchors. User data and network responses cannot replace them. */
export const nativeEndpointProfile = parseNativeEndpointProfile(profileFile);

export function nativeManifestBase(region: ClientEndpointRegion): string | null {
  return nativeEndpointProfile ? `${nativeEndpointProfile[region]}/${region}` : null;
}

export function nativeManifestMirror(region: ClientEndpointRegion): string | null {
  return nativeEndpointProfile?.useRegionalMirror
    ? `${nativeEndpointProfile[region]}/mirror/${region}/endpoint.json` : null;
}

export function untrustedNativeEndpoint(region: ClientEndpointRegion, endpoints: ClientEndpointMap): string | null {
  const profile = nativeEndpointProfile;
  if (!profile) return null;
  for (const [key, value] of Object.entries(endpoints)) {
    if (!value) continue;
    // The upstream parser has already enforced field-specific HTTPS/WSS and forbidden credentials.
    const url = new URL(value);
    const serviceOrigin = `https://${url.host}`;
    if (/[\\%\s]/.test(value) || url.search || url.hash || url.pathname.includes('//')) return key;
    if (key === 'chatApiBaseUrl' && profile.sharedChatOrigin === serviceOrigin) continue;
    if (serviceOrigin !== profile[region]) return key;
    // When sharing one reverse proxy the two issuer paths must still be distinct.
    if (profile.cn === profile.global &&
        url.pathname !== `/${region}` && !url.pathname.startsWith(`/${region}/`)) return key;
  }
  return null;
}
