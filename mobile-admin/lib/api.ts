import * as FileSystem from "expo-file-system";
import * as Sharing from "expo-sharing";
import { Linking, Platform } from "react-native";

export interface InventoryKpis {
  active_products: number;
  total_units: number;
  low_stock: number;
  out_of_stock: number;
}

export interface ProductItem {
  item_id: number;
  sku: string;
  name: string;
  category: string;
  unit: string;
  price: number;
  gst_rate: number;
  stock_qty: number;
  reorder_threshold: number;
  reorder_qty: number;
  supplier_name: string;
  aliases: string;
  stock_status: string;
}

export interface StockMovement {
  id: number;
  created_at: string;
  item_name: string;
  delta: number;
  previous_qty: number;
  new_qty: number;
  actor: string;
  reason: string;
}

export interface OrderKpis {
  total_orders: number;
  confirmed_packed: number;
  out_for_delivery: number;
  delivered: number;
  net_revenue: number;
}

export interface OrderSummary {
  order_id: string;
  created_at: string;
  status: string;
  customer_name: string;
  phone: string;
  delivery_address: string;
  telegram_id: string;
  subtotal: number;
  discount_amount: number;
  tax_amount: number;
  total_amount: number;
  stock_deducted: number;
  stock_restored: number;
}

export interface OrderLineItem {
  item_name: string;
  qty: number;
  unit_price: number;
  gst_rate: number;
  gst_amount: number;
  line_total: number;
}

export interface KhataSummary {
  tx_count_today: number;
  credit_sales_today: number;
  cash_collected_today: number;
  new_udhaar_today: number;
  total_outstanding_due: number;
  total_khata_accounts: number;
}

export interface KhataAccount {
  account_id: number;
  customer_name: string;
  phone: string;
  balance_due: number;
  updated_at: string;
}

export interface KhataTransaction {
  id: number;
  created_at: string;
  customer_name: string;
  tx_type: string;
  total_amount: number;
  paid_amount: number;
  due_delta: number;
  balance_after: number;
  note: string;
}

export interface CustomerRecord {
  telegram_id: string;
  name: string;
  phone: string;
  address: string;
  profile_completed: number;
  preferred_language: string;
  loyalty_discount_pct: number;
  order_count: number;
  total_spent: number;
}

export interface ReorderAlertRecord {
  alert_id: number;
  item_name: string;
  sku: string;
  stock_at_alert: number;
  threshold: number;
  suggested_reorder_qty: number;
  status: string;
  created_at: string;
}

export interface NotificationRecord {
  id: number;
  created_at: string;
  telegram_id: string;
  order_id: string | null;
  channel: string;
  status: string;
  message: string;
}

export interface AuditLogRecord {
  id: number;
  created_at: string;
  telegram_id: string;
  model_used: string;
  tool_name: string;
  arguments_json: string;
  result_summary: string;
  is_error: number;
}

export interface StoreSettingsResponse {
  known_models: string[];
  model_settings: {
    active_model: string;
    fallback_models: string[];
  };
  language_mode: string;
  store_profile: {
    store_name: string;
    store_address: string;
    store_phone: string;
    store_gstin: string;
  };
}

export function normalizeBaseUrl(rawUrl: string): string {
  return rawUrl.trim().replace(/\/+$/, "");
}

export function buildWebSocketUrl(baseUrl: string, token = ""): string {
  const clean = normalizeBaseUrl(baseUrl);
  const wsBase = clean.replace(/^https:\/\//i, "wss://").replace(/^http:\/\//i, "ws://");
  return token ? `${wsBase}/ws/live?token=${encodeURIComponent(token)}` : `${wsBase}/ws/live`;
}

export class KiranaApiClient {
  constructor(
    public readonly baseUrl: string,
    public readonly token = ""
  ) {
    this.baseUrl = normalizeBaseUrl(baseUrl);
  }

  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const res = await fetch(`${this.baseUrl}${path}`, {
      ...init,
      headers: {
        ...(this.token ? { Authorization: `Bearer ${this.token}` } : {}),
        ...(init.body && !(init.body instanceof FormData) ? { "Content-Type": "application/json" } : {}),
        ...(init.headers ?? {}),
      },
    });
    const text = await res.text();
    let parsed: Record<string, unknown> = {};
    try {
      parsed = text ? (JSON.parse(text) as Record<string, unknown>) : {};
    } catch {
      throw new Error(`HTTP ${res.status}: ${text.slice(0, 140)}`);
    }
    if (!res.ok) {
      throw new Error(String(parsed.error ?? parsed.detail ?? `Request failed (${res.status})`));
    }
    return parsed as T;
  }

  async verify(): Promise<{ ok: boolean; store: StoreSettingsResponse["store_profile"] }> {
    return this.request("/api/auth/verify", { method: "POST" });
  }

  async getInventory(params: { q?: string; category?: string; status?: string } = {}) {
    const qs = new URLSearchParams();
    if (params.q) qs.set("q", params.q);
    if (params.category && params.category !== "All") qs.set("category", params.category);
    if (params.status && params.status !== "All") qs.set("status", params.status);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return this.request<{ kpis: InventoryKpis; categories: string[]; items: ProductItem[] }>(`/api/inventory${suffix}`);
  }

  async addProduct(payload: Record<string, unknown>) {
    return this.request<{ success: boolean; item?: ProductItem; error?: string }>("/api/inventory", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  async updateProduct(itemId: number, payload: Record<string, unknown>) {
    return this.request<{ success: boolean; item?: ProductItem; error?: string }>(`/api/inventory/${itemId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  }

  async adjustStock(itemId: number, delta: number, reason?: string) {
    return this.request<{ success: boolean; new_stock?: number; error?: string }>(`/api/inventory/${itemId}/adjust`, {
      method: "POST",
      body: JSON.stringify({ delta, reason }),
    });
  }

  async deleteProduct(itemId: number, hard = true) {
    return this.request<{ success: boolean; action?: string; error?: string }>(
      `/api/inventory/${itemId}?hard=${hard ? "true" : "false"}`,
      { method: "DELETE" }
    );
  }

  async importInventoryCsvText(csvText: string) {
    return this.request<{ added: number; errors: string[] }>("/api/inventory/import-csv", {
      method: "POST",
      body: JSON.stringify({ csv_text: csvText }),
    });
  }

  async getMovements() {
    return this.request<{ movements: StockMovement[] }>("/api/inventory/movements");
  }

  async getOrders(params: { status?: string; q?: string } = {}) {
    const qs = new URLSearchParams();
    if (params.status) qs.set("status", params.status);
    if (params.q) qs.set("q", params.q);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return this.request<{ kpis: OrderKpis; orders: OrderSummary[] }>(`/api/orders${suffix}`);
  }

  async getOrderDetail(orderId: string) {
    return this.request<{ order: OrderSummary; items: OrderLineItem[] }>(`/api/orders/${encodeURIComponent(orderId)}`);
  }

  async updateOrderStatus(orderId: string, status: string, notifyCustomer = true) {
    return this.request<{ success: boolean; new_status?: string; error?: string }>(
      `/api/orders/${encodeURIComponent(orderId)}/status`,
      { method: "PATCH", body: JSON.stringify({ status, notify_customer: notifyCustomer }) }
    );
  }

  async deleteOrder(orderId: string, restoreStock = true) {
    return this.request<{ success: boolean; error?: string }>(
      `/api/orders/${encodeURIComponent(orderId)}?restore_stock=${restoreStock ? "true" : "false"}`,
      { method: "DELETE" }
    );
  }

  async sendOrderPdfToCustomer(orderId: string) {
    return this.request<{ success: boolean; deliveries?: Array<{ delivered: boolean; status: string }>; error?: string }>(
      `/api/orders/${encodeURIComponent(orderId)}/send-invoice`,
      { method: "POST" }
    );
  }

  async getKhata() {
    return this.request<{ summary: KhataSummary; accounts: KhataAccount[]; transactions: KhataTransaction[] }>("/api/khata");
  }

  async parseKhata(text: string) {
    return this.request<{
      success: boolean;
      intent: string;
      customer_name?: string;
      total_amount?: number;
      paid_amount?: number;
      amount?: number;
      summary?: KhataSummary;
      balance?: { accounts: KhataAccount[] };
      reminder?: { customer_name: string; balance_due: number; reminder_text: string; whatsapp_url: string; nothing_due?: boolean; message?: string };
      error?: string;
    }>("/api/khata/parse", { method: "POST", body: JSON.stringify({ text }) });
  }

  async recordKhataTx(payload: {
    customer_name: string;
    tx_type: "credit" | "payment";
    total_amount?: number;
    paid_amount?: number;
    amount?: number;
    phone?: string;
    note?: string;
    raw_input?: string;
  }) {
    return this.request<{ success: boolean; customer_name?: string; balance_after?: number; error?: string }>(
      "/api/khata/transactions",
      { method: "POST", body: JSON.stringify(payload) }
    );
  }

  async getKhataReminder(customerName: string) {
    return this.request<{
      success: boolean;
      nothing_due?: boolean;
      customer_name?: string;
      balance_due?: number;
      reminder_text?: string;
      whatsapp_url?: string;
      message?: string;
    }>(`/api/khata/reminder?customer_name=${encodeURIComponent(customerName)}`);
  }

  async transcribeAudioUri(uri: string, mode: "store" | "khata" = "store") {
    const formData = new FormData();
    if (Platform.OS === "web") {
      const resp = await fetch(uri);
      const blob = await resp.blob();
      formData.append("file", blob, "mobile_voice.webm");
    } else {
      formData.append("file", {
        uri,
        name: "mobile_voice.m4a",
        type: "audio/mp4",
      } as unknown as Blob);
    }
    formData.append("mode", mode);
    return this.request<{
      success: boolean;
      text?: string;
      agent_text?: string;
      model_used?: string;
      error?: string;
    }>(`/api/voice/transcribe?mode=${mode}`, {
      method: "POST",
      body: formData,
    });
  }

  async getCustomers() {
    return this.request<{ customers: CustomerRecord[] }>("/api/customers");
  }

  async setCustomerDiscount(telegramId: string, discountPct: number) {
    return this.request<{ success: boolean; error?: string }>(`/api/customers/${encodeURIComponent(telegramId)}/discount`, {
      method: "PATCH",
      body: JSON.stringify({ discount_pct: discountPct }),
    });
  }

  async getAlerts() {
    return this.request<{ alerts: ReorderAlertRecord[] }>("/api/alerts");
  }

  async restockAlert(itemQuery: string, addQty: number) {
    return this.request<{ success: boolean; new_stock?: number; error?: string }>("/api/alerts/restock", {
      method: "POST",
      body: JSON.stringify({ item_query: itemQuery, add_qty: addQty }),
    });
  }

  async getNotifications(channel = "all") {
    return this.request<{ notifications: NotificationRecord[] }>(
      `/api/notifications?channel=${encodeURIComponent(channel)}`
    );
  }

  async getAuditLogs() {
    return this.request<{ audit_logs: AuditLogRecord[] }>("/api/audit-logs");
  }

  async getSettings() {
    return this.request<StoreSettingsResponse>("/api/settings");
  }

  async saveModelSettings(activeModel: string, fallbackModels: string[]) {
    return this.request<{ success: boolean }>("/api/settings/model", {
      method: "PUT",
      body: JSON.stringify({ active_model: activeModel, fallback_models: fallbackModels }),
    });
  }

  async saveLanguageMode(languageMode: string) {
    return this.request<{ success: boolean }>("/api/settings/language", {
      method: "PUT",
      body: JSON.stringify({ language_mode: languageMode }),
    });
  }

  async saveStoreProfile(profile: StoreSettingsResponse["store_profile"]) {
    return this.request<{ success: boolean }>("/api/settings/store", {
      method: "PUT",
      body: JSON.stringify(profile),
    });
  }

  async sendAdminChat(message: string, sessionId = "mobile_admin") {
    return this.request<{
      reply: string;
      model_used: string;
      effective_language: string;
      tool_calls_made: Array<{ tool: string; is_error: boolean }>;
    }>("/api/admin/chat", {
      method: "POST",
      body: JSON.stringify({ message, session_id: sessionId }),
    });
  }

  async clearAdminChat(sessionId = "mobile_admin") {
    return this.request<{ ok: boolean }>("/api/admin/chat/clear", {
      method: "POST",
      body: JSON.stringify({ session_id: sessionId }),
    });
  }

  async downloadAndShare(path: string, filename: string, mimeType: string) {
    const sep = path.includes("?") ? "&" : "?";
    const tokenizedUrl = this.token
      ? `${this.baseUrl}${path}${sep}token=${encodeURIComponent(this.token)}`
      : `${this.baseUrl}${path}`;
    if (Platform.OS === "web") {
      await Linking.openURL(tokenizedUrl);
      return;
    }
    const baseDir = FileSystem.cacheDirectory ?? FileSystem.documentDirectory;
    if (!baseDir) {
      throw new Error("Local file directory unavailable on device.");
    }
    const dest = `${baseDir}${filename}`;
    const result = await FileSystem.downloadAsync(`${this.baseUrl}${path}`, dest, {
      headers: this.token ? { Authorization: `Bearer ${this.token}` } : {},
    });
    if (result.status !== 200) {
      throw new Error(`Download failed (HTTP ${result.status})`);
    }
    const canShare = await Sharing.isAvailableAsync();
    if (!canShare) {
      throw new Error(`Saved to ${result.uri} (sharing unavailable)`);
    }
    await Sharing.shareAsync(result.uri, { mimeType, dialogTitle: filename });
  }
}
