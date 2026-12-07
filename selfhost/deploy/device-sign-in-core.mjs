/**
 * Shared, DOM-free helpers for the official mobile confirmation page.
 *
 * The QR fragment is never sent to the server by the browser.  Keeping the
 * decoder here makes the wire format testable without a browser and keeps the
 * page controller small.
 */
export const DESKTOP_QR_HASH_PREFIX = "cindy_desktop=";
export const LEGACY_QR_QUERY_PARAM = "cindy_login";

const BASE64URL = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";

function bytesFromBase64Url(text) {
  const bytes = [];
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

function base64UrlFromBytes(bytes) {
  let out = "";
  for (let index = 0; index < bytes.length; index += 3) {
    const a = bytes[index];
    const b = bytes[index + 1];
    const c = bytes[index + 2];
    out += BASE64URL[a >> 2];
    out += BASE64URL[((a & 3) << 4) | ((b ?? 0) >> 4)];
    if (b !== undefined) out += BASE64URL[((b & 15) << 2) | ((c ?? 0) >> 6)];
    if (c !== undefined) out += BASE64URL[c & 63];
  }
  return out;
}

function utf8Bytes(text) {
  return Array.from(new TextEncoder().encode(text));
}

function utf8Text(bytes) {
  return new TextDecoder().decode(new Uint8Array(bytes));
}

export function decodeDesktopQrPayload(encoded) {
  if (typeof encoded !== "string" || encoded.length < 1 || encoded.length > 2048) return null;
  const bytes = bytesFromBase64Url(encoded);
  if (!bytes) return null;
  let wire;
  try {
    wire = JSON.parse(utf8Text(bytes));
  } catch {
    return null;
  }
  if (!wire || typeof wire !== "object" || wire.v !== 1 || wire.k !== "d") return null;
  if (wire.r !== "cn" && wire.r !== "global") return null;
  if (typeof wire.i !== "string" || !/^[A-Za-z0-9_-]{16,64}$/.test(wire.i)) return null;
  if (typeof wire.t !== "string" || !/^[A-Za-z0-9_-]{32,256}$/.test(wire.t)) return null;
  if (wire.n !== undefined && (typeof wire.n !== "string" || wire.n.length > 64)) return null;
  if (wire.p !== undefined && (typeof wire.p !== "string" || wire.p.length > 16)) return null;
  return {
    kind: "desktop",
    region: wire.r,
    handoffId: wire.i,
    scanToken: wire.t,
    ...(wire.n ? { deviceName: wire.n } : {}),
    ...(wire.p ? { platform: wire.p } : {}),
  };
}

/** Encode the short QR fragment; exported for protocol tests and diagnostics. */
export function encodeDesktopQrPayload(payload) {
  const wire = {
    v: 1,
    k: "d",
    r: payload.region,
    i: payload.handoffId,
    t: payload.scanToken,
    ...(payload.deviceName ? { n: payload.deviceName.slice(0, 64) } : {}),
    ...(payload.platform ? { p: payload.platform.slice(0, 16) } : {}),
  };
  return base64UrlFromBytes(utf8Bytes(JSON.stringify(wire)));
}

/**
 * Parse the two QR generations served by `/device-sign-in/`:
 * - current P0 desktop request in the fragment;
 * - the retained native-app handoff in the legacy query parameter.
 */
export function parseDeviceSignInLocation(location) {
  const hash = typeof location?.hash === "string" ? location.hash.replace(/^#/, "") : "";
  if (hash) {
    const encoded = hash.startsWith(DESKTOP_QR_HASH_PREFIX)
      ? hash.slice(DESKTOP_QR_HASH_PREFIX.length)
      : hash;
    const payload = decodeDesktopQrPayload(encoded);
    return payload ? { kind: "desktop", payload } : { kind: "invalid" };
  }
  const search = typeof location?.search === "string" ? location.search : "";
  if (new URLSearchParams(search).has(LEGACY_QR_QUERY_PARAM)) return { kind: "legacy" };
  return { kind: "none" };
}

export function languageForPayload(payload, navigatorLanguage = "") {
  if (payload?.region === "cn") return "zh";
  if (payload?.region === "global") return "en";
  return String(navigatorLanguage).toLowerCase().startsWith("zh") ? "zh" : "en";
}

const COPY = {
  zh: {
    title: "从手机登录",
    loading: "正在读取登录请求…",
    desktop: "电脑",
    devicePrefix: "电脑：",
    accountPrefix: "当前账号：",
    loginTitle: "登录并确认",
    loginPreamble: "手机网页确认",
    confirmTitle: "确认这台电脑",
    approvedBody: "已允许这台电脑登录。可以回到电脑继续。",
    deniedBody: "已拒绝这次登录请求。电脑不会登录。",
    cancelledBody: "这次登录已取消。电脑不会登录。",
    expiredTitle: "登录请求已过期",
    expiredBody: "请回到电脑刷新二维码后重试。",
    invalidTitle: "无法继续",
    completeTitle: "登录已完成",
    completeBody: "这台电脑已经登录。可以关闭这个页面。",
    missingDevice: "这台电脑",
    unknownAccount: "你的 Cindy 账号",
    footer: "二维码只用于本次登录，确认后立即失效。",
    pending: "等待手机确认",
    claimed: "请确认这次登录",
    approved: "已允许登录",
    collected: "登录已完成",
    denied: "已拒绝这次登录",
    cancelled: "这次登录已取消",
    expired: "登录请求已过期",
    allow: "允许登录",
    reject: "拒绝",
    signIn: "登录",
    email: "邮箱",
    emailPlaceholder: "输入 Cindy 账号邮箱",
    code: "验证码",
    codePlaceholder: "6 位验证码",
    sendCode: "发送验证码",
    resendCode: "重新发送验证码",
    signingIn: "正在登录…",
    confirming: "正在确认…",
    sent: "验证码已发送，请查看邮箱。",
    allowBody: "请确认这是你本人发起的登录。允许后，这台电脑会登录你的 Cindy 账号。",
    signedInAs: "当前账号",
    loginRequired: "先登录你的 Cindy 账号，再确认这台电脑。",
    invalid: "这不是有效的 Cindy 登录二维码。",
    legacy: "请在手机上的自建 Cindy 中打开扫一扫，再扫描这台电脑上的二维码。这个页面不会自动下载软件。",
    noAccount: "这个邮箱还没有 Cindy 账号，请先在电脑上注册或使用其他方式登录。",
    duplicate: "这张二维码已被使用，请回到电脑刷新后重试。",
    alreadyClaimed: "这张二维码已在另一部手机上领取，请回到电脑刷新后重试。",
    network: "连接登录服务失败，请检查网络后重试。",
    unauthorized: "登录已失效，请重新登录。",
    invalidCode: "验证码错误或已过期。",
    rateLimited: "操作过于频繁，请稍后再试。",
    fallback: "操作未完成，请重试。",
    back: "回到电脑刷新二维码",
  },
  en: {
    title: "Sign in from your phone",
    loading: "Reading the sign-in request…",
    desktop: "computer",
    devicePrefix: "Computer: ",
    accountPrefix: "Signed in as: ",
    loginTitle: "Sign in and confirm",
    loginPreamble: "Mobile web confirmation",
    confirmTitle: "Confirm this computer",
    approvedBody: "This computer can finish signing in. Return to the computer.",
    deniedBody: "This sign-in request was rejected. The computer will not sign in.",
    cancelledBody: "This sign-in was cancelled. The computer will not sign in.",
    expiredTitle: "This sign-in request expired",
    expiredBody: "Refresh the QR code on the computer and try again.",
    invalidTitle: "Cannot continue",
    completeTitle: "Sign-in complete",
    completeBody: "This computer is signed in. You can close this page.",
    missingDevice: "This computer",
    unknownAccount: "Your Cindy account",
    footer: "This code works only for this sign-in and expires after confirmation.",
    pending: "Waiting for phone confirmation",
    claimed: "Confirm this sign-in",
    approved: "Sign-in allowed",
    collected: "Sign-in complete",
    denied: "Sign-in was rejected",
    cancelled: "Sign-in was cancelled",
    expired: "This sign-in request expired",
    allow: "Allow sign-in",
    reject: "Reject",
    signIn: "Sign in",
    email: "Email",
    emailPlaceholder: "Your Cindy account email",
    code: "Verification code",
    codePlaceholder: "6-digit code",
    sendCode: "Send code",
    resendCode: "Send another code",
    signingIn: "Signing in…",
    confirming: "Confirming…",
    sent: "Code sent. Check your email.",
    allowBody: "Confirm that you started this sign-in. Allowing it signs this computer in to your Cindy account.",
    signedInAs: "Signed in as",
    loginRequired: "Sign in to your Cindy account before confirming this computer.",
    invalid: "This is not a valid Cindy sign-in QR code.",
    legacy: "Open the self-hosted Cindy app on your phone, choose Scan, and scan the code on this computer. This page will not download software.",
    noAccount: "This email has no Cindy account yet. Create one on the computer or use another sign-in method.",
    duplicate: "This QR code was already used. Refresh the code on the computer and try again.",
    alreadyClaimed: "This QR code was claimed on another phone. Refresh the code on the computer and try again.",
    network: "Could not reach the sign-in service. Check your connection and try again.",
    unauthorized: "The sign-in expired. Sign in again.",
    invalidCode: "The code is incorrect or expired.",
    rateLimited: "Too many attempts. Wait a moment and try again.",
    fallback: "The action did not complete. Try again.",
    back: "Refresh the QR code on the computer",
  },
};

export function copyFor(language) {
  return COPY[language] ?? COPY.en;
}

export function statusLabel(status, language) {
  const copy = copyFor(language);
  return copy[status] ?? copy.fallback;
}

export function errorLabel(code, language) {
  const copy = copyFor(language);
  switch (code) {
    case "INVALID_CODE":
    case "CODE_ATTEMPTS_EXCEEDED":
      return copy.invalidCode;
    case "RATE_LIMITED":
      return copy.rateLimited;
    case "INVALID_QR_LOGIN":
    case "QR_LOGIN_WRONG_CODE":
    case "QR_LOGIN_WEB_REQUIRED":
    case "INVALID_TOKEN":
      return copy.unauthorized;
    case "QR_LOGIN_STATE_CONFLICT":
      return copy.duplicate;
    case "QR_LOGIN_EXPIRED":
      return copy.expired;
    case "SIGNUP_DISABLED":
    case "signup_required":
      return copy.noAccount;
    default:
      return copy.fallback;
  }
}

export class DeviceSignInApi {
  constructor({ fetchImpl = globalThis.fetch, baseUrl = "/api" } = {}) {
    this.fetchImpl = fetchImpl;
    this.baseUrl = baseUrl.replace(/\/+$/, "");
  }

  async request(path, { method = "POST", body, token } = {}) {
    const headers = { Accept: "application/json" };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (token) headers.Authorization = `Bearer ${token}`;
    const response = await this.fetchImpl(this.baseUrl + path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin",
      cache: "no-store",
    });
    let data = {};
    try {
      data = await response.json();
    } catch {
      // Keep the stable fallback code below; a proxy error page is not JSON.
    }
    if (!response.ok) {
      const error = new Error(data?.error?.code || data?.code || "REQUEST_FAILED");
      error.code = data?.error?.code || data?.code || "REQUEST_FAILED";
      error.status = response.status;
      throw error;
    }
    return data;
  }

  inspect(handoffId, scanToken) {
    return this.request(`/auth/desktop-qr/handoffs/${encodeURIComponent(handoffId)}/inspect`, {
      body: { scanToken },
    });
  }

  claim(handoffId, scanToken, token) {
    return this.request(`/auth/desktop-qr/handoffs/${encodeURIComponent(handoffId)}/claim`, {
      body: { scanToken },
      token,
    });
  }

  decide(handoffId, scanToken, approve, token) {
    return this.request(`/auth/desktop-qr/handoffs/${encodeURIComponent(handoffId)}/decision`, {
      body: { scanToken, approve },
      token,
    });
  }

  requestCode(email) {
    return this.request("/auth/email/request-code", { body: { email } });
  }

  verifyCode(email, code, deviceId) {
    return this.request("/auth/email/verify-code", {
      body: {
        email,
        code,
        deviceId,
        clientType: "web",
        capabilities: ["signup_confirmation_v1"],
      },
    });
  }

  me(token) {
    return this.request("/me", { method: "GET", token });
  }
}
