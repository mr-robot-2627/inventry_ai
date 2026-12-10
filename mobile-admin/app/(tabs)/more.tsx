import { router } from "expo-router";
import React, { useCallback, useEffect, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  FlatList,
  Modal,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import {
  AuditLogRecord,
  CustomerRecord,
  NotificationRecord,
  ReorderAlertRecord,
  StoreSettingsResponse,
} from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { COLORS, formatINR } from "../../lib/theme";

type SubSection = "crm" | "alerts" | "logs" | "settings";

export default function MoreScreen() {
  const { api, signOut, pulseVersion } = useAuth();
  const [section, setSection] = useState<SubSection>("crm");
  const [loading, setLoading] = useState(true);

  const [customers, setCustomers] = useState<CustomerRecord[]>([]);
  const [alerts, setAlerts] = useState<ReorderAlertRecord[]>([]);
  const [notifs, setNotifs] = useState<NotificationRecord[]>([]);
  const [audits, setAudits] = useState<AuditLogRecord[]>([]);
  const [settings, setSettings] = useState<StoreSettingsResponse | null>(null);

  const [discTarget, setDiscTarget] = useState<CustomerRecord | null>(null);
  const [discVal, setDiscVal] = useState("5");

  const [sName, setSName] = useState("");
  const [sAddr, setSAddr] = useState("");
  const [sPhone, setSPhone] = useState("");
  const [sGstin, setSGstin] = useState("");

  const loadSection = useCallback(async () => {
    if (!api) return;
    setLoading(true);
    try {
      if (section === "crm") {
        setCustomers((await api.getCustomers()).customers);
      } else if (section === "alerts") {
        setAlerts((await api.getAlerts()).alerts);
      } else if (section === "logs") {
        const [n, a] = await Promise.all([api.getNotifications(), api.getAuditLogs()]);
        setNotifs(n.notifications);
        setAudits(a.audit_logs);
      } else {
        const cfg = await api.getSettings();
        setSettings(cfg);
        setSName(cfg.store_profile.store_name);
        setSAddr(cfg.store_profile.store_address);
        setSPhone(cfg.store_profile.store_phone);
        setSGstin(cfg.store_profile.store_gstin);
      }
    } catch (err) {
      Alert.alert("Load Error", err instanceof Error ? err.message : "Error");
    } finally {
      setLoading(false);
    }
  }, [api, section]);

  useEffect(() => {
    loadSection();
  }, [loadSection, pulseVersion]);

  const handleSaveDiscount = async () => {
    if (!api || !discTarget) return;
    try {
      await api.setCustomerDiscount(discTarget.telegram_id, Number(discVal));
      setDiscTarget(null);
      await loadSection();
    } catch (err) {
      Alert.alert("Discount Error", err instanceof Error ? err.message : "Error");
    }
  };

  const handleRestock = async (sku: string, qty: number) => {
    if (!api) return;
    try {
      await api.restockAlert(sku, qty || 20);
      await loadSection();
    } catch (err) {
      Alert.alert("Restock Error", err instanceof Error ? err.message : "Error");
    }
  };

  const handleDisconnect = async () => {
    await signOut();
    router.replace("/login");
  };

  return (
    <View style={styles.container}>
      <View style={styles.tabRow}>
        {(["crm", "alerts", "logs", "settings"] as const).map((sec) => (
          <Pressable key={sec} style={[styles.tabPill, section === sec && styles.tabPillActive]} onPress={() => setSection(sec)}>
            <Text style={[styles.tabTxt, section === sec && styles.tabTxtActive]}>{sec.toUpperCase()}</Text>
          </Pressable>
        ))}
      </View>

      {loading ? (
        <ActivityIndicator size="large" color={COLORS.primary} style={{ marginTop: 40 }} />
      ) : section === "crm" ? (
        <FlatList
          data={customers}
          keyExtractor={(c) => c.telegram_id}
          contentContainerStyle={{ padding: 12 }}
          ListEmptyComponent={<Text style={styles.empty}>No customers registered yet.</Text>}
          renderItem={({ item }) => (
            <Pressable
              style={styles.card}
              onPress={() => {
                setDiscTarget(item);
                setDiscVal(String(item.loyalty_discount_pct || 0));
              }}
            >
              <View style={{ flex: 1 }}>
                <Text style={styles.title}>{item.name || "Unnamed"} ({item.telegram_id})</Text>
                <Text style={styles.sub}>{item.phone || "No phone"} • {item.preferred_language} • Orders: {item.order_count}</Text>
                <Text style={styles.sub}>{item.address || "No address"}</Text>
              </View>
              <View style={{ alignItems: "flex-end" }}>
                <Text style={{ fontWeight: "700", color: COLORS.text }}>{formatINR(item.total_spent)}</Text>
                <Text style={{ fontSize: 12, color: COLORS.primary, fontWeight: "700" }}>{item.loyalty_discount_pct}% off</Text>
              </View>
            </Pressable>
          )}
        />
      ) : section === "alerts" ? (
        <FlatList
          data={alerts}
          keyExtractor={(a) => String(a.alert_id)}
          contentContainerStyle={{ padding: 12 }}
          ListEmptyComponent={<Text style={styles.empty}>No low-stock reorder alerts yet.</Text>}
          renderItem={({ item }) => (
            <View style={styles.card}>
              <View style={{ flex: 1 }}>
                <Text style={styles.title}>{item.item_name} ({item.sku})</Text>
                <Text style={styles.sub}>
                  Stock at alert: {item.stock_at_alert} (min {item.threshold}) • Status: {item.status}
                </Text>
              </View>
              {item.status === "sent" ? (
                <Pressable style={styles.saveBtn} onPress={() => handleRestock(item.sku, item.suggested_reorder_qty)}>
                  <Text style={styles.btnTxt}>+{item.suggested_reorder_qty}</Text>
                </Pressable>
              ) : null}
            </View>
          )}
        />
      ) : section === "logs" ? (
        <ScrollView contentContainerStyle={{ padding: 12 }}>
          <Text style={styles.secHeader}>Recent Notifications</Text>
          {notifs.slice(0, 20).map((n) => (
            <View key={`n_${n.id}`} style={styles.logCard}>
              <Text style={styles.title}>{n.channel.toUpperCase()} • {n.telegram_id} ({n.status})</Text>
              <Text style={styles.sub} numberOfLines={2}>{n.message}</Text>
            </View>
          ))}
          <Text style={styles.secHeader}>MCP Tool Audit Log</Text>
          {audits.slice(0, 20).map((a) => (
            <View key={`a_${a.id}`} style={styles.logCard}>
              <Text style={styles.title}>{a.tool_name} • {a.model_used}</Text>
              <Text style={styles.sub} numberOfLines={2}>{a.result_summary}</Text>
            </View>
          ))}
        </ScrollView>
      ) : (
        <ScrollView contentContainerStyle={{ padding: 14 }}>
          {settings ? (
            <>
              <Text style={styles.secHeader}>Primary Groq AI Model</Text>
              <View style={{ gap: 6 }}>
                {settings.known_models.map((m) => (
                  <Pressable
                    key={m}
                    style={[styles.card, settings.model_settings.active_model === m && { borderColor: COLORS.primary, backgroundColor: COLORS.primaryBg }]}
                    onPress={async () => {
                      await api?.saveModelSettings(m, settings.model_settings.fallback_models);
                      await loadSection();
                    }}
                  >
                    <Text style={{ fontWeight: "700", color: COLORS.text }}>{m}</Text>
                    {settings.model_settings.active_model === m ? <Text style={{ color: COLORS.primary, fontWeight: "700" }}>Active</Text> : null}
                  </Pressable>
                ))}
              </View>

              <Text style={styles.secHeader}>Store Language Mode</Text>
              <View style={{ flexDirection: "row", gap: 6, flexWrap: "wrap" }}>
                {(["auto_per_user", "english_only", "hinglish_only"] as const).map((lm) => (
                  <Pressable
                    key={lm}
                    style={[styles.tabPill, settings.language_mode === lm && styles.tabPillActive]}
                    onPress={async () => {
                      await api?.saveLanguageMode(lm);
                      await loadSection();
                    }}
                  >
                    <Text style={[styles.tabTxt, settings.language_mode === lm && styles.tabTxtActive]}>{lm}</Text>
                  </Pressable>
                ))}
              </View>

              <Text style={styles.secHeader}>Store Invoice Details</Text>
              <TextInput style={styles.input} value={sName} onChangeText={setSName} placeholder="Store Name" />
              <TextInput style={styles.input} value={sAddr} onChangeText={setSAddr} placeholder="Store Address" />
              <TextInput style={styles.input} value={sPhone} onChangeText={setSPhone} placeholder="Store Phone" />
              <TextInput style={styles.input} value={sGstin} onChangeText={setSGstin} placeholder="GSTIN" />
              <Pressable
                style={[styles.saveBtn, { marginTop: 4 }]}
                onPress={async () => {
                  await api?.saveStoreProfile({ store_name: sName, store_address: sAddr, store_phone: sPhone, store_gstin: sGstin });
                  Alert.alert("Saved", "Store invoice profile updated.");
                }}
              >
                <Text style={styles.btnTxt}>Save Store Profile</Text>
              </Pressable>
            </>
          ) : null}

          <Pressable style={styles.logoutBtn} onPress={handleDisconnect}>
            <Text style={styles.btnTxt}>Disconnect / Switch Store</Text>
          </Pressable>
        </ScrollView>
      )}

      <Modal visible={discTarget !== null} animationType="fade" transparent>
        <View style={styles.modalBackdrop}>
          <View style={styles.modalCard}>
            <Text style={styles.title}>Set Loyalty Discount (%)</Text>
            <Text style={[styles.sub, { marginBottom: 10 }]}>{discTarget?.name || discTarget?.telegram_id}</Text>
            <TextInput style={styles.input} keyboardType="decimal-pad" value={discVal} onChangeText={setDiscVal} />
            <View style={{ flexDirection: "row", justifyContent: "flex-end", gap: 8 }}>
              <Pressable style={styles.cancelBtn} onPress={() => setDiscTarget(null)}><Text>Cancel</Text></Pressable>
              <Pressable style={styles.saveBtn} onPress={handleSaveDiscount}><Text style={styles.btnTxt}>Save</Text></Pressable>
            </View>
          </View>
        </View>
      </Modal>
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: COLORS.bg },
  tabRow: { flexDirection: "row", padding: 12, gap: 6 },
  tabPill: { paddingHorizontal: 12, paddingVertical: 7, borderRadius: 16, backgroundColor: COLORS.card, borderWidth: 1, borderColor: COLORS.border },
  tabPillActive: { backgroundColor: COLORS.navy, borderColor: COLORS.navy },
  tabTxt: { fontSize: 12, fontWeight: "700", color: COLORS.text },
  tabTxtActive: { color: COLORS.white },
  card: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", backgroundColor: COLORS.card, borderRadius: 12, padding: 12, marginBottom: 8, borderWidth: 1, borderColor: COLORS.border },
  logCard: { backgroundColor: COLORS.card, borderRadius: 10, padding: 10, marginBottom: 6, borderWidth: 1, borderColor: COLORS.border },
  title: { fontSize: 14, fontWeight: "700", color: COLORS.text },
  sub: { fontSize: 12, color: COLORS.textMuted, marginTop: 2 },
  secHeader: { fontSize: 14, fontWeight: "700", color: COLORS.text, marginTop: 14, marginBottom: 8 },
  input: { borderWidth: 1, borderColor: COLORS.border, borderRadius: 10, paddingHorizontal: 10, paddingVertical: 9, marginBottom: 8, backgroundColor: COLORS.card },
  saveBtn: { backgroundColor: COLORS.primary, paddingHorizontal: 14, paddingVertical: 10, borderRadius: 10, alignItems: "center" },
  cancelBtn: { borderWidth: 1, borderColor: COLORS.border, paddingHorizontal: 14, paddingVertical: 10, borderRadius: 10 },
  logoutBtn: { marginTop: 24, backgroundColor: COLORS.danger, paddingVertical: 12, borderRadius: 10, alignItems: "center" },
  btnTxt: { color: COLORS.white, fontWeight: "700" },
  empty: { textAlign: "center", color: COLORS.textMuted, marginTop: 32 },
  modalBackdrop: { flex: 1, backgroundColor: "rgba(15,23,42,0.45)", justifyContent: "center", padding: 20 },
  modalCard: { backgroundColor: COLORS.card, borderRadius: 16, padding: 18 },
});
