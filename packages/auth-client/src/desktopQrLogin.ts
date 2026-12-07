import { z } from "zod";

import {
  AuthApiError,
  authRequestId,
  retryAfterDeadline,
  type AuthFetch,
  type AuthFetchResponse,
} from "./client.js";
import { authRegionSchema, loginOutcomeSchema } from "./types.js";

/**
 * P0 桌面扫码登录（`/api/auth/desktop-qr/handoffs`）。
 *
 * 这条流与上游 v0.1.150 的 `CindyAuthClient` 保持独立：未登录的电脑创建请求，
 * 手机网页确认，电脑用本进程内的 pollSecret 领取一次性会话。独立客户端让原版
 * auth-client 的 wire 快照继续保持可核对，也避免把 P0 专用状态塞进共用的
 * 登录状态机。桌面主进程只把公开的二维码 payload 和状态投影给 renderer。
 */
export const desktopQrHandoffCreatedSchema = z.object({
  handoffId: z.string().min(1),
  scanToken: z.string().min(1),
  expiresAt: z.string().min(1),
  region: authRegionSchema,
});
export type DesktopQrHandoffCreated = z.infer<typeof desktopQrHandoffCreatedSchema>;

export const desktopQrPollSchema = z.discriminatedUnion("status", [
  z.object({ status: z.literal("pending"), expiresAt: z.string().min(1) }),
  z.object({ status: z.literal("claimed"), expiresAt: z.string().min(1) }),
  z.object({ status: z.literal("denied") }),
  z.object({ status: z.literal("cancelled") }),
  z.object({ status: z.literal("expired") }),
  z.object({ status: z.literal("approved"), outcome: loginOutcomeSchema }),
]);
export type DesktopQrPoll = z.infer<typeof desktopQrPollSchema>;

export const desktopQrInspectSchema = z.union([
  z.object({
    status: z.enum(["pending", "claimed", "approved", "denied", "cancelled", "collected"]),
    expiresAt: z.string().min(1),
    region: authRegionSchema,
    deviceName: z.string().optional(),
    platform: z.string().optional(),
  }),
  z.object({ status: z.literal("expired"), expiresAt: z.string().min(1), region: authRegionSchema }),
]);
export type DesktopQrInspect = z.infer<typeof desktopQrInspectSchema>;

export interface DesktopQrLoginClientOptions {
  baseUrl: string;
  deviceId: string;
  clientType: "desktop" | "web";
  fetch: AuthFetch;
  timeoutMs?: number;
}

const errorResponseSchema = z.object({
  error: z.object({ code: z.string().optional(), message: z.string().optional() }).optional(),
  code: z.string().optional(),
  message: z.string().optional(),
});

function safeServerCode(data: unknown): string | undefined {
  const parsed = errorResponseSchema.safeParse(data);
  const code = parsed.success ? (parsed.data.error?.code ?? parsed.data.code) : undefined;
  return code && /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(code) ? code : undefined;
}

/** Platform-neutral client for the one-time desktop QR handoff endpoints. */
export class DesktopQrLoginClient {
  private readonly baseUrl: string;
  private readonly timeoutMs: number;

  constructor(private readonly options: DesktopQrLoginClientOptions) {
    let baseUrl = options.baseUrl;
    while (baseUrl.endsWith("/")) baseUrl = baseUrl.slice(0, -1);
    this.baseUrl = baseUrl;
    this.timeoutMs = options.timeoutMs ?? 15_000;
  }

  private async request<T>(
    path: string,
    schema: z.ZodType<T>,
    body?: unknown,
    requestOptions: { token?: string; timeoutMs?: number; signal?: AbortSignal } = {},
  ): Promise<T> {
    const timeoutMs = requestOptions.timeoutMs ?? this.timeoutMs;
    const controller = new AbortController();
    const timer = timeoutMs > 0 ? setTimeout(() => controller.abort(), timeoutMs) : undefined;
    const external = requestOptions.signal;
    const forwardAbort = () => controller.abort();
    if (external?.aborted) controller.abort();
    else external?.addEventListener("abort", forwardAbort, { once: true });

    try {
      let response: AuthFetchResponse;
      try {
        response = await this.options.fetch(this.baseUrl + path, {
          method: body === undefined ? "GET" : "POST",
          headers: {
            "Content-Type": "application/json",
            ...(requestOptions.token ? { Authorization: `Bearer ${requestOptions.token}` } : {}),
          },
          ...(body === undefined ? {} : { body: JSON.stringify(body) }),
          ...(timeoutMs > 0 || external ? { signal: controller.signal } : {}),
        });
      } catch (error) {
        const aborted = error instanceof Error && error.name === "AbortError";
        throw new AuthApiError(
          !aborted ? "NETWORK_ERROR" : external?.aborted ? "USER_CANCELLED" : "REQUEST_TIMEOUT",
          0,
          aborted ? "Desktop QR request was interrupted" : "Desktop QR network request failed",
        );
      }

      const retryAt =
        response.status === 429 || response.status === 503
          ? retryAfterDeadline(response)
          : undefined;
      const requestId = authRequestId(response);
      let data: unknown;
      try {
        data = await response.json();
      } catch (error) {
        if (error instanceof Error && error.name === "AbortError") {
          throw new AuthApiError(
            external?.aborted ? "USER_CANCELLED" : "REQUEST_TIMEOUT",
            0,
            "Desktop QR response was interrupted",
          );
        }
        throw new AuthApiError(
          "INVALID_RESPONSE",
          response.status,
          "Desktop QR server returned invalid JSON",
          retryAt,
          undefined,
          requestId,
        );
      }

      if (!response.ok) {
        const serverCode = safeServerCode(data);
        const code =
          response.status === 429 ? "RATE_LIMITED" : (serverCode ?? "AUTH_REQUEST_FAILED");
        const parsed = errorResponseSchema.safeParse(data);
        throw new AuthApiError(
          code,
          response.status,
          parsed.success
            ? (parsed.data.error?.message ?? parsed.data.message ?? "Desktop QR request failed")
            : "Desktop QR request failed",
          retryAt,
          response.status === 429 ? serverCode : undefined,
          requestId,
        );
      }

      const parsed = schema.safeParse(data);
      if (!parsed.success) {
        throw new AuthApiError(
          "INVALID_RESPONSE",
          response.status,
          "Desktop QR server response did not match the client contract",
          undefined,
          undefined,
          requestId,
        );
      }
      return parsed.data;
    } finally {
      if (timer !== undefined) clearTimeout(timer);
      external?.removeEventListener("abort", forwardAbort);
    }
  }

  createDesktopQrHandoff(input: {
    pollSecretHash: string;
    deviceName?: string;
    platform?: string;
  }): Promise<DesktopQrHandoffCreated> {
    return this.request("/api/auth/desktop-qr/handoffs", desktopQrHandoffCreatedSchema, {
      pollSecretHash: input.pollSecretHash,
      deviceId: this.options.deviceId,
      clientType: this.options.clientType,
      ...(input.deviceName ? { deviceName: input.deviceName.slice(0, 64) } : {}),
      ...(input.platform ? { platform: input.platform.slice(0, 16) } : {}),
    });
  }

  inspectDesktopQrHandoff(handoffId: string, scanToken: string): Promise<DesktopQrInspect> {
    return this.request(
      `/api/auth/desktop-qr/handoffs/${encodeURIComponent(handoffId)}/inspect`,
      desktopQrInspectSchema,
      { scanToken },
    );
  }

  claimDesktopQrHandoff(
    accessToken: string,
    handoffId: string,
    scanToken: string,
  ): Promise<{ status: "claimed"; expiresAt: string }> {
    return this.request(
      `/api/auth/desktop-qr/handoffs/${encodeURIComponent(handoffId)}/claim`,
      z.object({ status: z.literal("claimed"), expiresAt: z.string().min(1) }),
      { scanToken },
      { token: accessToken },
    );
  }

  async decideDesktopQrHandoff(
    accessToken: string,
    handoffId: string,
    scanToken: string,
    approve: boolean,
  ): Promise<void> {
    await this.request(
      `/api/auth/desktop-qr/handoffs/${encodeURIComponent(handoffId)}/decision`,
      z.object({ status: z.enum(["approved", "denied"]) }),
      { scanToken, approve },
      { token: accessToken },
    );
  }

  pollDesktopQrHandoff(
    handoffId: string,
    pollSecret: string,
    options: { signal?: AbortSignal } = {},
  ): Promise<DesktopQrPoll> {
    return this.request(
      `/api/auth/desktop-qr/handoffs/${encodeURIComponent(handoffId)}/poll`,
      desktopQrPollSchema,
      { pollSecret },
      { timeoutMs: 15_000, signal: options.signal },
    );
  }

  async cancelDesktopQrHandoff(handoffId: string, pollSecret: string): Promise<void> {
    await this.request(
      `/api/auth/desktop-qr/handoffs/${encodeURIComponent(handoffId)}/cancel`,
      z.object({ status: z.enum(["cancelled", "denied", "expired"]) }),
      { pollSecret },
    );
  }
}
