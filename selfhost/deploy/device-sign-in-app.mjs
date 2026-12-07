import {
  DeviceSignInApi,
  copyFor,
  errorLabel,
  languageForPayload,
  parseDeviceSignInLocation,
} from "./core.mjs";

const REQUEST_KEY = "cindy.deviceSignIn.request.v1";
const TOKEN_KEY = "cindy.deviceSignIn.accessToken.v1";
const DEVICE_KEY = "cindy.deviceSignIn.deviceId.v1";
const CLAIM_PREFIX = "cindy.deviceSignIn.claimed.v1.";

const $ = (id) => document.getElementById(id);
const views = ["loading", "invalid", "legacy", "login", "confirm", "done"].map((name) => ({
  name,
  node: $(`view-${name}`),
}));

const memory = new Map();

function storageGet(storage, key) {
  try {
    return storage?.getItem(key) ?? memory.get(`${storage === sessionStorage ? "s" : "l"}:${key}`) ?? null;
  } catch {
    return memory.get(`${storage === sessionStorage ? "s" : "l"}:${key}`) ?? null;
  }
}

function storageSet(storage, key, value) {
  try {
    storage?.setItem(key, value);
  } catch {
    // Private browsing may disable storage; the in-memory copy still keeps this tab usable.
  }
  memory.set(`${storage === sessionStorage ? "s" : "l"}:${key}`, value);
}

function storageRemove(storage, key) {
  try {
    storage?.removeItem(key);
  } catch {
    // Ignore storage policy failures.
  }
  memory.delete(`${storage === sessionStorage ? "s" : "l"}:${key}`);
}

function readRequest() {
  const raw = storageGet(sessionStorage, REQUEST_KEY);
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw);
    return parsed?.kind === "desktop" && parsed.handoffId && parsed.scanToken ? parsed : null;
  } catch {
    return null;
  }
}

function showView(name) {
  for (const view of views) view.node.hidden = view.name !== name;
}

function setStatus(node, text, error = false) {
  node.textContent = text;
  node.classList.toggle("error", error);
}

function randomDeviceId() {
  try {
    if (crypto.randomUUID) return crypto.randomUUID();
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    return Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
  } catch {
    return `web-${Date.now()}-${Math.random().toString(36).slice(2)}`;
  }
}

function webDeviceId() {
  let deviceId = storageGet(localStorage, DEVICE_KEY);
  if (!deviceId) {
    deviceId = randomDeviceId();
    storageSet(localStorage, DEVICE_KEY, deviceId);
  }
  return deviceId;
}

function claimKey(payload) {
  return `${CLAIM_PREFIX}${payload.handoffId}`;
}

function notify(message, error = false) {
  const node = $("login-status");
  setStatus(node, message, error);
}

function setButtonBusy(button, busy, busyLabel) {
  if (!button) return;
  if (busy && busyLabel) {
    if (!button.dataset.label) button.dataset.label = button.textContent || "";
    button.textContent = busyLabel;
  } else if (!busy && button.dataset.label) {
    button.textContent = button.dataset.label;
    delete button.dataset.label;
  }
  button.disabled = busy;
}

async function main() {
  const parsed = parseDeviceSignInLocation(window.location);
  const stored = readRequest();
  let payload = null;
  let copy = copyFor(navigator.language || "en");

  if (parsed.kind === "legacy") {
    const legacyCopy = copyFor("zh");
    $("legacy-title").textContent = legacyCopy.title;
    $("legacy-body").textContent = legacyCopy.legacy;
    document.documentElement.lang = "zh-CN";
    try {
      history.replaceState({}, "", "/device-sign-in/");
    } catch {
      // The query token is still never sent to a third-party origin.
    }
    showView("legacy");
    return;
  }
  if (parsed.kind === "invalid") {
    const invalidCopy = copyFor(navigator.language || "en");
    $("invalid-title").textContent = invalidCopy.invalidTitle;
    $("invalid-body").textContent = invalidCopy.invalid;
    showView("invalid");
    return;
  }
  if (parsed.kind === "desktop") {
    payload = parsed.payload;
    storageSet(sessionStorage, REQUEST_KEY, JSON.stringify(payload));
    // Do not leave the opaque scan token in the visible address bar or in a
    // copied URL.  The request is restored from this tab's sessionStorage.
    try {
      history.replaceState({}, "", "/device-sign-in/");
    } catch {
      // A restrictive WebView may reject history replacement; the fragment is
      // still never sent to the server.
    }
  } else if (stored) {
    payload = stored;
  }

  if (!payload) {
    const invalidCopy = copyFor(navigator.language || "en");
    $("invalid-title").textContent = invalidCopy.invalidTitle;
    $("invalid-body").textContent = invalidCopy.invalid;
    showView("invalid");
    return;
  }

  const language = languageForPayload(payload, navigator.language || "en");
  copy = copyFor(language);
  document.documentElement.lang = language === "zh" ? "zh-CN" : "en";
  applyCopy(copy, payload);

  const api = new DeviceSignInApi();
  let account = null;
  let accessToken = storageGet(sessionStorage, TOKEN_KEY);
  let codeRequested = false;

  function applyCopy(text, request) {
    document.title = `Cindy · ${text.title}`;
    $("loading-text").textContent = text.loading;
    $("invalid-title").textContent = text.invalidTitle;
    $("invalid-body").textContent = text.invalid;
    $("legacy-title").textContent = text.title;
    $("legacy-body").textContent = text.legacy;
    $("login-preamble").textContent = text.loginPreamble;
    $("login-title").textContent = text.loginTitle;
    $("login-intro").textContent = text.loginRequired;
    $("email-label").textContent = text.email;
    $("email").placeholder = text.emailPlaceholder;
    $("code-label").textContent = text.code;
    $("code").placeholder = text.codePlaceholder;
    $("send-code").textContent = text.sendCode;
    $("resend-code").textContent = text.resendCode;
    $("login-submit").textContent = text.signIn;
    $("confirm-eyebrow").textContent = text.loginPreamble;
    $("confirm-title").textContent = text.confirmTitle;
    $("confirm-body").textContent = text.allowBody;
    $("confirm-allow").textContent = text.allow;
    $("confirm-reject").textContent = text.reject;
    $("footer-note").textContent = text.footer;
    const region = $("region-label");
    region.hidden = false;
    region.textContent = request.region === "cn" ? "CN" : "Global";
  }

  function showLogin() {
    setStatus($("login-status"), "");
    $("login-form").hidden = false;
    $("email").disabled = false;
    $("send-code").disabled = false;
    $("code-block").hidden = !codeRequested;
    showView("login");
    if (!codeRequested) $("email").focus();
  }

  function showDone(title, body, hint = "") {
    $("done-title").textContent = title;
    $("done-body").textContent = body;
    $("done-hint").textContent = hint;
    storageRemove(sessionStorage, REQUEST_KEY);
    storageRemove(sessionStorage, TOKEN_KEY);
    storageRemove(sessionStorage, claimKey(payload));
    showView("done");
  }

  function accountLabel() {
    return account?.email || account?.displayName || copy.unknownAccount;
  }

  function showConfirm() {
    $("confirm-device").textContent = `${copy.devicePrefix}${payload.deviceName || copy.missingDevice}`;
    $("confirm-account").textContent = `${copy.accountPrefix}${accountLabel()}`;
    setStatus($("confirm-status"), "");
    $("confirm-allow").disabled = false;
    $("confirm-reject").disabled = false;
    showView("confirm");
    $("confirm-allow").focus();
  }

  async function inspect() {
    showView("loading");
    try {
      return await api.inspect(payload.handoffId, payload.scanToken);
    } catch (error) {
      if (error?.code === "INVALID_QR_LOGIN" || error?.code === "QR_LOGIN_WRONG_CODE") {
        $("invalid-title").textContent = copy.invalidTitle;
        $("invalid-body").textContent = copy.invalid;
        showView("invalid");
        return null;
      }
      showDone(copy.network, copy.network, "");
      return null;
    }
  }

  async function restoreAccount() {
    if (!accessToken) return null;
    try {
      const me = await api.me(accessToken);
      account = me?.membership ?? null;
      return account;
    } catch (error) {
      if (error?.status === 401 || error?.code === "INVALID_TOKEN") {
        accessToken = null;
        storageRemove(sessionStorage, TOKEN_KEY);
        return null;
      }
      throw error;
    }
  }

  async function claim() {
    if (storageGet(sessionStorage, claimKey(payload)) && accessToken) {
      showConfirm();
      return;
    }
    if (storageGet(sessionStorage, claimKey(payload))) {
      storageRemove(sessionStorage, claimKey(payload));
    }
    try {
      await api.claim(payload.handoffId, payload.scanToken, accessToken);
      storageSet(sessionStorage, claimKey(payload), "1");
      showConfirm();
    } catch (error) {
      if (error?.status === 401 || error?.code === "INVALID_TOKEN") {
        accessToken = null;
        storageRemove(sessionStorage, TOKEN_KEY);
        showLogin();
        notify(copy.unauthorized, true);
        return;
      }
      if (error?.code === "QR_LOGIN_STATE_CONFLICT") {
        showDone(copy.duplicate, copy.duplicate, copy.back);
        return;
      }
      if (error?.code === "QR_LOGIN_EXPIRED") {
        showDone(copy.expiredTitle, copy.expiredBody, copy.back);
        return;
      }
      notify(errorLabel(error?.code, language), true);
      showLogin();
    }
  }

  async function sendCode() {
    const email = $("email").value.trim();
    if (!email) {
      notify(copy.emailPlaceholder, true);
      $("email").focus();
      return;
    }
    setButtonBusy($("send-code"), true, copy.signingIn);
    notify("");
    try {
      await api.requestCode(email);
      codeRequested = true;
      $("email").disabled = true;
      $("code-block").hidden = false;
      $("code").focus();
      notify(copy.sent);
      $("login-submit").disabled = false;
    } catch (error) {
      setStatus($("login-status"), errorLabel(error?.code, language), true);
    } finally {
      setButtonBusy($("send-code"), false);
    }
  }

  async function submitLogin(event) {
    event.preventDefault();
    const email = $("email").value.trim();
    const code = $("code").value.trim();
    if (!email || !/^\d{6}$/.test(code)) {
      notify(copy.invalidCode, true);
      return;
    }
    setButtonBusy($("login-submit"), true, copy.signingIn);
    notify("");
    try {
      const outcome = await api.verifyCode(email, code, webDeviceId());
      if (outcome?.status !== "ok" || !outcome.accessToken) {
        if (outcome?.status === "signup_required") {
          notify(copy.noAccount, true);
        } else {
          notify(copy.fallback, true);
        }
        return;
      }
      accessToken = outcome.accessToken;
      storageSet(sessionStorage, TOKEN_KEY, accessToken);
      account = outcome.membership ?? null;
      await claim();
    } catch (error) {
      notify(errorLabel(error?.code, language), true);
    } finally {
      setButtonBusy($("login-submit"), false);
    }
  }

  async function decide(approve) {
    $("confirm-allow").disabled = true;
    $("confirm-reject").disabled = true;
    setStatus($("confirm-status"), copy.confirming);
    try {
      await api.decide(payload.handoffId, payload.scanToken, approve, accessToken);
      if (approve) {
        showDone(copy.approved, copy.approvedBody, "");
      } else {
        showDone(copy.denied, copy.deniedBody, "");
      }
    } catch (error) {
      if (error?.code === "QR_LOGIN_EXPIRED") {
        showDone(copy.expiredTitle, copy.expiredBody, copy.back);
        return;
      }
      setStatus($("confirm-status"), errorLabel(error?.code, language), true);
      $("confirm-allow").disabled = false;
      $("confirm-reject").disabled = false;
    }
  }

  $("send-code").addEventListener("click", () => void sendCode());
  $("resend-code").addEventListener("click", () => void sendCode());
  $("login-form").addEventListener("submit", (event) => void submitLogin(event));
  $("confirm-allow").addEventListener("click", () => void decide(true));
  $("confirm-reject").addEventListener("click", () => void decide(false));

  const info = await inspect();
  if (!info) return;
  const status = info.status;

  if (status === "pending") {
    if (accessToken) {
      try {
        await restoreAccount();
      } catch {
        showDone(copy.network, copy.network, "");
        return;
      }
    }
    if (accessToken && account) {
      await claim();
    } else {
      showLogin();
    }
    return;
  }
  if (status === "claimed") {
    if (storageGet(sessionStorage, claimKey(payload))) {
      if (accessToken) {
        try {
          await restoreAccount();
        } catch {
          showDone(copy.network, copy.network, "");
          return;
        }
      }
      if (accessToken && account) showConfirm();
      else showLogin();
    } else {
      showDone(copy.alreadyClaimed, copy.alreadyClaimed, copy.back);
    }
    return;
  }
  if (status === "approved") {
    showDone(copy.approved, copy.approvedBody, "");
    return;
  }
  if (status === "collected") {
    showDone(copy.completeTitle, copy.completeBody, "");
    return;
  }
  if (status === "denied") {
    showDone(copy.denied, copy.deniedBody, copy.back);
    return;
  }
  if (status === "cancelled") {
    showDone(copy.cancelled, copy.cancelledBody, copy.back);
    return;
  }
  showDone(copy.expiredTitle, copy.expiredBody, copy.back);
}

void main();
