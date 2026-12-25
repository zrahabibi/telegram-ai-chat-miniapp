import React from "react";
import { Sparkles, Zap } from "lucide-react";
import type { ThinkingLevel } from "../../types/api";

interface ThinkingLevelSelectorProps {
  value: ThinkingLevel;
  onChange: (level: ThinkingLevel) => void;
  disabled?: boolean;
}

export const ThinkingLevelSelector: React.FC<ThinkingLevelSelectorProps> = ({
  value,
  onChange,
  disabled = false,
}) => {
  return (
    <div
      role="group"
      aria-label="AI thinking level"
      className="inline-flex items-center rounded-full bg-zinc-100 p-0.5 dark:bg-zinc-800 border border-zinc-200 dark:border-zinc-700"
    >
      <button
        type="button"
        disabled={disabled}
        aria-pressed={value === "normal"}
        onClick={() => onChange("normal")}
        className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-medium transition-all ${
          value === "normal"
            ? "bg-white text-zinc-900 shadow-sm dark:bg-zinc-700 dark:text-white"
            : "text-zinc-600 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-zinc-200"
        }`}
      >
        <Zap className="h-3.5 w-3.5" />
        <span>Normal</span>
      </button>
      <button
        type="button"
        disabled={disabled}
        aria-pressed={value === "high"}
        onClick={() => onChange("high")}
        className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-medium transition-all ${
          value === "high"
            ? "bg-white text-indigo-600 shadow-sm dark:bg-zinc-700 dark:text-indigo-300"
            : "text-zinc-600 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-zinc-200"
        }`}
      >
        <Sparkles className="h-3.5 w-3.5" />
        <span>High</span>
      </button>
    </div>
  );
};
