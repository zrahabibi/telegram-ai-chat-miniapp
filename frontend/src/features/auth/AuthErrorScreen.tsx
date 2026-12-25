import React from "react";
import { AlertCircle, RefreshCw } from "lucide-react";
import { ThemeToggle } from "../settings/ThemeToggle";

interface AuthErrorScreenProps {
  message: string;
  onRetry: () => void;
}

export const AuthErrorScreen: React.FC<AuthErrorScreenProps> = ({ message, onRetry }) => {
  return (
    <div className="flex h-full flex-col bg-white dark:bg-zinc-950">
      <div className="flex justify-end p-4">
        <ThemeToggle />
      </div>
      <div className="flex flex-1 flex-col items-center justify-center px-6 text-center">
        <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-full bg-red-500/10 text-red-600 dark:text-red-400">
          <AlertCircle className="h-6 w-6" />
        </div>
        <h1 className="text-lg font-semibold text-zinc-900 dark:text-zinc-100">
          Authentication Failed
        </h1>
        <p className="mt-2 max-w-sm text-sm text-zinc-600 dark:text-zinc-400">{message}</p>
        <button
          type="button"
          onClick={onRetry}
          className="mt-5 inline-flex items-center gap-2 rounded-xl bg-zinc-900 px-4 py-2 text-sm font-medium text-white hover:bg-zinc-700 dark:bg-zinc-100 dark:text-zinc-900 dark:hover:bg-zinc-300 transition-colors"
        >
          <RefreshCw className="h-4 w-4" />
          <span>Try Again</span>
        </button>
      </div>
    </div>
  );
};
