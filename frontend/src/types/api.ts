export type ThinkingLevel = "normal" | "high";
export type MessageRole = "user" | "assistant";
export type MessageStatus = "pending" | "processing" | "completed" | "failed";

export interface UserProfile {
  id: number;
  telegram_id: number;
  username: string | null;
  first_name: string | null;
  default_thinking_level: ThinkingLevel;
  created_at: string;
}

export interface AuthResponse {
  access_token: string;
  token_type: string;
  user: UserProfile;
}

export interface ConversationSummary {
  id: number;
  title: string;
  thinking_level: ThinkingLevel;
  has_active_generation: boolean;
  created_at: string;
  updated_at: string;
}

export interface Message {
  id: number;
  conversation_id: number;
  role: MessageRole;
  content: string;
  status: MessageStatus;
  error_message: string | null;
  reply_to_message_id: number | null;
  attempt_count: number;
  thinking_level_used: ThinkingLevel | null;
  created_at: string;
  updated_at: string;
}

export interface ConversationDetail {
  conversation: ConversationSummary;
  messages: Message[];
}

export interface MessageSubmissionResponse {
  conversation: ConversationSummary;
  user_message: Message;
  assistant_message: Message;
}

export interface MessageStatusResponse {
  message: Message;
  conversation_updated_at: string;
}

export interface UpdateThinkingLevelResponse {
  conversation: ConversationSummary;
  default_thinking_level: ThinkingLevel;
}
