import type {
  AuthResponse,
  ConversationDetail,
  ConversationSummary,
  MessageStatusResponse,
  MessageSubmissionResponse,
  ThinkingLevel,
  UpdateThinkingLevelResponse,
  UserProfile,
} from "../types/api";

export const DEFAULT_REQUEST_TIMEOUT_MS = 15000;

export class ApiError extends Error {
  status: number;
  isNetworkError: boolean;
  isTimeout: boolean;
  retryAfterSeconds: number | null;

  constructor(
    message: string,
    status: number,
    isNetworkError = false,
    options: { isTimeout?: boolean; retryAfterSeconds?: number | null } = {}
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.isNetworkError = isNetworkError;
    this.isTimeout = options.isTimeout ?? false;
    this.retryAfterSeconds = options.retryAfterSeconds ?? null;
  }
}

const API_BASE = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/+$/, "");

function parseRetryAfterSeconds(headerValue: string | null): number | null {
  if (!headerValue) return null;
  const parsed = Number.parseInt(headerValue.trim(), 10);
  if (Number.isFinite(parsed) && parsed > 0) {
    return parsed;
  }
  return null;
}

async function request<T>(
  path: string,
  options: {
    method?: string;
    token?: string | null;
    body?: unknown;
    timeoutMs?: number;
  } = {}
): Promise<T> {
  const headers: Record<string, string> = {
    Accept: "application/json",
  };
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }
  if (options.token) {
    headers["Authorization"] = `Bearer ${options.token}`;
  }

  const timeoutMs = options.timeoutMs ?? DEFAULT_REQUEST_TIMEOUT_MS;
  const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  let didTimeout = false;
  const timeoutId =
    controller && timeoutMs > 0
      ? window.setTimeout(() => {
          didTimeout = true;
          controller.abort();
        }, timeoutMs)
      : null;

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      method: options.method ?? "GET",
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      signal: controller?.signal,
    });
  } catch (err) {
    const isAbort =
      didTimeout || (err instanceof Error && err.name === "AbortError");
    if (isAbort) {
      throw new ApiError(
        "The request timed out. Please check your connection and try again.",
        0,
        true,
        { isTimeout: true }
      );
    }
    throw new ApiError(
      "Unable to reach the server. Please check your connection and try again.",
      0,
      true
    );
  } finally {
    if (timeoutId !== null) {
      window.clearTimeout(timeoutId);
    }
  }

  let data: unknown = null;
  try {
    data = await response.json();
  } catch {
    // Non-JSON error body
  }

  if (!response.ok) {
    const detail =
      typeof data === "object" &&
      data !== null &&
      "detail" in data &&
      typeof (data as { detail: unknown }).detail === "string"
        ? (data as { detail: string }).detail
        : `Request failed with status ${response.status}`;
    const retryAfterSeconds = parseRetryAfterSeconds(
      response.headers?.get?.("Retry-After") ?? null
    );
    throw new ApiError(detail, response.status, false, { retryAfterSeconds });
  }

  return data as T;
}

export const apiClient = {
  authenticateTelegram(initData: string): Promise<AuthResponse> {
    return request<AuthResponse>("/api/auth/telegram", {
      method: "POST",
      body: { init_data: initData },
    });
  },

  getMe(token: string): Promise<UserProfile> {
    return request<UserProfile>("/api/auth/me", { token });
  },

  updateDefaultThinkingLevel(
    token: string,
    thinkingLevel: ThinkingLevel
  ): Promise<UserProfile> {
    return request<UserProfile>("/api/auth/me/thinking-level", {
      method: "PATCH",
      token,
      body: { thinking_level: thinkingLevel },
    });
  },

  listConversations(token: string): Promise<ConversationSummary[]> {
    return request<ConversationSummary[]>("/api/conversations", { token });
  },

  getConversation(token: string, conversationId: number): Promise<ConversationDetail> {
    return request<ConversationDetail>(`/api/conversations/${conversationId}`, { token });
  },

  createConversationAndSend(
    token: string,
    content: string,
    thinkingLevel: ThinkingLevel
  ): Promise<MessageSubmissionResponse> {
    return request<MessageSubmissionResponse>("/api/conversations", {
      method: "POST",
      token,
      body: { content, thinking_level: thinkingLevel },
    });
  },

  sendMessage(
    token: string,
    conversationId: number,
    content: string
  ): Promise<MessageSubmissionResponse> {
    return request<MessageSubmissionResponse>(
      `/api/conversations/${conversationId}/messages`,
      {
        method: "POST",
        token,
        body: { content },
      }
    );
  },

  updateConversationThinkingLevel(
    token: string,
    conversationId: number,
    thinkingLevel: ThinkingLevel
  ): Promise<UpdateThinkingLevelResponse> {
    return request<UpdateThinkingLevelResponse>(
      `/api/conversations/${conversationId}/thinking-level`,
      {
        method: "PATCH",
        token,
        body: { thinking_level: thinkingLevel },
      }
    );
  },

  getMessageStatus(
    token: string,
    conversationId: number,
    messageId: number
  ): Promise<MessageStatusResponse> {
    return request<MessageStatusResponse>(
      `/api/conversations/${conversationId}/messages/${messageId}/status`,
      { token }
    );
  },

  retryMessage(
    token: string,
    conversationId: number,
    messageId: number
  ): Promise<MessageStatusResponse> {
    return request<MessageStatusResponse>(
      `/api/conversations/${conversationId}/messages/${messageId}/retry`,
      {
        method: "POST",
        token,
      }
    );
  },
};
