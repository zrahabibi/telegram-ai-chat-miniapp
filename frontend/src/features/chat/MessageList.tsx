import React, { useEffect, useRef } from "react";
import type { Message } from "../../types/api";
import { MessageBubble } from "./MessageBubble";

interface MessageListProps {
  messages: Message[];
  onRetry: (messageId: number) => void;
  retryingMessageId: number | null;
}

export const MessageList: React.FC<MessageListProps> = ({
  messages,
  onRetry,
  retryingMessageId,
}) => {
  const bottomRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages.length, messages[messages.length - 1]?.status]);

  return (
    <div className="flex-1 overflow-y-auto px-3 sm:px-6 py-4">
      <div className="mx-auto flex max-w-3xl flex-col gap-4">
        {messages.map((msg) => (
          <MessageBubble
            key={msg.id}
            message={msg}
            onRetry={onRetry}
            isRetrying={retryingMessageId === msg.id}
          />
        ))}
        <div ref={bottomRef} />
      </div>
    </div>
  );
};
