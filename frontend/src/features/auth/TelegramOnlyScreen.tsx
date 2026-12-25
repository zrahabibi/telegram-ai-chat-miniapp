import React from "react";
import { MessageSquare, Send } from "lucide-react";
import { ThemeToggle } from "../settings/ThemeToggle";

export const TelegramOnlyScreen: React.FC = () => {
  const botUsername = (import.meta.env.VITE_TELEGRAM_BOT_USERNAME || "").replace(/^@/, "");
  const telegramLink = botUsername ? `https://t.me/${botUsername}` : null;

  return (
    <div className="flex h-full flex-col bg-white dark:bg-zinc-950">
      <div className="flex justify-end p-4">
        <ThemeToggle />
      </div>
      <div className="flex flex-1 flex-col items-center justify-center px-6 text-center">
        <div className="mb-5 flex h-14 w-14 items-center justify-center rounded-2xl bg-sky-500/10 text-sky-600 dark:bg-sky-400/10 dark:text-sky-400">
          <MessageSquare className="h-7 w-7" />
        </div>
        <h1 className="text-xl font-semibold text-zinc-900 dark:text-zinc-100">
          Open Inside Telegram
        </h1>
        <p className="mt-2 max-w-sm text-sm leading-relaxed text-zinc-600 dark:text-zinc-400">
          This AI Chat application is a Telegram Mini App and requires Telegram
          authentication to access your conversations. Please open it through your
          Telegram bot.
        </p>
        {telegramLink && (
          <a
            href={telegramLink}
            target="_blank"
            rel="noopener noreferrer"
            className="mt-6 inline-flex items-center gap-2 rounded-xl bg-sky-600 px-5 py-2.5 text-sm font-medium text-white shadow-sm hover:bg-sky-500 transition-colors"
          >
            <Send className="h-4 w-4" />
            <span>Open in Telegram</span>
          </a>
        )}
      </div>
    </div>
  );
};
