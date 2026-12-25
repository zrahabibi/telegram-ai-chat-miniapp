import React, { useEffect, useRef } from "react";
import { ArrowUp, Loader2 } from "lucide-react";

// Must stay strictly aligned with backend SendMessageRequest (max_length=16000)
export const MAX_MESSAGE_LENGTH = 16000;

interface MessageInputProps {
  value: string;
  onChange: (value: string) => void;
  onSend: () => void;
  disabled: boolean;
  isSending: boolean;
  isGenerating: boolean;
}

export const MessageInput: React.FC<MessageInputProps> = ({
  value,
  onChange,
  onSend,
  disabled,
  isSending,
  isGenerating,
}) => {
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  }, [value]);

  const charCount = value.length;
  const isOverLimit = charCount > MAX_MESSAGE_LENGTH;
  const isAtLimit = charCount >= MAX_MESSAGE_LENGTH;
  const isNearLimit = charCount >= Math.floor(MAX_MESSAGE_LENGTH * 0.9);
  const canSend =
    !disabled &&
    !isSending &&
    !isGenerating &&
    !isOverLimit &&
    value.trim().length > 0;

  const handleChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const nextValue = e.target.value;
    onChange(
      nextValue.length > MAX_MESSAGE_LENGTH
        ? nextValue.slice(0, MAX_MESSAGE_LENGTH)
        : nextValue
    );
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      if (canSend) {
        onSend();
      }
    }
  };

  return (
    <div className="border-t border-zinc-200 bg-white px-3 py-2.5 pb-[max(0.625rem,env(safe-area-inset-bottom))] dark:border-zinc-800 dark:bg-zinc-950">
      <div className="mx-auto max-w-3xl">
        <div
          className={`flex items-end gap-2 rounded-2xl border bg-zinc-50 px-3 py-2 transition-colors dark:bg-zinc-900 ${
            isOverLimit
              ? "border-red-500 focus-within:border-red-500 dark:border-red-500"
              : "border-zinc-300 focus-within:border-zinc-500 dark:border-zinc-700 dark:focus-within:border-zinc-500"
          }`}
        >
          <textarea
            ref={textareaRef}
            rows={1}
            dir="auto"
            maxLength={MAX_MESSAGE_LENGTH}
            value={value}
            onChange={handleChange}
            onKeyDown={handleKeyDown}
            placeholder={
              isGenerating
                ? "Waiting for response..."
                : "Message AI... (Shift+Enter for new line)"
            }
            aria-label="Message input"
            className="max-h-40 flex-1 resize-none bg-transparent py-1 text-sm sm:text-[15px] text-zinc-900 placeholder-zinc-400 focus:outline-none dark:text-zinc-100 dark:placeholder-zinc-500"
          />
          <button
            type="button"
            disabled={!canSend}
            onClick={onSend}
            aria-label="Send message"
            className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-zinc-900 text-white hover:bg-zinc-700 disabled:cursor-not-allowed disabled:bg-zinc-300 disabled:text-zinc-500 dark:bg-zinc-100 dark:text-zinc-900 dark:hover:bg-zinc-300 dark:disabled:bg-zinc-800 dark:disabled:text-zinc-500 transition-colors"
          >
            {isSending || isGenerating ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <ArrowUp className="h-4 w-4" />
            )}
          </button>
        </div>

        <div className="mt-1 flex items-center justify-end px-1">
          <span
            aria-live="polite"
            data-testid="message-char-counter"
            className={`text-[11px] tabular-nums ${
              isAtLimit
                ? "font-medium text-red-600 dark:text-red-400"
                : isNearLimit
                ? "text-amber-600 dark:text-amber-400"
                : "text-zinc-400 dark:text-zinc-500"
            }`}
          >
            {charCount.toLocaleString()} / {MAX_MESSAGE_LENGTH.toLocaleString()}
          </span>
        </div>
      </div>
    </div>
  );
};
