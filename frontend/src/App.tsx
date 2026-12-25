import React from "react";
import { Loader2 } from "lucide-react";
import { AuthProvider, useAuth } from "./features/auth/AuthContext";
import { AuthErrorScreen } from "./features/auth/AuthErrorScreen";
import { TelegramOnlyScreen } from "./features/auth/TelegramOnlyScreen";
import { ChatView } from "./features/chat/ChatView";
import { ThemeProvider } from "./features/settings/ThemeContext";

const AppContent: React.FC = () => {
  const { status, errorMessage, retryAuth } = useAuth();

  if (status === "loading") {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 bg-white text-zinc-600 dark:bg-zinc-950 dark:text-zinc-300">
        <Loader2 className="h-7 w-7 animate-spin text-indigo-500" />
        <p className="text-sm">Signing in with Telegram...</p>
      </div>
    );
  }

  if (status === "outside_telegram") {
    return <TelegramOnlyScreen />;
  }

  if (status === "error") {
    return (
      <AuthErrorScreen
        message={errorMessage || "Unable to authenticate with Telegram."}
        onRetry={retryAuth}
      />
    );
  }

  return <ChatView />;
};

export const App: React.FC = () => {
  return (
    <ThemeProvider>
      <AuthProvider>
        <AppContent />
      </AuthProvider>
    </ThemeProvider>
  );
};

export default App;
