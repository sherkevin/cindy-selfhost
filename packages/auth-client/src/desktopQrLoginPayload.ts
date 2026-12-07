import { z } from "zod";

import { authRegionSchema, type AuthRegion } from "./types.js";

/**
 * P0 桌面扫码登录的二维码内容：未登录的电脑出码，手机浏览器打开官方
 * `/device-sign-in/` 网页确认，电脑轮询领取一次性会话。
 *
 * 一次性 scan token 放在 URL **fragment** 里，浏览器不会把它发给服务器；
 * 页面读取后还会用 history.replaceState 从地址栏移除。二维码本身不需要
 * 安装 App，也不需要账号信息。
 */
export const DESKTOP_QR_LOGIN_HASH_PREFIX = "cindy_desktop=";

export interface DesktopQrLoginPayload {
  region: AuthRegion;
  handoffId: string;
  scanToken: string;
  deviceName?: string;
  platform?: string;
}

const wireSchema = z.object({
  v: z.literal(1),
  k: z.literal("d"),
  r: authRegionSchema,
  i: z.string().regex(/^[A-Za-z0-9_-]{16,64}$/),
  t: z.string().regex(/^[A-Za-z0-9_-]{32,256}$/),
  n: z.string().max(64).optional(),
  p: z.string().max(16).optional(),
});

const BASE64URL =
  "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";

function utf8Bytes(text: string): number[] {
  const bytes: number[] = [];
  for (const char of text) {
    const code = char.codePointAt(0)!;
    if (code < 0x80) bytes.push(code);
    else if (code < 0x800) bytes.push(0xc0 | (code >> 6), 0x80 | (code & 63));
    else if (code < 0x10000) {
      bytes.push(0xe0 | (code >> 12), 0x80 | ((code >> 6) & 63), 0x80 | (code & 63));
    } else {
      bytes.push(
        0xf0 | (code >> 18),
        0x80 | ((code >> 12) & 63),
        0x80 | ((code >> 6) & 63),
        0x80 | (code & 63),
      );
    }
  }
  return bytes;
}

function utf8Text(bytes: number[]): string {
  let out = "";
  for (let index = 0; index < bytes.length; ) {
    const byte = bytes[index++]!;
    let code: number;
    if (byte < 0x80) code = byte;
    else if (byte >= 0xf0) {
      code = ((byte & 7) << 18) | ((bytes[index++]! & 63) << 12) | ((bytes[index++]! & 63) << 6) | (bytes[index++]! & 63);
    } else if (byte >= 0xe0) {
      code = ((byte & 15) << 12) | ((bytes[index++]! & 63) << 6) | (bytes[index++]! & 63);
    } else code = ((byte & 31) << 6) | (bytes[index++]! & 63);
    out += String.fromCodePoint(code);
  }
  return out;
}

function toBase64Url(bytes: number[]): string {
  let out = "";
  for (let index = 0; index < bytes.length; index += 3) {
    const a = bytes[index]!;
    const b = bytes[index + 1];
    const c = bytes[index + 2];
    out += BASE64URL[a >> 2];
    out += BASE64URL[((a & 3) << 4) | ((b ?? 0) >> 4)];
    if (b !== undefined) out += BASE64URL[((b & 15) << 2) | ((c ?? 0) >> 6)];
    if (c !== undefined) out += BASE64URL[c & 63];
  }
  return out;
}

function fromBase64Url(text: string): number[] | null {
  const bytes: number[] = [];
  let buffer = 0;
  let bits = 0;
  for (const char of text) {
    const value = BASE64URL.indexOf(char);
    if (value < 0) return null;
    buffer = (buffer << 6) | value;
    bits += 6;
    if (bits >= 8) {
      bits -= 8;
      bytes.push((buffer >> bits) & 0xff);
    }
  }
  return bytes;
}

/** 生成手机扫码后打开的官方网页地址；认证服务 origin 由桌面现有端点决定。 */
export function encodeDesktopQrLoginUrl(
  authBaseUrl: string,
  payload: DesktopQrLoginPayload,
): string {
  const wire = {
    v: 1 as const,
    k: "d" as const,
    r: payload.region,
    i: payload.handoffId,
    t: payload.scanToken,
    ...(payload.deviceName ? { n: payload.deviceName.slice(0, 64) } : {}),
    ...(payload.platform ? { p: payload.platform.slice(0, 16) } : {}),
  };
  const url = new URL("/device-sign-in/", new URL(authBaseUrl).origin);
  url.hash = DESKTOP_QR_LOGIN_HASH_PREFIX + toBase64Url(utf8Bytes(JSON.stringify(wire)));
  return url.toString();
}

/** 供诊断与单测解码；生产桌面端只出码，不在本机打开。 */
export function decodeDesktopQrLoginUrl(text: string): DesktopQrLoginPayload | null {
  let encoded: string | null;
  try {
    const url = new URL(text.trim());
    encoded = url.hash.startsWith("#" + DESKTOP_QR_LOGIN_HASH_PREFIX)
      ? url.hash.slice(1 + DESKTOP_QR_LOGIN_HASH_PREFIX.length)
      : null;
  } catch {
    return null;
  }
  if (!encoded || encoded.length > 2048) return null;
  const bytes = fromBase64Url(encoded);
  if (!bytes) return null;
  let parsed: z.infer<typeof wireSchema>;
  try {
    const result = wireSchema.safeParse(JSON.parse(utf8Text(bytes)));
    if (!result.success) return null;
    parsed = result.data;
  } catch {
    return null;
  }
  return {
    region: parsed.r,
    handoffId: parsed.i,
    scanToken: parsed.t,
    ...(parsed.n ? { deviceName: parsed.n } : {}),
    ...(parsed.p ? { platform: parsed.p } : {}),
  };
}
