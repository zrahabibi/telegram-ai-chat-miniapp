import React from "react";
import { Sparkles } from "lucide-react";

interface WelcomeStateProps {
  firstName?: string | null;
  onSelectPrompt: (prompt: string) => void;
}

const SUGGESTIONS = [
  "Explain how async/await works with a short example",
  "Help me plan a productive weekend study schedule",
  "Write a Python function to parse CSV files cleanly",
];

export const WelcomeState: React.FC<WelcomeStateProps> = ({
  firstName,
  onSelectPrompt,
}) => {
  return (
    <div className="flex flex-1 flex-col items-center justify-center px-4 py-10 text-center">
      <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-2xl bg-indigo-500/10 text-indigo-600 dark:bg-indigo-400/15 dark:text-indigo-300">
        <Sparkles className="h-6 w-6" />
      </div>
      <h1 className="text-xl sm:text-2xl font-semibold text-zinc-900 dark:text-zinc-100">
        {firstName ? `Hi ${firstName}, how can I help?` : "How can I help you today?"}
      </h1>
      <p className="mt-2 max-w-md text-sm text-zinc-500 dark:text-zinc-400">
        Ask anything in your preferred language. Switch between Normal and High
        thinking levels anytime from the header.
      </p>

      <div className="mt-7 grid w-full max-w-lg gap-2.5 sm:grid-cols-3">
        {SUGGESTIONS.map((item) => (
          <button
            key={item}
            type="button"
            onClick={() => onSelectPrompt(item)}
            className="rounded-xl border border-zinc-200 bg-zinc-50/70 p-3 text-left text-xs leading-relaxed text-zinc-700 hover:border-zinc-300 hover:bg-zinc-100 dark:border-zinc-800 dark:bg-zinc-900/70 dark:text-zinc-300 dark:hover:border-zinc-700 dark:hover:bg-zinc-800 transition-colors"
          >
            {item}
          </button>
        ))}
      </div>
    </div>
  );
};
