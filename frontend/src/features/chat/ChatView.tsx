import React, { useState } from "react";
import { AlertCircle, Loader2, Menu, X } from "lucide-react";
import { useAuth } from "../auth/AuthContext";
import { Sidebar } from "../conversations/Sidebar";
import { ThemeToggle } from "../settings/ThemeToggle";
import { ThinkingLevelSelector } from "../settings/ThinkingLevelSelector";
import { useChatApp } from "../../hooks/useChatApp";
import { MessageInput } from "./MessageInput";
import { MessageList } from "./MessageList";
import { WelcomeState } from "./WelcomeState";

export const ChatView: React.FC = () => {
  const { token, user, reauthenticate, updateUserDefaultThinkingLevel } = useAuth();
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [inputValue, setInputValue] = useState("");

  const {
    conversations,
    loadingConversations,
    activeConversationId,
    activeConversation,
    activeMessages,
    loadingMessages,
    activeThinkingLevel,
    isSending,
    isActiveConversationGenerating,
    retryingMessageId,
    errorBanner,
    dismissError,
    selectConversation,
    startNewChat,
    changeThinkingLevel,
    sendMessage,
    retryMessage,
  } = useChatApp({
    token,
    user,
    onDefaultThinkingLevelChanged: updateUserDefaultThinkingLevel,
    onSessionExpired: reauthenticate,
  });

  const handleSend = async () => {
    const text = inputValue;
    if (!text.trim()) return;
    const ok = await sendMessage(text);
    if (ok) {
      setInputValue("");
    }
  };

  return (
    <div className="flex h-full w-full overflow-hidden bg-white dark:bg-zinc-950">
      <Sidebar
        isOpen={sidebarOpen}
        onClose={() => setSidebarOpen(false)}
        conversations={conversations}
        activeConversationId={activeConversationId}
        loadingConversations={loadingConversations}
        onNewChat={() => {
          startNewChat();
          setInputValue("");
        }}
        onSelectConversation={(id) => void selectConversation(id)}
      />

      <main className="flex min-w-0 flex-1 flex-col">
        {/* Top Bar */}
        <header className="flex h-14 shrink-0 items-center justify-between gap-2 border-b border-zinc-200 px-3 sm:px-4 dark:border-zinc-800">
          <div className="flex min-w-0 items-center gap-2">
            <button
              type="button"
              onClick={() => setSidebarOpen(true)}
              aria-label="Open menu"
              className="inline-flex items-center justify-center rounded-lg p-2 text-zinc-600 hover:bg-zinc-100 hover:text-zinc-900 dark:text-zinc-300 dark:hover:bg-zinc-800 md:hidden"
            >
              <Menu className="h-5 w-5" />
            </button>
            <span
              dir="auto"
              className="truncate text-sm font-semibold text-zinc-900 dark:text-zinc-100"
            >
              {activeConversation ? activeConversation.title : "New Chat"}
            </span>
          </div>

          <div className="flex shrink-0 items-center gap-2">
            <ThinkingLevelSelector
              value={activeThinkingLevel}
              onChange={(level) => void changeThinkingLevel(level)}
            />
            <ThemeToggle />
          </div>
        </header>

        {/* Error banner */}
        {errorBanner && (
          <div
            role="alert"
            className="flex items-center justify-between gap-2 bg-red-50 px-4 py-2 text-xs sm:text-sm text-red-700 border-b border-red-200 dark:bg-red-950/50 dark:text-red-300 dark:border-red-900"
          >
            <div className="flex items-center gap-2">
              <AlertCircle className="h-4 w-4 shrink-0" />
              <span>{errorBanner}</span>
            </div>
            <button
              type="button"
              onClick={dismissError}
              aria-label="Dismiss error"
              className="rounded p-1 hover:bg-red-100 dark:hover:bg-red-900/60"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        )}

        {/* Messages / Welcome */}
        {loadingMessages ? (
          <div className="flex flex-1 items-center justify-center text-zinc-500 dark:text-zinc-400">
            <Loader2 className="h-6 w-6 animate-spin" />
          </div>
        ) : activeConversationId === null || activeMessages.length === 0 ? (
          <WelcomeState
            firstName={user?.first_name}
            onSelectPrompt={(prompt) => setInputValue(prompt)}
          />
        ) : (
          <MessageList
            messages={activeMessages}
            onRetry={(msgId) => void retryMessage(msgId)}
            retryingMessageId={retryingMessageId}
          />
        )}

        {/* Bottom Input */}
        <MessageInput
          value={inputValue}
          onChange={setInputValue}
          onSend={() => void handleSend()}
          disabled={loadingMessages}
          isSending={isSending}
          isGenerating={isActiveConversationGenerating}
        />
      </main>
    </div>
  );
};
