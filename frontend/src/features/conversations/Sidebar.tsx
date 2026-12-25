import React from "react";
import { Loader2, MessageSquare, Plus, X } from "lucide-react";
import type { ConversationSummary } from "../../types/api";

interface SidebarProps {
  isOpen: boolean;
  onClose: () => void;
  conversations: ConversationSummary[];
  activeConversationId: number | null;
  loadingConversations: boolean;
  onNewChat: () => void;
  onSelectConversation: (conversationId: number) => void;
}

export const Sidebar: React.FC<SidebarProps> = ({
  isOpen,
  onClose,
  conversations,
  activeConversationId,
  loadingConversations,
  onNewChat,
  onSelectConversation,
}) => {
  return (
    <>
      {/* Backdrop on mobile */}
      {isOpen && (
        <div
          aria-hidden="true"
          onClick={onClose}
          className="fixed inset-0 z-30 bg-black/40 backdrop-blur-[1px] md:hidden"
        />
      )}

      <aside
        aria-label="Conversation history"
        className={`fixed inset-y-0 left-0 z-40 flex w-72 flex-col border-r border-zinc-200 bg-zinc-50 dark:border-zinc-800 dark:bg-zinc-900 transition-transform duration-200 ease-out md:static md:translate-x-0 ${
          isOpen ? "translate-x-0" : "-translate-x-full"
        }`}
      >
        <div className="flex items-center justify-between gap-2 p-3 border-b border-zinc-200/80 dark:border-zinc-800">
          <button
            type="button"
            onClick={() => {
              onNewChat();
              onClose();
            }}
            className="flex flex-1 items-center justify-center gap-2 rounded-xl bg-zinc-900 px-3.5 py-2.5 text-sm font-medium text-white hover:bg-zinc-800 dark:bg-zinc-100 dark:text-zinc-900 dark:hover:bg-zinc-200 transition-colors"
          >
            <Plus className="h-4 w-4" />
            <span>New Chat</span>
          </button>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close sidebar"
            className="rounded-lg p-2 text-zinc-500 hover:bg-zinc-200/70 dark:text-zinc-400 dark:hover:bg-zinc-800 md:hidden"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto px-2 py-2.5">
          {loadingConversations ? (
            <div className="flex items-center justify-center py-8 text-zinc-500 dark:text-zinc-400">
              <Loader2 className="h-5 w-5 animate-spin" />
            </div>
          ) : conversations.length === 0 ? (
            <div className="px-3 py-8 text-center text-xs text-zinc-500 dark:text-zinc-400">
              No conversations yet. Send a message to start your first chat.
            </div>
          ) : (
            <ul className="space-y-1">
              {conversations.map((conv) => {
                const isActive = conv.id === activeConversationId;
                return (
                  <li key={conv.id}>
                    <button
                      type="button"
                      onClick={() => {
                        onSelectConversation(conv.id);
                        onClose();
                      }}
                      aria-current={isActive ? "page" : undefined}
                      className={`group flex w-full items-center gap-2.5 rounded-xl px-3 py-2.5 text-left text-sm transition-colors ${
                        isActive
                          ? "bg-zinc-200/90 font-medium text-zinc-950 dark:bg-zinc-800 dark:text-white"
                          : "text-zinc-700 hover:bg-zinc-200/50 dark:text-zinc-300 dark:hover:bg-zinc-800/60"
                      }`}
                    >
                      <MessageSquare className="h-4 w-4 shrink-0 opacity-60" />
                      <span dir="auto" className="min-w-0 flex-1 truncate">
                        {conv.title}
                      </span>
                      {conv.has_active_generation && (
                        <Loader2
                          aria-label="Generating response"
                          className="h-3.5 w-3.5 shrink-0 animate-spin text-indigo-500"
                        />
                      )}
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </aside>
    </>
  );
};
