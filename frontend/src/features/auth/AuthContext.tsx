import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { apiClient, ApiError } from "../../services/apiClient";
import type { ThinkingLevel, UserProfile } from "../../types/api";
import { getTelegramInitData, initializeTelegramWebApp } from "../../utils/telegram";

export type AuthStatus = "loading" | "outside_telegram" | "authenticated" | "error";

interface AuthContextValue {
  status: AuthStatus;
  token: string | null;
  user: UserProfile | null;
  errorMessage: string | null;
  retryAuth: () => void;
  reauthenticate: () => Promise<string | null>;
  updateUserDefaultThinkingLevel: (level: ThinkingLevel) => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [status, setStatus] = useState<AuthStatus>("loading");
  const [token, setToken] = useState<string | null>(null);
  const [user, setUser] = useState<UserProfile | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const reauthPromiseRef = useRef<Promise<string | null> | null>(null);

  const authenticate = useCallback(async () => {
    setStatus("loading");
    setErrorMessage(null);
    initializeTelegramWebApp();

    const initData = getTelegramInitData();
    if (!initData) {
      setStatus("outside_telegram");
      return;
    }

    try {
      const response = await apiClient.authenticateTelegram(initData);
      setToken(response.access_token);
      setUser(response.user);
      setStatus("authenticated");
    } catch (err) {
      const message =
        err instanceof ApiError
          ? err.message
          : "Authentication failed. Please reopen the app from Telegram.";
      setErrorMessage(message);
      setStatus("error");
    }
  }, []);

  /**
   * Controlled, deduplicated re-authentication when a short-lived JWT expires (HTTP 401).
   * Attempts a single silent re-login with Telegram's initData without discarding UI state.
   * If initData itself has expired, cleanly transitions to the AuthErrorScreen.
   */
  const reauthenticate = useCallback(async (): Promise<string | null> => {
    if (reauthPromiseRef.current) {
      return reauthPromiseRef.current;
    }

    const promise = (async () => {
      const initData = getTelegramInitData();
      if (!initData) {
        setToken(null);
        setStatus("outside_telegram");
        return null;
      }

      try {
        const response = await apiClient.authenticateTelegram(initData);
        setToken(response.access_token);
        setUser(response.user);
        setErrorMessage(null);
        setStatus("authenticated");
        return response.access_token;
      } catch (err) {
        const message =
          err instanceof ApiError && err.status === 401
            ? "Your session has expired. Please close and reopen the app from Telegram."
            : err instanceof ApiError
            ? err.message
            : "Your session has expired. Please reopen the app from Telegram.";
        setToken(null);
        setErrorMessage(message);
        setStatus("error");
        return null;
      } finally {
        reauthPromiseRef.current = null;
      }
    })();

    reauthPromiseRef.current = promise;
    return promise;
  }, []);

  useEffect(() => {
    void authenticate();
  }, [authenticate]);

  const updateUserDefaultThinkingLevel = useCallback((level: ThinkingLevel) => {
    setUser((prev) => (prev ? { ...prev, default_thinking_level: level } : prev));
  }, []);

  return (
    <AuthContext.Provider
      value={{
        status,
        token,
        user,
        errorMessage,
        retryAuth: () => void authenticate(),
        reauthenticate,
        updateUserDefaultThinkingLevel,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
};

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used within AuthProvider");
  }
  return ctx;
}
