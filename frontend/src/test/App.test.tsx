import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { apiClient } from "../services/apiClient";

vi.mock("../services/apiClient", async () => {
  const actual = await vi.importActual<typeof import("../services/apiClient")>(
    "../services/apiClient"
  );
  return {
    ...actual,
    apiClient: {
      authenticateTelegram: vi.fn(),
      getMe: vi.fn(),
      updateDefaultThinkingLevel: vi.fn(),
      listConversations: vi.fn(),
      getConversation: vi.fn(),
      createConversationAndSend: vi.fn(),
      sendMessage: vi.fn(),
      updateConversationThinkingLevel: vi.fn(),
      getMessageStatus: vi.fn(),
      retryMessage: vi.fn(),
    },
  };
});

const mockedApi = vi.mocked(apiClient);

function setTelegramInitData(initData: string) {
  window.Telegram = {
    WebApp: {
      initData,
      colorScheme: "light",
      ready: vi.fn(),
      expand: vi.fn(),
    },
  };
}

describe("Telegram AI Chat Mini App UI", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
    document.documentElement.classList.remove("dark");
    delete window.Telegram;
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("shows Telegram-only message when opened outside Telegram", async () => {
    render(<App />);
    expect(await screen.findByText("Open Inside Telegram")).toBeInTheDocument();
  });

  it("supports New Chat, sending a message, loading state, thinking level, and theme switch", async () => {
    const user = userEvent.setup();
    setTelegramInitData("user=%7B%22id%22%3A1%7D&auth_date=1750000000&hash=abc");

    mockedApi.authenticateTelegram.mockResolvedValue({
      access_token: "token-123",
      token_type: "bearer",
      user: {
        id: 1,
        telegram_id: 100,
        username: "zahra",
        first_name: "Zahra",
        default_thinking_level: "normal",
        created_at: "2026-12-24T00:00:00Z",
      },
    });
    mockedApi.listConversations.mockResolvedValue([]);
    mockedApi.updateDefaultThinkingLevel.mockResolvedValue({
      id: 1,
      telegram_id: 100,
      username: "zahra",
      first_name: "Zahra",
      default_thinking_level: "high",
      created_at: "2026-12-24T00:00:00Z",
    });
    mockedApi.createConversationAndSend.mockResolvedValue({
      conversation: {
        id: 10,
        title: "Hello Gemma",
        thinking_level: "high",
        has_active_generation: true,
        created_at: "2026-12-24T00:01:00Z",
        updated_at: "2026-12-24T00:01:00Z",
      },
      user_message: {
        id: 100,
        conversation_id: 10,
        role: "user",
        content: "Hello Gemma",
        status: "completed",
        error_message: null,
        reply_to_message_id: null,
        attempt_count: 0,
        thinking_level_used: null,
        created_at: "2026-12-24T00:01:00Z",
        updated_at: "2026-12-24T00:01:00Z",
      },
      assistant_message: {
        id: 101,
        conversation_id: 10,
        role: "assistant",
        content: "",
        status: "processing",
        error_message: null,
        reply_to_message_id: 100,
        attempt_count: 1,
        thinking_level_used: "high",
        created_at: "2026-12-24T00:01:00Z",
        updated_at: "2026-12-24T00:01:00Z",
      },
    });

    render(<App />);
    expect(await screen.findByText(/Hi Zahra/i)).toBeInTheDocument();

    // Toggle Dark Mode and verify persistence
    const themeBtn = screen.getByRole("button", { name: /Switch to Dark Mode/i });
    await user.click(themeBtn);
    expect(document.documentElement.classList.contains("dark")).toBe(true);
    expect(window.localStorage.getItem("tg_ai_chat_theme")).toBe("dark");

    // Switch Thinking Level to High before first message
    await user.click(screen.getByRole("button", { name: "High" }));
    expect(mockedApi.updateDefaultThinkingLevel).toHaveBeenCalledWith("token-123", "high");

    // Send first message (creates conversation on submit, not before)
    const input = screen.getByLabelText("Message input");
    await user.type(input, "Hello Gemma{enter}");

    expect(mockedApi.createConversationAndSend).toHaveBeenCalledWith(
      "token-123",
      "Hello Gemma",
      "high"
    );
    expect(await screen.findByText("Thinking deeply...")).toBeInTheDocument();
  });

  it("opens an existing conversation, renders failed response, and retries cleanly", async () => {
    const user = userEvent.setup();
    setTelegramInitData("user=%7B%22id%22%3A1%7D&auth_date=1750000000&hash=abc");

    mockedApi.authenticateTelegram.mockResolvedValue({
      access_token: "token-123",
      token_type: "bearer",
      user: {
        id: 1,
        telegram_id: 100,
        username: "zahra",
        first_name: "Zahra",
        default_thinking_level: "normal",
        created_at: "2026-12-24T00:00:00Z",
      },
    });
    mockedApi.listConversations.mockResolvedValue([
      {
        id: 5,
        title: "Existing chat",
        thinking_level: "normal",
        has_active_generation: false,
        created_at: "2026-12-24T00:00:00Z",
        updated_at: "2026-12-24T00:00:00Z",
      },
    ]);
    mockedApi.getConversation.mockResolvedValue({
      conversation: {
        id: 5,
        title: "Existing chat",
        thinking_level: "normal",
        has_active_generation: false,
        created_at: "2026-12-24T00:00:00Z",
        updated_at: "2026-12-24T00:00:00Z",
      },
      messages: [
        {
          id: 50,
          conversation_id: 5,
          role: "user",
          content: "Why did it fail?",
          status: "completed",
          error_message: null,
          reply_to_message_id: null,
          attempt_count: 0,
          thinking_level_used: null,
          created_at: "2026-12-24T00:00:00Z",
          updated_at: "2026-12-24T00:00:00Z",
        },
        {
          id: 51,
          conversation_id: 5,
          role: "assistant",
          content: "",
          status: "failed",
          error_message: "The AI response timed out. Please retry.",
          reply_to_message_id: 50,
          attempt_count: 1,
          thinking_level_used: "normal",
          created_at: "2026-12-24T00:00:01Z",
          updated_at: "2026-12-24T00:00:01Z",
        },
      ],
    });
    mockedApi.retryMessage.mockResolvedValue({
      message: {
        id: 51,
        conversation_id: 5,
        role: "assistant",
        content: "",
        status: "processing",
        error_message: null,
        reply_to_message_id: 50,
        attempt_count: 2,
        thinking_level_used: "normal",
        created_at: "2026-12-24T00:00:01Z",
        updated_at: "2026-12-24T00:02:00Z",
      },
      conversation_updated_at: "2026-12-24T00:02:00Z",
    });

    render(<App />);

    const convButton = await screen.findByRole("button", { name: /Existing chat/i });
    await user.click(convButton);

    expect(await screen.findByText("Why did it fail?")).toBeInTheDocument();
    expect(
      await screen.findByText("The AI response timed out. Please retry.")
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => {
      expect(mockedApi.retryMessage).toHaveBeenCalledWith("token-123", 5, 51);
    });
    expect(await screen.findByText("Retrying response...")).toBeInTheDocument();
    // Ensure user message was not duplicated
    expect(screen.getAllByText("Why did it fail?")).toHaveLength(1);
  });
  it("allows starting New Chat while a previous conversation is still generating", async () => {
    const user = userEvent.setup();
    setTelegramInitData("user=%7B%22id%22%3A1%7D&auth_date=1750000000&hash=abc");

    mockedApi.authenticateTelegram.mockResolvedValue({
      access_token: "token-123",
      token_type: "bearer",
      user: {
        id: 1,
        telegram_id: 100,
        username: "zahra",
        first_name: "Zahra",
        default_thinking_level: "normal",
        created_at: "2026-12-24T00:00:00Z",
      },
    });
    mockedApi.listConversations.mockResolvedValue([]);
    mockedApi.createConversationAndSend.mockResolvedValue({
      conversation: {
        id: 20,
        title: "First slow question",
        thinking_level: "normal",
        has_active_generation: true,
        created_at: "2026-12-24T00:01:00Z",
        updated_at: "2026-12-24T00:01:00Z",
      },
      user_message: {
        id: 200,
        conversation_id: 20,
        role: "user",
        content: "First slow question",
        status: "completed",
        error_message: null,
        reply_to_message_id: null,
        attempt_count: 0,
        thinking_level_used: null,
        created_at: "2026-12-24T00:01:00Z",
        updated_at: "2026-12-24T00:01:00Z",
      },
      assistant_message: {
        id: 201,
        conversation_id: 20,
        role: "assistant",
        content: "",
        status: "processing",
        error_message: null,
        reply_to_message_id: 200,
        attempt_count: 1,
        thinking_level_used: "normal",
        created_at: "2026-12-24T00:01:00Z",
        updated_at: "2026-12-24T00:01:00Z",
      },
    });

    render(<App />);
    expect(await screen.findByText(/Hi Zahra/i)).toBeInTheDocument();

    const input = screen.getByLabelText("Message input");
    await user.type(input, "First slow question{enter}");
    expect(await screen.findByText("Generating response...")).toBeInTheDocument();

    // Click New Chat while first conversation is still generating
    await user.click(screen.getByRole("button", { name: "New Chat" }));
    expect(await screen.findByText(/Hi Zahra/i)).toBeInTheDocument();

    // First conversation still shows active generation indicator in the sidebar
    expect(screen.getByLabelText("Generating response")).toBeInTheDocument();
  });
});
