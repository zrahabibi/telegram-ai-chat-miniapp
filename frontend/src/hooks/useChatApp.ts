import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { MAX_MESSAGE_LENGTH } from "../features/chat/MessageInput";
import { apiClient, ApiError } from "../services/apiClient";
import type {
  ConversationSummary,
  Message,
  ThinkingLevel,
  UserProfile,
} from "../types/api";

interface UseChatAppParams {
  token: string | null;
  user: UserProfile | null;
  onDefaultThinkingLevelChanged: (level: ThinkingLevel) => void;
  onSessionExpired?: () => Promise<string | null>;
}

interface PendingPollTarget {
  conversationId: number;
  messageId: number;
}

function sortByRecent(list: ConversationSummary[]): ConversationSummary[] {
  return [...list].sort((a, b) => {
    const diff = new Date(b.updated_at).getTime() - new Date(a.updated_at).getTime();
    return diff !== 0 ? diff : b.id - a.id;
  });
}

export function useChatApp({
  token,
  user,
  onDefaultThinkingLevelChanged,
  onSessionExpired,
}: UseChatAppParams) {
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [loadingConversations, setLoadingConversations] = useState(false);
  const [activeConversationId, setActiveConversationId] = useState<number | null>(null);
  const [messagesByConversation, setMessagesByConversation] = useState<
    Record<number, Message[]>
  >({});
  const [loadingMessages, setLoadingMessages] = useState(false);
  const [draftThinkingLevel, setDraftThinkingLevel] = useState<ThinkingLevel>(
    user?.default_thinking_level ?? "normal"
  );
  const [isSending, setIsSending] = useState(false);
  const [retryingMessageId, setRetryingMessageId] = useState<number | null>(null);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [pollTargets, setPollTargets] = useState<Record<number, PendingPollTarget>>({});

  const pollTargetsRef = useRef(pollTargets);
  pollTargetsRef.current = pollTargets;

  const activeConversationIdRef = useRef(activeConversationId);
  activeConversationIdRef.current = activeConversationId;

  const tokenRef = useRef(token);
  tokenRef.current = token;

  const selectionSeqRef = useRef(0);

  /**
   * Execute an authenticated API call. If the backend returns HTTP 401 (e.g. short-lived
   * JWT expired), attempt a single controlled re-authentication via Telegram initData
   * and retry the call once with the fresh token.
   */
  const runWithReauth = useCallback(
    async <T,>(operation: (activeToken: string) => Promise<T>): Promise<T> => {
      const currentToken = tokenRef.current;
      if (!currentToken) {
        throw new ApiError("Authentication required.", 401, false);
      }

      try {
        return await operation(currentToken);
      } catch (err) {
        if (err instanceof ApiError && err.status === 401 && onSessionExpired) {
          const freshToken = await onSessionExpired();
          if (freshToken) {
            tokenRef.current = freshToken;
            return await operation(freshToken);
          }
        }
        throw err;
      }
    },
    [onSessionExpired]
  );

  useEffect(() => {
    if (user?.default_thinking_level) {
      setDraftThinkingLevel(user.default_thinking_level);
    }
  }, [user?.default_thinking_level]);

  // Initial load of conversation list (only on first token availability / user change)
  const hasLoadedInitialRef = useRef(false);
  const loadConversations = useCallback(async () => {
    if (!tokenRef.current) return;
    setLoadingConversations(true);
    setErrorBanner(null);
    try {
      const list = await runWithReauth((t) => apiClient.listConversations(t));
      setConversations(sortByRecent(list));
    } catch (err) {
      setErrorBanner(
        err instanceof ApiError ? err.message : "Failed to load conversations."
      );
    } finally {
      setLoadingConversations(false);
    }
  }, [runWithReauth]);

  useEffect(() => {
    if (!token) {
      hasLoadedInitialRef.current = false;
      return;
    }
    if (!hasLoadedInitialRef.current) {
      hasLoadedInitialRef.current = true;
      void loadConversations();
    }
  }, [token, loadConversations]);

  // Open an existing conversation and register polling if it has an active generation
  const selectConversation = useCallback(
    async (conversationId: number) => {
      if (!tokenRef.current) return;
      const requestSeq = ++selectionSeqRef.current;
      setActiveConversationId(conversationId);
      setErrorBanner(null);
      setLoadingMessages(true);
      try {
        const detail = await runWithReauth((t) =>
          apiClient.getConversation(t, conversationId)
        );
        setMessagesByConversation((prev) => ({
          ...prev,
          [conversationId]: detail.messages,
        }));
        setConversations((prev) => {
          const exists = prev.some((c) => c.id === detail.conversation.id);
          const updated = exists
            ? prev.map((c) => (c.id === detail.conversation.id ? detail.conversation : c))
            : [detail.conversation, ...prev];
          return sortByRecent(updated);
        });

        const activeMsg = detail.messages.find(
          (m) => m.status === "pending" || m.status === "processing"
        );
        if (activeMsg) {
          setPollTargets((prev) => ({
            ...prev,
            [conversationId]: { conversationId, messageId: activeMsg.id },
          }));
        } else {
          setPollTargets((prev) => {
            if (!(conversationId in prev)) return prev;
            const copy = { ...prev };
            delete copy[conversationId];
            return copy;
          });
        }
      } catch (err) {
        if (selectionSeqRef.current === requestSeq) {
          setErrorBanner(
            err instanceof ApiError ? err.message : "Failed to load conversation."
          );
        }
      } finally {
        if (selectionSeqRef.current === requestSeq) {
          setLoadingMessages(false);
        }
      }
    },
    [runWithReauth]
  );

  const startNewChat = useCallback(() => {
    selectionSeqRef.current += 1;
    setLoadingMessages(false);
    setActiveConversationId(null);
    setErrorBanner(null);
    setDraftThinkingLevel(user?.default_thinking_level ?? "normal");
  }, [user?.default_thinking_level]);

  // Background polling across ALL in-flight conversations (switching never cancels)
  useEffect(() => {
    if (!token) return;
    const keys = Object.keys(pollTargets);
    if (keys.length === 0) return;

    let cancelled = false;

    const pollOnce = async () => {
      const targets = Object.values(pollTargetsRef.current);
      await Promise.all(
        targets.map(async (target) => {
          try {
            const res = await runWithReauth((t) =>
              apiClient.getMessageStatus(t, target.conversationId, target.messageId)
            );
            if (cancelled) return;

            const updatedMsg = res.message;
            setMessagesByConversation((prev) => {
              const existing = prev[target.conversationId] ?? [];
              const found = existing.some((m) => m.id === updatedMsg.id);
              const nextMessages = found
                ? existing.map((m) => (m.id === updatedMsg.id ? updatedMsg : m))
                : [...existing, updatedMsg];
              return { ...prev, [target.conversationId]: nextMessages };
            });

            const finished =
              updatedMsg.status === "completed" || updatedMsg.status === "failed";
            setConversations((prev) =>
              sortByRecent(
                prev.map((c) =>
                  c.id === target.conversationId
                    ? {
                        ...c,
                        updated_at: res.conversation_updated_at,
                        has_active_generation: !finished,
                      }
                    : c
                )
              )
            );

            if (finished) {
              setPollTargets((prev) => {
                const copy = { ...prev };
                delete copy[target.conversationId];
                return copy;
              });
            }
          } catch (err) {
            // Stop polling on terminal auth/not-found errors to prevent infinite loops
            if (err instanceof ApiError && (err.status === 401 || err.status === 404)) {
              setPollTargets((prev) => {
                if (!(target.conversationId in prev)) return prev;
                const copy = { ...prev };
                delete copy[target.conversationId];
                return copy;
              });
            }
          }
        })
      );
    };

    const intervalId = window.setInterval(() => {
      void pollOnce();
    }, 1200);

    return () => {
      cancelled = true;
      window.clearInterval(intervalId);
    };
  }, [token, runWithReauth, Object.keys(pollTargets).sort().join(",")]);

  const activeConversation = useMemo(
    () => conversations.find((c) => c.id === activeConversationId) ?? null,
    [conversations, activeConversationId]
  );

  const activeMessages = useMemo(
    () => (activeConversationId !== null ? messagesByConversation[activeConversationId] ?? [] : []),
    [messagesByConversation, activeConversationId]
  );

  const activeThinkingLevel: ThinkingLevel =
    activeConversation?.thinking_level ?? draftThinkingLevel;

  const isActiveConversationGenerating = useMemo(() => {
    if (activeConversationId === null) return false;
    if (activeConversationId in pollTargets) return true;
    return activeMessages.some(
      (m) => m.status === "pending" || m.status === "processing"
    );
  }, [activeConversationId, pollTargets, activeMessages]);

  const changeThinkingLevel = useCallback(
    async (level: ThinkingLevel) => {
      if (!tokenRef.current) return;
      setErrorBanner(null);

      if (activeConversationId === null) {
        setDraftThinkingLevel(level);
        onDefaultThinkingLevelChanged(level);
        try {
          await runWithReauth((t) => apiClient.updateDefaultThinkingLevel(t, level));
        } catch (err) {
          setErrorBanner(
            err instanceof ApiError ? err.message : "Failed to save thinking level."
          );
        }
        return;
      }

      try {
        const res = await runWithReauth((t) =>
          apiClient.updateConversationThinkingLevel(t, activeConversationId, level)
        );
        setConversations((prev) =>
          prev.map((c) => (c.id === res.conversation.id ? res.conversation : c))
        );
        onDefaultThinkingLevelChanged(res.default_thinking_level);
      } catch (err) {
        setErrorBanner(
          err instanceof ApiError ? err.message : "Failed to update thinking level."
        );
      }
    },
    [activeConversationId, onDefaultThinkingLevelChanged, runWithReauth]
  );

  const sendMessage = useCallback(
    async (rawText: string): Promise<boolean> => {
      const content = rawText.trim();
      if (!tokenRef.current || !content || isSending) return false;

      if (rawText.length > MAX_MESSAGE_LENGTH || content.length > MAX_MESSAGE_LENGTH) {
        setErrorBanner(
          `Message exceeds the maximum length of ${MAX_MESSAGE_LENGTH.toLocaleString()} characters.`
        );
        return false;
      }

      const originConversationId = activeConversationId;
      setIsSending(true);
      setErrorBanner(null);
      try {
        const response = await runWithReauth((t) =>
          originConversationId === null
            ? apiClient.createConversationAndSend(t, content, draftThinkingLevel)
            : apiClient.sendMessage(t, originConversationId, content)
        );

        const conv = response.conversation;
        if (activeConversationIdRef.current === originConversationId) {
          setActiveConversationId(conv.id);
        }
        setConversations((prev) => {
          const filtered = prev.filter((c) => c.id !== conv.id);
          return sortByRecent([conv, ...filtered]);
        });
        setMessagesByConversation((prev) => {
          const existing = prev[conv.id] ?? [];
          return {
            ...prev,
            [conv.id]: [...existing, response.user_message, response.assistant_message],
          };
        });
        setPollTargets((prev) => ({
          ...prev,
          [conv.id]: {
            conversationId: conv.id,
            messageId: response.assistant_message.id,
          },
        }));
        return true;
      } catch (err) {
        setErrorBanner(
          err instanceof ApiError ? err.message : "Failed to send message."
        );
        return false;
      } finally {
        setIsSending(false);
      }
    },
    [activeConversationId, draftThinkingLevel, isSending, runWithReauth]
  );

  const retryMessage = useCallback(
    async (messageId: number) => {
      if (!tokenRef.current || activeConversationId === null) return;
      const targetConversationId = activeConversationId;
      setRetryingMessageId(messageId);
      setErrorBanner(null);
      try {
        const res = await runWithReauth((t) =>
          apiClient.retryMessage(t, targetConversationId, messageId)
        );
        const updatedMsg = res.message;
        setMessagesByConversation((prev) => ({
          ...prev,
          [targetConversationId]: (prev[targetConversationId] ?? []).map((m) =>
            m.id === updatedMsg.id ? updatedMsg : m
          ),
        }));
        setConversations((prev) =>
          sortByRecent(
            prev.map((c) =>
              c.id === targetConversationId
                ? {
                    ...c,
                    updated_at: res.conversation_updated_at,
                    has_active_generation: true,
                  }
                : c
            )
          )
        );
        setPollTargets((prev) => ({
          ...prev,
          [targetConversationId]: {
            conversationId: targetConversationId,
            messageId: updatedMsg.id,
          },
        }));
      } catch (err) {
        setErrorBanner(
          err instanceof ApiError ? err.message : "Failed to retry response."
        );
      } finally {
        setRetryingMessageId(null);
      }
    },
    [activeConversationId, runWithReauth]
  );

  return {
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
    dismissError: () => setErrorBanner(null),
    selectConversation,
    startNewChat,
    changeThinkingLevel,
    sendMessage,
    retryMessage,
  };
}
