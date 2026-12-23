/**
 * Production POST SSE streaming client for `POST /api/copilot/chat/stream`.
 *
 * Uses native `fetch` + `ReadableStream` + `TextDecoder` (not GET-only `EventSource`)
 * with proper cross-chunk framing (`\n\n`) and `AbortController` cancellation.
 */
import type {
  CopilotCardPayload,
  CopilotChatRequest,
  CopilotDeltaEvent,
  CopilotDoneEvent,
  CopilotErrorEvent,
  CopilotStatusEvent,
  QuotaEventPayload,
} from "@/types/api";
import { api, notifyUnauthorized, refreshSessionSingleFlight } from "@/lib/api";
import { loadAuthToken } from "@/lib/storage";

const API_BASE: string = import.meta.env.VITE_API_BASE_URL ?? "";

export interface CopilotStreamCallbacks {
  onStatus?: (event: CopilotStatusEvent) => void;
  onDelta?: (event: CopilotDeltaEvent) => void;
  onCard?: (event: CopilotCardPayload) => void;
  onQuota?: (event: QuotaEventPayload) => void;
  onDone?: (event: CopilotDoneEvent) => void;
  onError?: (event: CopilotErrorEvent) => void;
}

function parseFrame(rawFrame: string): { event: string; data: unknown } | null {
  const trimmed = rawFrame.trim();
  if (!trimmed) return null;

  let eventName = "message";
  const dataLines: string[] = [];

  for (const line of trimmed.split("\n")) {
    if (line.startsWith(":")) continue; // SSE comment / keep-alive
    if (line.startsWith("event:")) {
      eventName = line.slice(6).trim();
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice(5).trimStart());
    }
  }

  if (dataLines.length === 0) return null;
  const rawData = dataLines.join("\n");
  try {
    return { event: eventName, data: JSON.parse(rawData) as unknown };
  } catch {
    return null;
  }
}

function dispatchFrame(
  frame: { event: string; data: unknown },
  callbacks: CopilotStreamCallbacks,
): void {
  switch (frame.event) {
    case "status":
      callbacks.onStatus?.(frame.data as CopilotStatusEvent);
      break;
    case "delta":
      callbacks.onDelta?.(frame.data as CopilotDeltaEvent);
      break;
    case "card":
      callbacks.onCard?.(frame.data as CopilotCardPayload);
      break;
    case "quota":
      callbacks.onQuota?.(frame.data as QuotaEventPayload);
      break;
    case "done":
      callbacks.onDone?.(frame.data as CopilotDoneEvent);
      break;
    case "error":
      callbacks.onError?.(frame.data as CopilotErrorEvent);
      break;
    default:
      break;
  }
}

function parseHttpError(status: number, bodyText: string): CopilotErrorEvent {
  let detail: unknown = null;
  try {
    const parsed = JSON.parse(bodyText) as { detail?: unknown };
    detail = parsed.detail ?? parsed;
  } catch {
    detail = null;
  }

  if (detail && typeof detail === "object") {
    const obj = detail as Record<string, unknown>;
    const code =
      typeof obj.code === "string"
        ? obj.code
        : status === 429
          ? "rate_limited"
          : "http_error";
    const message =
      typeof obj.message === "string" && obj.message.trim()
        ? obj.message
        : status === 429
          ? "请求过于频繁，请稍后再试，本次未扣除点数。"
          : "服务暂时不可用，本次未扣除任何免费次数或点数，请稍后重试。";
    const errorCode =
      typeof obj.error_code === "string"
        ? obj.error_code
        : status === 402
          ? "INSUFFICIENT_CREDITS"
          : undefined;
    return {
      code,
      error_code: errorCode,
      status,
      message,
      reason: typeof obj.reason === "string" ? obj.reason : undefined,
      credits: typeof obj.credits === "number" ? obj.credits : undefined,
      required_credits:
        typeof obj.required_credits === "number" ? obj.required_credits : undefined,
      free_daily_advanced_remaining:
        typeof obj.free_daily_advanced_remaining === "number"
          ? obj.free_daily_advanced_remaining
          : undefined,
      daily_llm_calls:
        typeof obj.daily_llm_calls === "number" ? obj.daily_llm_calls : undefined,
      daily_quota_limit:
        typeof obj.daily_quota_limit === "number" ? obj.daily_quota_limit : undefined,
    };
  }

  if (status === 429) {
    return {
      code: "rate_limited",
      status: 429,
      message: "请求过于频繁，请稍后再试，本次未扣除点数。",
    };
  }

  return {
    code: "http_error",
    status,
    message:
      typeof detail === "string" && detail.trim()
        ? detail
        : "服务暂时不可用，本次未扣除任何免费次数或点数，请稍后重试。",
  };
}

export async function streamCopilotChat(
  req: CopilotChatRequest,
  callbacks: CopilotStreamCallbacks,
  signal?: AbortSignal,
): Promise<void> {
  if (signal?.aborted) return;
  const controller = new AbortController();
  const cancel = () => controller.abort();
  signal?.addEventListener("abort", cancel, { once: true });
  const timeout = window.setTimeout(cancel, 120_000);
  try {
    await readChatStream(req, callbacks, controller.signal);
    if (controller.signal.aborted && !signal?.aborted) {
      callbacks.onError?.({ code: "timeout", status: 504, message: "等待回复超时，请检查网络和会话记录后重试。" });
    }
  } finally {
    window.clearTimeout(timeout);
    signal?.removeEventListener("abort", cancel);
  }
}

async function readChatStream(
  req: CopilotChatRequest,
  callbacks: CopilotStreamCallbacks,
  signal: AbortSignal,
  retried = false,
): Promise<void> {
  let resp: Response;
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Accept: "text/event-stream",
  };
  const token = loadAuthToken();
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  try {
    resp = await fetch(`${API_BASE}/api/copilot/chat/stream`, {
      method: "POST",
      headers,
      body: JSON.stringify(req),
      credentials: "include",
      signal,
    });
  } catch (err) {
    if ((err as { name?: string })?.name === "AbortError") {
      return;
    }
    callbacks.onError?.({
      code: "network_error",
      status: 0,
      message: "网络连接中断，本次未扣除任何免费次数或点数，请稍后重试。",
    });
    return;
  }

  if (!resp.ok) {
    if (resp.status === 401) {
      if (!retried) {
        try {
          const refreshed = await refreshSessionSingleFlight();
          if (signal.aborted) return;
          if (refreshed) return readChatStream(req, callbacks, signal, true);
        } catch {
          if (!signal.aborted) callbacks.onError?.({
            code: "network_error", status: 0, message: "暂时无法刷新登录状态，请稍后重试。",
          });
          return;
        }
      }
      notifyUnauthorized();
      callbacks.onError?.({
        code: "unauthorized",
        status: 401,
        message: "登录状态已失效，请重新登录。",
      });
      return;
    }
    let text = "";
    try {
      text = await resp.text();
    } catch {
      text = "";
    }
    if (!signal.aborted) callbacks.onError?.(parseHttpError(resp.status, text));
    return;
  }

  if (!resp.body) {
    callbacks.onError?.({
      code: "stream_unavailable",
      status: 0,
      message: "未能建立实时对话连接，本次未扣除任何免费次数或点数，请重试。",
    });
    return;
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (signal.aborted) return;
      // Normalize after joining: CR and LF can arrive in separate chunks.
      buffer = (buffer + decoder.decode(value, { stream: !done })).replace(/\r\n/g, "\n");
      const frames = buffer.split("\n\n");
      buffer = done ? "" : frames.pop() ?? "";
      for (const rawFrame of frames) {
        const parsed = parseFrame(rawFrame);
        if (!parsed) continue;
        dispatchFrame(parsed, callbacks);
        if (parsed.event === "done" || parsed.event === "error") return;
      }
      if (done) {
        callbacks.onError?.({ code: "incomplete_stream", status: 0, message: "回复未完整送达，请检查会话记录后重试。" });
        return;
      }
    }
  } catch (err) {
    if ((err as { name?: string })?.name === "AbortError") {
      return;
    }
    callbacks.onError?.({
      code: "network_error",
      status: 0,
      message: "回复传输中断，请检查会话记录后重试。",
    });
  } finally {
    try {
      await reader.cancel();
    } catch {
      // Ignore cancel errors on already-closed stream
    }
  }
}

export const getSkillGap = api.getSkillGap;
export const getCopilotSession = api.getCopilotSession;
