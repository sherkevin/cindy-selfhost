export function parseNativeEndpointProfile(value: unknown): Readonly<{
  cn: string;
  global: string;
  sharedChatOrigin: string | null;
  useRegionalMirror: boolean;
}> | null;
