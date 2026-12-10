import * as SecureStore from "expo-secure-store";
import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { Platform } from "react-native";
import { buildWebSocketUrl, KiranaApiClient, normalizeBaseUrl } from "./api";

const KEY_SERVER_URL = "kirana_admin_server_url";
const KEY_MASTER_KEY = "kirana_admin_master_key";

async function storageGet(key: string): Promise<string | null> {
  if (Platform.OS === "web") {
    try {
      return typeof localStorage !== "undefined" ? localStorage.getItem(key) : null;
    } catch {
      return null;
    }
  }
  return SecureStore.getItemAsync(key);
}

async function storageSet(key: string, value: string): Promise<void> {
  if (Platform.OS === "web") {
    if (typeof localStorage !== "undefined") localStorage.setItem(key, value);
    return;
  }
  await SecureStore.setItemAsync(key, value);
}

async function storageDelete(key: string): Promise<void> {
  if (Platform.OS === "web") {
    if (typeof localStorage !== "undefined") localStorage.removeItem(key);
    return;
  }
  await SecureStore.deleteItemAsync(key);
}

interface AuthContextValue {
  ready: boolean;
  serverUrl: string | null;
  masterKey: string | null;
  storeName: string;
  api: KiranaApiClient | null;
  liveConnected: boolean;
  pulseVersion: number;
  signIn: (serverUrl: string, masterKey: string) => Promise<void>;
  signOut: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [ready, setReady] = useState(false);
  const [serverUrl, setServerUrl] = useState<string | null>(null);
  const [masterKey, setMasterKey] = useState<string | null>(null);
  const [storeName, setStoreName] = useState("Kirana Mart");
  const [liveConnected, setLiveConnected] = useState(false);
  const [pulseVersion, setPulseVersion] = useState(0);
  const wsRef = useRef<WebSocket | null>(null);

  useEffect(() => {
    (async () => {
      try {
        const savedUrl = await storageGet(KEY_SERVER_URL);
        const savedKey = await storageGet(KEY_MASTER_KEY);
        if (savedUrl && savedKey) {
          setServerUrl(savedUrl);
          setMasterKey(savedKey);
        }
      } finally {
        setReady(true);
      }
    })();
  }, []);

  const api = useMemo(() => {
    if (!serverUrl || !masterKey) return null;
    return new KiranaApiClient(serverUrl, masterKey);
  }, [serverUrl, masterKey]);

  useEffect(() => {
    if (!serverUrl || !masterKey) {
      setLiveConnected(false);
      return;
    }

    let cancelled = false;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;

    const connect = () => {
      if (cancelled) return;
      try {
        const ws = new WebSocket(buildWebSocketUrl(serverUrl, masterKey));
        wsRef.current = ws;
        ws.onopen = () => {
          if (!cancelled) setLiveConnected(true);
        };
        ws.onmessage = () => {
          if (!cancelled) setPulseVersion((v) => v + 1);
        };
        ws.onerror = () => {
          if (!cancelled) setLiveConnected(false);
        };
        ws.onclose = () => {
          if (!cancelled) {
            setLiveConnected(false);
            reconnectTimer = setTimeout(connect, 4000);
          }
        };
      } catch {
        setLiveConnected(false);
      }
    };

    connect();
    return () => {
      cancelled = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
    };
  }, [serverUrl, masterKey]);

  const signIn = useCallback(async (urlInput: string, keyInput: string) => {
    const cleanUrl = normalizeBaseUrl(urlInput);
    const cleanKey = keyInput.trim();
    const client = new KiranaApiClient(cleanUrl, cleanKey);
    const info = await client.verify();
    await storageSet(KEY_SERVER_URL, cleanUrl);
    await storageSet(KEY_MASTER_KEY, cleanKey);
    setStoreName(info.store?.store_name || "Kirana Mart");
    setServerUrl(cleanUrl);
    setMasterKey(cleanKey);
  }, []);

  const signOut = useCallback(async () => {
    await storageDelete(KEY_SERVER_URL);
    await storageDelete(KEY_MASTER_KEY);
    setServerUrl(null);
    setMasterKey(null);
    setLiveConnected(false);
  }, []);

  const value = useMemo<AuthContextValue>(
    () => ({ ready, serverUrl, masterKey, storeName, api, liveConnected, pulseVersion, signIn, signOut }),
    [ready, serverUrl, masterKey, storeName, api, liveConnected, pulseVersion, signIn, signOut]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider");
  }
  return ctx;
}
