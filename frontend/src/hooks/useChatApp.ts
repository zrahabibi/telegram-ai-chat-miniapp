import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { MAX_MESSAGE_LENGTH } from "../features/chat/MessageInput";
import { apiClient, ApiError } from "../services/apiClient";
import type {
  ConversationSummary,
  Message,
  ThinkingLevel,
  UserProfile,
} from "../types/api";

export const MAX_CACHED_CONVERSATIONS = 10;
const BASE_POLL_INTERVAL_MS = 1500;
const STEADY_POLL_INTERVAL_MS = 2500;
const MAX_BACKOFF_INTERVAL_MS = 15000;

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

function pruneMessageCache(
  cache: Record<number, Message[]>,
  order: number[],
  protectedIds: Set<number>
): Record<number, Message[]> {
  const keys = Object.keys(cache).map(Number);
  if (keys.length <= MAX_CACHED_CONVERSATIONS) {
    return cache;
  }

  const nextCache: Record<number, Message[]> = { ...cache };
  // Evict oldest non-protected conversations first
  for (const id of order) {
    if (Object.keys(nextCache).length <= MAX_CACHED_CONVERSATIONS) {
      break;
    }
    if (!protectedIds.has(id) && id in nextCache) {
      delete nextCache[id];
    }
  }
  return nextCache;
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

  const cacheOrderRef = useRef<number[]>([]);
  const selectionSeqRef = useRef(0);

  const updateCachedMessages = useCallback(
    (conversationId: number, updater: (existing: Message[]) => Message[]) => {
      cacheOrderRef.current = [
        ...cacheOrderRef.current.filter((id) => id !== conversationId),
        conversationId,
      ];
      setMessagesByConversation((prev) => {
        const existing = prev[conversationId] ?? [];
        const updated: Record<number, Message[]> = {
          ...prev,
          [conversationId]: updater(existing),
        };
        const protectedIds = new Set<number>([conversationId]);
        if (activeConversationIdRef.current !== null) {
          protectedIds.add(activeConversationIdRef.current);
        }
        for (const id of Object.keys(pollTargetsRef.current)) {
          protectedIds.add(Number(id));
        }
        return pruneMessageCache(updated, cacheOrderRef.current, protectedIds);
      });
    },
    []
  );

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
        updateCachedMessages(conversationId, () => detail.messages);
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
    [runWithReauth, updateCachedMessages]
  );

  const startNewChat = useCallback(() => {
    selectionSeqRef.current += 1;
    setLoadingMessages(false);
    setActiveConversationId(null);
    setErrorBanner(null);
    setDraftThinkingLevel(user?.default_thinking_level ?? "normal");
  }, [user?.default_thinking_level]);

  // Sequential, visibility-aware polling with transient error backoff across ALL in-flight conversations
  useEffect(() => {
    if (!token) return;
    const keys = Object.keys(pollTargets);
    if (keys.length === 0) return;

    let cancelled = false;
    let inFlight = false;
    let timeoutId: number | null = null;
    let consecutiveErrors = 0;
    let successfulPolls = 0;

    const clearTimer = () => {
      if (timeoutId !== null) {
        window.clearTimeout(timeoutId);
        timeoutId = null;
      }
    };

    const scheduleNext = (delayMs: number) => {
      clearTimer();
      if (cancelled) return;
      if (typeof document !== "undefined" && document.visibilityState === "hidden") {
        return;
      }
      if (Object.keys(pollTargetsRef.current).length === 0) {
        return;
      }
      timeoutId = window.setTimeout(() => {
        timeoutId = null;
        void pollOnce();
      }, delayMs);
    };

    const pollOnce = async () => {
      if (cancelled || inFlight) return;
      if (typeof document !== "undefined" && document.visibilityState === "hidden") {
        return;
      }

      const targets = Object.values(pollTargetsRef.current);
      if (targets.length === 0) return;

      inFlight = true;
      let hadTransientError = false;
      let maxRetryAfterMs = 0;
      let remainingCount = targets.length;

      try {
        await Promise.all(
          targets.map(async (target) => {
            try {
              const res = await runWithReauth((t) =>
                apiClient.getMessageStatus(t, target.conversationId, target.messageId)
              );
              if (cancelled) return;

              const updatedMsg = res.message;
              updateCachedMessages(target.conversationId, (existing) => {
                const found = existing.some((m) => m.id === updatedMsg.id);
                return found
                  ? existing.map((m) => (m.id === updatedMsg.id ? updatedMsg : m))
                  : [...existing, updatedMsg];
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
                remainingCount -= 1;
                setPollTargets((prev) => {
                  const copy = { ...prev };
                  delete copy[target.conversationId];
                  return copy;
                });
              }
            } catch (err) {
              if (err instanceof ApiError && (err.status === 401 || err.status === 404)) {
                remainingCount -= 1;
                setPollTargets((prev) => {
                  if (!(target.conversationId in prev)) return prev;
                  const copy = { ...prev };
                  delete copy[target.conversationId];
                  return copy;
                });
                return;
              }
              hadTransientError = true;
              if (err instanceof ApiError && err.retryAfterSeconds) {
                maxRetryAfterMs = Math.max(maxRetryAfterMs, err.retryAfterSeconds * 1000);
              }
            }
          })
        );
      } finally {
        inFlight = false;
      }

      if (cancelled || remainingCount <= 0) return;

      if (hadTransientError) {
        consecutiveErrors += 1;
        const expDelay = Math.min(
          BASE_POLL_INTERVAL_MS * Math.pow(2, consecutiveErrors),
          MAX_BACKOFF_INTERVAL_MS
        );
        scheduleNext(Math.min(Math.max(expDelay, maxRetryAfterMs), MAX_BACKOFF_INTERVAL_MS));
      } else {
        consecutiveErrors = 0;
        successfulPolls += 1;
        const nextDelay =
          successfulPolls >= 5 ? STEADY_POLL_INTERVAL_MS : BASE_POLL_INTERVAL_MS;
        scheduleNext(nextDelay);
      }
    };

    const handleVisibilityChange = () => {
      if (cancelled) return;
      if (document.visibilityState === "hidden") {
        clearTimer();
      } else if (Object.keys(pollTargetsRef.current).length > 0) {
        clearTimer();
        void pollOnce();
      }
    };

    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", handleVisibilityChange);
    }

    scheduleNext(BASE_POLL_INTERVAL_MS);

    return () => {
      cancelled = true;
      clearTimer();
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", handleVisibilityChange);
      }
    };
  }, [token, runWithReauth, updateCachedMessages, Object.keys(pollTargets).sort().join(",")]);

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
        updateCachedMessages(conv.id, (existing) => [
          ...existing,
          response.user_message,
          response.assistant_message,
        ]);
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
    [activeConversationId, draftThinkingLevel, isSending, runWithReauth, updateCachedMessages]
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
        updateCachedMessages(targetConversationId, (existing) =>
          existing.map((m) => (m.id === updatedMsg.id ? updatedMsg : m))
        );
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
    [activeConversationId, runWithReauth, updateCachedMessages]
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
