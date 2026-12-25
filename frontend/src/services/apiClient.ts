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

export class ApiError extends Error {
  status: number;
  isNetworkError: boolean;

  constructor(message: string, status: number, isNetworkError = false) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.isNetworkError = isNetworkError;
  }
}

const API_BASE = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/+$/, "");

async function request<T>(
  path: string,
  options: {
    method?: string;
    token?: string | null;
    body?: unknown;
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

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      method: options.method ?? "GET",
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    });
  } catch {
    throw new ApiError(
      "Unable to reach the server. Please check your connection and try again.",
      0,
      true
    );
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
    throw new ApiError(detail, response.status, false);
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
