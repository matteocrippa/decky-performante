import { useSyncExternalStore } from "react";
import { Router } from "@decky/ui";

export interface CurrentGame {
  appId: number;
  name: string;
}

interface AppLifetimeNotification {
  unAppID: number;
  nInstanceID: number;
  bRunning: boolean;
}

interface LifetimeRegistration {
  unregister(): void;
}

let snapshot: CurrentGame | null = null;
const listeners = new Set<() => void>();

function publish(next: CurrentGame | null): void {
  if (snapshot?.appId === next?.appId && snapshot?.name === next?.name) return;
  snapshot = next;
  listeners.forEach((listener) => listener());
}

const subscribe = (listener: () => void): (() => void) => {
  listeners.add(listener);
  return () => listeners.delete(listener);
};

const getSnapshot = (): CurrentGame | null => snapshot;

export function useCurrentGame(): CurrentGame | null {
  return useSyncExternalStore(subscribe, getSnapshot);
}

function gameName(appId: number, fallback?: string): string {
  if (fallback) return fallback;
  const appStore = (window as any)?.appStore;
  const overview = appStore?.GetAppOverviewByAppID?.(appId);
  return overview?.display_name || String(appId);
}

function readCurrentGame(): CurrentGame | null {
  try {
    let appId = Router?.MainRunningAppID;
    let name = Router?.MainRunningApp?.display_name;

    if (typeof appId !== "number" || appId <= 0) {
      const running = Router?.RunningApps?.[0];
      appId = running?.appid;
      name = running?.display_name;
    }

    if (typeof appId !== "number" || appId <= 0) return null;
    return { appId, name: gameName(appId, name) };
  } catch {
    return null;
  }
}

export function startCurrentGameDetection(
  onChange: (game: CurrentGame | null) => void,
  pollMs = 2000,
): () => void {
  let stopped = false;
  let previous: CurrentGame | null | undefined;
  let registration: LifetimeRegistration | undefined;
  let retry: ReturnType<typeof setTimeout> | undefined;

  const sync = (): void => {
    if (stopped) return;
    const next = readCurrentGame();
    const unchanged =
      previous !== undefined &&
      next?.appId === previous?.appId &&
      next?.name === previous?.name;
    if (unchanged) return;

    previous = next;
    publish(next);
    onChange(next);
  };

  const register = (): boolean => {
    try {
      const gameSessions = (window as any)?.SteamClient?.GameSessions;
      if (!gameSessions?.RegisterForAppLifetimeNotifications) return false;
      registration = gameSessions.RegisterForAppLifetimeNotifications(
        (_notification: AppLifetimeNotification) => sync(),
      );
      return true;
    } catch {
      return false;
    }
  };

  const initial = setTimeout(sync, 0);
  const timer = setInterval(sync, pollMs);

  if (!register()) {
    retry = setTimeout(() => {
      if (!stopped) register();
    }, 2000);
  }

  return () => {
    stopped = true;
    clearTimeout(initial);
    clearInterval(timer);
    if (retry) clearTimeout(retry);
    try {
      registration?.unregister();
    } catch {
      // Steam may already be gone during unload.
    }
  };
}
