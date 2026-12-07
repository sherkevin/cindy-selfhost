import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

import {
  DeviceSignInApi,
  copyFor,
  decodeDesktopQrPayload,
  encodeDesktopQrPayload,
  errorLabel,
  languageForPayload,
  parseDeviceSignInLocation,
  statusLabel,
} from "../deploy/device-sign-in-core.mjs";

const payload = {
  region: "global",
  handoffId: "A".repeat(24),
  scanToken: "B".repeat(43),
  deviceName: "Workstation",
  platform: "linux",
};

test("the static page contains no credential and loads only same-origin modules", () => {
  const html = fs.readFileSync(new URL("../deploy/device-sign-in.html", import.meta.url), "utf8");
  assert.equal(html.includes("扫码登录"), true);
  assert.equal(html.includes("cindy_desktop="), false);
  assert.equal(html.includes("<script src="), false);
  assert.equal(html.includes('src="/device-sign-in/app.mjs"'), true);
});

test("desktop QR payload round-trips without a server-visible token", () => {
  const encoded = encodeDesktopQrPayload(payload);
  assert.equal(encoded.includes("="), false);
  assert.deepEqual(decodeDesktopQrPayload(encoded), { kind: "desktop", ...payload });

  const location = parseDeviceSignInLocation({
    hash: `#cindy_desktop=${encoded}`,
    search: "",
  });
  assert.equal(location.kind, "desktop");
  assert.equal(location.payload.handoffId, payload.handoffId);
});

test("malformed, unknown-version and legacy locations are distinguished", () => {
  assert.equal(decodeDesktopQrPayload("not-base64url!"), null);
  assert.equal(decodeDesktopQrPayload(encodeDesktopQrPayload(payload).slice(0, -2)), null);
  assert.equal(
    parseDeviceSignInLocation({ hash: "#cindy_desktop=abc", search: "" }).kind,
    "invalid",
  );
  assert.equal(
    parseDeviceSignInLocation({ hash: "", search: "?cindy_login=old" }).kind,
    "legacy",
  );
  assert.equal(parseDeviceSignInLocation({ hash: "", search: "" }).kind, "none");
});

test("language, status and error copy use the request region", () => {
  assert.equal(languageForPayload({ region: "cn" }, "en-US"), "zh");
  assert.equal(languageForPayload({ region: "global" }, "zh-CN"), "en");
  assert.equal(copyFor("zh").allow, "允许登录");
  assert.equal(statusLabel("claimed", "en"), "Confirm this sign-in");
  assert.equal(errorLabel("QR_LOGIN_STATE_CONFLICT", "en"), copyFor("en").duplicate);
  assert.equal(errorLabel("INVALID_CODE", "zh"), copyFor("zh").invalidCode);
});

test("API client sends bearer tokens only in headers and never in URLs", async () => {
  const calls = [];
  const api = new DeviceSignInApi({
    baseUrl: "/api",
    fetchImpl: async (url, init) => {
      calls.push({ url, init });
      return {
        ok: true,
        status: 200,
        async json() {
          return { status: "pending" };
        },
      };
    },
  });
  await api.inspect(payload.handoffId, payload.scanToken);
  await api.claim(payload.handoffId, payload.scanToken, "access-token");
  await api.decide(payload.handoffId, payload.scanToken, true, "access-token");
  await api.me("access-token");

  assert.equal(calls[0].url.includes(payload.scanToken), false);
  assert.deepEqual(JSON.parse(calls[0].init.body), { scanToken: payload.scanToken });
  assert.equal(calls[1].init.headers.Authorization, "Bearer access-token");
  assert.deepEqual(JSON.parse(calls[1].init.body), { scanToken: payload.scanToken });
  assert.deepEqual(JSON.parse(calls[2].init.body), {
    scanToken: payload.scanToken,
    approve: true,
  });
  assert.equal(calls[3].url, "/api/me");
  assert.equal(calls[3].init.method, "GET");
  assert.equal(calls[3].init.headers.Authorization, "Bearer access-token");
});

test("API client keeps server error codes for the page controller", async () => {
  const api = new DeviceSignInApi({
    baseUrl: "/api",
    fetchImpl: async () => ({
      ok: false,
      status: 409,
      async json() {
        return { error: { code: "QR_LOGIN_STATE_CONFLICT" } };
      },
    }),
  });
  await assert.rejects(
    () => api.claim("id", "scan", "token"),
    (error) => error.status === 409 && error.code === "QR_LOGIN_STATE_CONFLICT",
  );
});
