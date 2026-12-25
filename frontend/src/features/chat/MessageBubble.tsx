import React, { useState } from "react";
import { AlertTriangle, Check, Copy, Loader2, RefreshCw } from "lucide-react";
import type { Message } from "../../types/api";
import { MarkdownRenderer } from "./MarkdownRenderer";

interface MessageBubbleProps {
  message: Message;
  onRetry: (messageId: number) => void;
  isRetrying: boolean;
}

export const MessageBubble: React.FC<MessageBubbleProps> = ({
  message,
  onRetry,
  isRetrying,
}) => {
  const [copied, setCopied] = useState(false);
  const isUser = message.role === "user";
  const isGenerating = message.status === "pending" || message.status === "processing";
  const isFailed = message.status === "failed";

  const handleCopy = async () => {
    if (!message.content) return;
    try {
      await navigator.clipboard.writeText(message.content);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      // Ignore clipboard permission issues
    }
  };

  if (isUser) {
    return (
      <div className="flex flex-col items-end">
        <div
          dir="auto"
          className="max-w-[85%] sm:max-w-[78%] whitespace-pre-wrap break-words rounded-2xl rounded-br-md bg-zinc-900 px-4 py-2.5 text-sm sm:text-[15px] leading-relaxed text-white dark:bg-zinc-100 dark:text-zinc-950"
        >
          {message.content}
        </div>
        <button
          type="button"
          onClick={() => void handleCopy()}
          aria-label="Copy message"
          className="mt-1 inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-xs text-zinc-400 hover:bg-zinc-100 hover:text-zinc-700 dark:text-zinc-500 dark:hover:bg-zinc-800 dark:hover:text-zinc-300 transition-colors"
        >
          {copied ? (
            <>
              <Check className="h-3.5 w-3.5 text-emerald-500" />
              <span>Copied</span>
            </>
          ) : (
            <>
              <Copy className="h-3.5 w-3.5" />
              <span>Copy</span>
            </>
          )}
        </button>
      </div>
    );
  }

  return (
    <div className="flex flex-col items-start">
      <div className="w-full max-w-[94%] sm:max-w-[86%] rounded-2xl rounded-bl-md bg-zinc-100/90 px-4 py-3 text-zinc-900 dark:bg-zinc-900 dark:text-zinc-100 border border-zinc-200/70 dark:border-zinc-800">
        {isGenerating ? (
          <div className="flex items-center gap-2.5 py-1 text-sm text-zinc-600 dark:text-zinc-300">
            <Loader2 className="h-4 w-4 animate-spin text-indigo-500" />
            <span>
              {message.attempt_count > 1
                ? "Retrying response..."
                : message.thinking_level_used === "high"
                ? "Thinking deeply..."
                : "Generating response..."}
            </span>
          </div>
        ) : isFailed ? (
          <div className="space-y-3">
            <div className="flex items-start gap-2 text-sm text-red-600 dark:text-red-400">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>
                {message.error_message ||
                  "Failed to generate a response. Please try again."}
              </span>
            </div>
            <button
              type="button"
              disabled={isRetrying}
              onClick={() => onRetry(message.id)}
              className="inline-flex items-center gap-1.5 rounded-lg bg-red-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-red-500 disabled:opacity-60 transition-colors"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${isRetrying ? "animate-spin" : ""}`} />
              <span>{isRetrying ? "Retrying..." : "Retry"}</span>
            </button>
          </div>
        ) : (
          <MarkdownRenderer content={message.content} />
        )}
      </div>

      {!isGenerating && !isFailed && message.content && (
        <button
          type="button"
          onClick={() => void handleCopy()}
          aria-label="Copy response"
          className="mt-1 inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-xs text-zinc-400 hover:bg-zinc-100 hover:text-zinc-700 dark:text-zinc-500 dark:hover:bg-zinc-800 dark:hover:text-zinc-300 transition-colors"
        >
          {copied ? (
            <>
              <Check className="h-3.5 w-3.5 text-emerald-500" />
              <span>Copied</span>
            </>
          ) : (
            <>
              <Copy className="h-3.5 w-3.5" />
              <span>Copy</span>
            </>
          )}
        </button>
      )}
    </div>
  );
};
