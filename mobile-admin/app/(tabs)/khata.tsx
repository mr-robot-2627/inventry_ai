import { Ionicons } from "@expo/vector-icons";
import { Audio } from "expo-av";
import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  FlatList,
  Linking,
  Modal,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import { KhataAccount, KhataSummary, KhataTransaction } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { COLORS, formatINR } from "../../lib/theme";

interface PendingKhata {
  customer_name: string;
  tx_type: "credit" | "payment";
  total_amount?: number;
  paid_amount?: number;
  amount?: number;
  raw_input?: string;
}

export default function KhataScreen() {
  const { api, pulseVersion } = useAuth();
  const [summary, setSummary] = useState<KhataSummary>({
    tx_count_today: 0,
    credit_sales_today: 0,
    cash_collected_today: 0,
    new_udhaar_today: 0,
    total_outstanding_due: 0,
    total_khata_accounts: 0,
  });
  const [accounts, setAccounts] = useState<KhataAccount[]>([]);
  const [transactions, setTransactions] = useState<KhataTransaction[]>([]);
  const [subTab, setSubTab] = useState<"balances" | "history">("balances");
  const [command, setCommand] = useState("");
  const [pending, setPending] = useState<PendingKhata | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);

  // Recording state
  const [recording, setRecording] = useState(false);
  const recRef = useRef<Audio.Recording | null>(null);

  // Manual entry modal
  const [manualOpen, setManualOpen] = useState(false);
  const [mName, setMName] = useState("");
  const [mPhone, setMPhone] = useState("");
  const [mType, setMType] = useState<"credit" | "payment">("credit");
  const [mTotal, setMTotal] = useState("100");
  const [mPaid, setMPaid] = useState("0");
  const [mNote, setMNote] = useState("");

  const loadData = useCallback(async () => {
    if (!api) return;
    try {
      const res = await api.getKhata();
      setSummary(res.summary);
      setAccounts(res.accounts);
      setTransactions(res.transactions);
    } catch (err) {
      Alert.alert("Khata Error", err instanceof Error ? err.message : "Error loading Khata");
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [api]);

  useEffect(() => {
    loadData();
  }, [loadData, pulseVersion]);

  const handleUtterance = async (rawText: string) => {
    if (!api || !rawText.trim()) return;
    try {
      const parsed = await api.parseKhata(rawText);
      if (parsed.intent === "confirm" && pending) {
        const saved = await api.recordKhataTx(pending);
        setPending(null);
        setFeedback(`Saved! ${saved.customer_name} naya baaki: ${formatINR(saved.balance_after)}`);
        await loadData();
        return;
      }
      if (parsed.intent === "cancel") {
        setPending(null);
        setFeedback("Entry cancelled.");
        return;
      }
      if (parsed.intent === "summary" && parsed.summary) {
        setFeedback(
          `Aaj ki bikri: ${formatINR(parsed.summary.credit_sales_today)} | Cash: ${formatINR(parsed.summary.cash_collected_today)}`
        );
        return;
      }
      if (parsed.intent === "query" && parsed.balance?.accounts) {
        const line = parsed.balance.accounts.map((a) => `${a.customer_name}: ${formatINR(a.balance_due)}`).join(" | ");
        setFeedback(line);
        return;
      }
      if (parsed.intent === "remind" && parsed.reminder) {
        if (parsed.reminder.nothing_due) {
          setFeedback(parsed.reminder.message || "Nothing due.");
        } else {
          await Linking.openURL(parsed.reminder.whatsapp_url);
        }
        return;
      }
      if (parsed.intent === "credit" && parsed.customer_name) {
        setPending({
          customer_name: parsed.customer_name,
          tx_type: "credit",
          total_amount: parsed.total_amount ?? 0,
          paid_amount: parsed.paid_amount ?? 0,
          raw_input: rawText,
        });
        setFeedback(null);
        return;
      }
      if (parsed.intent === "payment" && parsed.customer_name) {
        setPending({
          customer_name: parsed.customer_name,
          tx_type: "payment",
          amount: parsed.amount ?? 0,
          raw_input: rawText,
        });
        setFeedback(null);
      }
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Could not understand command.");
    }
  };

  const toggleRecording = async () => {
    if (!api) return;
    if (recording && recRef.current) {
      setRecording(false);
      try {
        await recRef.current.stopAndUnloadAsync();
        const uri = recRef.current.getURI();
        recRef.current = null;
        if (uri) {
          setFeedback("Transcribing Hindi/Hinglish voice...");
          const tr = await api.transcribeAudioUri(uri, "khata");
          if (tr.success && tr.text) {
            setCommand(tr.text);
            await handleUtterance(tr.text);
          } else {
            setFeedback(tr.error || "Voice unclear, please try again.");
          }
        }
      } catch (err) {
        setFeedback(err instanceof Error ? err.message : "Audio error");
      }
      return;
    }

    try {
      const perm = await Audio.requestPermissionsAsync();
      if (!perm.granted) {
        Alert.alert("Microphone Permission", "Enable microphone access to dictate Khata entries.");
        return;
      }
      await Audio.setAudioModeAsync({ allowsRecordingIOS: true, playsInSilentModeIOS: true });
      const { recording: rec } = await Audio.Recording.createAsync(Audio.RecordingOptionsPresets.HIGH_QUALITY);
      recRef.current = rec;
      setRecording(true);
    } catch (err) {
      Alert.alert("Mic Error", err instanceof Error ? err.message : "Could not start recording");
    }
  };

  const confirmPending = async () => {
    if (!api || !pending) return;
    try {
      const res = await api.recordKhataTx(pending);
      setPending(null);
      setCommand("");
      setFeedback(`Saved! ${res.customer_name} baaki: ${formatINR(res.balance_after)}`);
      await loadData();
    } catch (err) {
      Alert.alert("Save Failed", err instanceof Error ? err.message : "Error");
    }
  };

  const handleManualSave = async () => {
    if (!api || !mName.trim()) {
      Alert.alert("Missing name", "Customer name is required.");
      return;
    }
    try {
      const res = await api.recordKhataTx({
        customer_name: mName.trim(),
        tx_type: mType,
        total_amount: mType === "credit" ? Number(mTotal) : 0,
        paid_amount: mType === "credit" ? Number(mPaid) : 0,
        amount: mType === "payment" ? Number(mTotal) : 0,
        phone: mPhone.trim(),
        note: mNote.trim(),
      });
      setManualOpen(false);
      setMName("");
      setMPhone("");
      setMNote("");
      setFeedback(`Saved! ${res.customer_name} baaki: ${formatINR(res.balance_after)}`);
      await loadData();
    } catch (err) {
      Alert.alert("Save Failed", err instanceof Error ? err.message : "Error");
    }
  };

  const openWhatsAppReminder = async (name: string) => {
    if (!api) return;
    try {
      const rem = await api.getKhataReminder(name);
      if (rem.whatsapp_url) {
        await Linking.openURL(rem.whatsapp_url);
      }
    } catch (err) {
      Alert.alert("Reminder Error", err instanceof Error ? err.message : "Error");
    }
  };

  return (
    <View style={styles.container}>
      <ScrollView horizontal showsHorizontalScrollIndicator={false} style={styles.kpiScroll} contentContainerStyle={styles.kpiRow}>
        <View style={styles.kpiChip}><Text style={[styles.kpiVal, { color: COLORS.danger }]}>{formatINR(summary.total_outstanding_due)}</Text><Text style={styles.kpiLbl}>Total Baaki</Text></View>
        <View style={styles.kpiChip}><Text style={styles.kpiVal}>{formatINR(summary.credit_sales_today)}</Text><Text style={styles.kpiLbl}>Aaj ki Bikri</Text></View>
        <View style={styles.kpiChip}><Text style={[styles.kpiVal, { color: COLORS.primary }]}>{formatINR(summary.cash_collected_today)}</Text><Text style={styles.kpiLbl}>Cash Today</Text></View>
        <View style={styles.kpiChip}><Text style={styles.kpiVal}>{summary.total_khata_accounts}</Text><Text style={styles.kpiLbl}>Accounts</Text></View>
      </ScrollView>

      {/* Voice + Command Bar */}
      <View style={styles.cmdBox}>
        <View style={styles.cmdRow}>
          <Pressable style={[styles.micBtn, recording && { backgroundColor: COLORS.danger }]} onPress={toggleRecording}>
            <Ionicons name={recording ? "stop" : "mic"} size={20} color={COLORS.white} />
          </Pressable>
          <TextInput
            value={command}
            onChangeText={setCommand}
            placeholder="Ramesh ji ne 450 ka saman liya, 200 diye"
            style={styles.cmdInput}
          />
          <Pressable style={styles.sendBtn} onPress={() => handleUtterance(command)}>
            <Ionicons name="send" size={16} color={COLORS.white} />
          </Pressable>
        </View>

        {pending ? (
          <View style={styles.confirmCard}>
            <Text style={{ fontWeight: "700", color: COLORS.text }}>
              {pending.tx_type === "credit"
                ? `Credit: ${pending.customer_name} • Total ${formatINR(pending.total_amount)} • Paid ${formatINR(pending.paid_amount)}`
                : `Payment: ${pending.customer_name} paid ${formatINR(pending.amount)}`}
            </Text>
            <View style={{ flexDirection: "row", gap: 8, marginTop: 8 }}>
              <Pressable style={styles.saveBtn} onPress={confirmPending}><Text style={styles.btnTxt}>Haan, save</Text></Pressable>
              <Pressable style={styles.cancelBtn} onPress={() => setPending(null)}><Text>Cancel</Text></Pressable>
            </View>
          </View>
        ) : null}

        {feedback ? <Text style={styles.feedbackText}>{feedback}</Text> : null}

        <View style={styles.subActionRow}>
          <Pressable style={styles.smallBtn} onPress={() => setManualOpen(true)}>
            <Text style={styles.smallBtnTxt}>+ Manual Entry</Text>
          </Pressable>
          <Pressable
            style={styles.smallBtn}
            onPress={() => api?.downloadAndShare("/api/khata/balances.csv", "khata-balances.csv", "text/csv")}
          >
            <Text style={styles.smallBtnTxt}>Balances CSV</Text>
          </Pressable>
          <Pressable
            style={styles.smallBtn}
            onPress={() => api?.downloadAndShare("/api/khata/history.csv", "khata-history.csv", "text/csv")}
          >
            <Text style={styles.smallBtnTxt}>History CSV</Text>
          </Pressable>
        </View>
      </View>

      <View style={styles.tabSwitch}>
        <Pressable style={[styles.tabPill, subTab === "balances" && styles.tabPillActive]} onPress={() => setSubTab("balances")}>
          <Text style={[styles.tabTxt, subTab === "balances" && styles.tabTxtActive]}>Balances</Text>
        </Pressable>
        <Pressable style={[styles.tabPill, subTab === "history" && styles.tabPillActive]} onPress={() => setSubTab("history")}>
          <Text style={[styles.tabTxt, subTab === "history" && styles.tabTxtActive]}>Transactions</Text>
        </Pressable>
      </View>

      {loading ? (
        <ActivityIndicator size="large" color={COLORS.primary} style={{ marginTop: 32 }} />
      ) : subTab === "balances" ? (
        <FlatList
          data={accounts}
          keyExtractor={(a) => String(a.account_id)}
          refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => { setRefreshing(true); loadData(); }} />}
          contentContainerStyle={{ padding: 12, paddingBottom: 32 }}
          ListEmptyComponent={<Text style={styles.empty}>No khata accounts yet.</Text>}
          renderItem={({ item }) => (
            <View style={styles.card}>
              <View style={{ flex: 1 }}>
                <Text style={styles.accName}>{item.customer_name}</Text>
                <Text style={styles.accPhone}>{item.phone || "No phone"} • Updated {item.updated_at}</Text>
              </View>
              <View style={{ alignItems: "flex-end", gap: 6 }}>
                <Text style={[styles.dueAmt, { color: item.balance_due > 0 ? COLORS.danger : COLORS.primary }]}>
                  {formatINR(item.balance_due)}
                </Text>
                {item.balance_due > 0 ? (
                  <Pressable style={styles.waBtn} onPress={() => openWhatsAppReminder(item.customer_name)}>
                    <Ionicons name="logo-whatsapp" size={14} color={COLORS.white} />
                    <Text style={styles.btnTxt}>Remind</Text>
                  </Pressable>
                ) : null}
              </View>
            </View>
          )}
        />
      ) : (
        <FlatList
          data={transactions}
          keyExtractor={(t) => String(t.id)}
          refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => { setRefreshing(true); loadData(); }} />}
          contentContainerStyle={{ padding: 12, paddingBottom: 32 }}
          ListEmptyComponent={<Text style={styles.empty}>No khata transactions yet.</Text>}
          renderItem={({ item }) => (
            <View style={styles.card}>
              <View style={{ flex: 1 }}>
                <Text style={styles.accName}>{item.customer_name} • {item.tx_type.toUpperCase()}</Text>
                <Text style={styles.accPhone}>{item.created_at}{item.note ? ` • ${item.note}` : ""}</Text>
              </View>
              <View style={{ alignItems: "flex-end" }}>
                <Text style={{ fontWeight: "700", color: item.due_delta > 0 ? COLORS.danger : COLORS.primary }}>
                  {item.due_delta > 0 ? `+${formatINR(item.due_delta)}` : formatINR(item.due_delta)}
                </Text>
                <Text style={styles.accPhone}>Bal: {formatINR(item.balance_after)}</Text>
              </View>
            </View>
          )}
        />
      )}

      {/* Manual Khata Modal */}
      <Modal visible={manualOpen} animationType="slide" transparent>
        <View style={styles.modalBackdrop}>
          <View style={styles.modalCard}>
            <Text style={styles.modalTitle}>Manual Khata Entry</Text>
            <View style={{ flexDirection: "row", gap: 8, marginBottom: 10 }}>
              {(["credit", "payment"] as const).map((t) => (
                <Pressable key={t} style={[styles.tabPill, mType === t && styles.tabPillActive]} onPress={() => setMType(t)}>
                  <Text style={[styles.tabTxt, mType === t && styles.tabTxtActive]}>{t.toUpperCase()}</Text>
                </Pressable>
              ))}
            </View>
            <TextInput style={styles.modalInput} placeholder="Customer Name *" value={mName} onChangeText={setMName} />
            <TextInput style={styles.modalInput} placeholder="Phone (for WhatsApp)" value={mPhone} onChangeText={setMPhone} />
            <TextInput style={styles.modalInput} placeholder="Total / Amount (₹)" keyboardType="decimal-pad" value={mTotal} onChangeText={setMTotal} />
            {mType === "credit" ? (
              <TextInput style={styles.modalInput} placeholder="Paid Now (₹)" keyboardType="decimal-pad" value={mPaid} onChangeText={setMPaid} />
            ) : null}
            <TextInput style={styles.modalInput} placeholder="Note (optional)" value={mNote} onChangeText={setMNote} />
            <View style={{ flexDirection: "row", justifyContent: "flex-end", gap: 8, marginTop: 10 }}>
              <Pressable style={styles.cancelBtn} onPress={() => setManualOpen(false)}><Text>Cancel</Text></Pressable>
              <Pressable style={styles.saveBtn} onPress={handleManualSave}><Text style={styles.btnTxt}>Save</Text></Pressable>
            </View>
          </View>
        </View>
      </Modal>
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: COLORS.bg },
  kpiScroll: { maxHeight: 74, flexGrow: 0 },
  kpiRow: { paddingHorizontal: 12, paddingVertical: 10, gap: 8 },
  kpiChip: { backgroundColor: COLORS.card, borderWidth: 1, borderColor: COLORS.border, borderRadius: 12, paddingHorizontal: 14, paddingVertical: 8, minWidth: 92, alignItems: "center" },
  kpiVal: { fontSize: 15, fontWeight: "700", color: COLORS.text },
  kpiLbl: { fontSize: 11, color: COLORS.textMuted },
  cmdBox: { backgroundColor: COLORS.card, marginHorizontal: 12, borderRadius: 14, padding: 12, borderWidth: 1, borderColor: COLORS.border },
  cmdRow: { flexDirection: "row", gap: 8, alignItems: "center" },
  micBtn: { backgroundColor: COLORS.navy, width: 40, height: 40, borderRadius: 10, alignItems: "center", justifyContent: "center" },
  cmdInput: { flex: 1, borderWidth: 1, borderColor: COLORS.border, borderRadius: 10, paddingHorizontal: 10, paddingVertical: 8, backgroundColor: COLORS.bg },
  sendBtn: { backgroundColor: COLORS.primary, width: 40, height: 40, borderRadius: 10, alignItems: "center", justifyContent: "center" },
  confirmCard: { marginTop: 10, padding: 10, borderRadius: 10, backgroundColor: COLORS.amberBg, borderWidth: 1, borderColor: COLORS.amber },
  feedbackText: { marginTop: 8, fontSize: 13, fontWeight: "600", color: COLORS.blue },
  subActionRow: { flexDirection: "row", gap: 8, marginTop: 10 },
  smallBtn: { borderWidth: 1, borderColor: COLORS.border, borderRadius: 8, paddingHorizontal: 10, paddingVertical: 6, backgroundColor: COLORS.bg },
  smallBtnTxt: { fontSize: 12, fontWeight: "600", color: COLORS.text },
  tabSwitch: { flexDirection: "row", paddingHorizontal: 12, marginTop: 10, gap: 8 },
  tabPill: { paddingHorizontal: 14, paddingVertical: 7, borderRadius: 16, backgroundColor: COLORS.card, borderWidth: 1, borderColor: COLORS.border },
  tabPillActive: { backgroundColor: COLORS.navy, borderColor: COLORS.navy },
  tabTxt: { fontSize: 12, fontWeight: "700", color: COLORS.text },
  tabTxtActive: { color: COLORS.white },
  card: { flexDirection: "row", alignItems: "center", backgroundColor: COLORS.card, borderRadius: 12, padding: 12, marginBottom: 8, borderWidth: 1, borderColor: COLORS.border },
  accName: { fontSize: 15, fontWeight: "700", color: COLORS.text },
  accPhone: { fontSize: 12, color: COLORS.textMuted, marginTop: 2 },
  dueAmt: { fontSize: 16, fontWeight: "700" },
  waBtn: { flexDirection: "row", alignItems: "center", gap: 4, backgroundColor: "#16A34A", paddingHorizontal: 10, paddingVertical: 5, borderRadius: 8 },
  saveBtn: { backgroundColor: COLORS.primary, paddingHorizontal: 14, paddingVertical: 8, borderRadius: 8 },
  cancelBtn: { borderWidth: 1, borderColor: COLORS.border, paddingHorizontal: 14, paddingVertical: 8, borderRadius: 8 },
  btnTxt: { color: COLORS.white, fontWeight: "700", fontSize: 12 },
  empty: { textAlign: "center", color: COLORS.textMuted, marginTop: 32 },
  modalBackdrop: { flex: 1, backgroundColor: "rgba(15,23,42,0.45)", justifyContent: "center", padding: 16 },
  modalCard: { backgroundColor: COLORS.card, borderRadius: 16, padding: 18 },
  modalTitle: { fontSize: 18, fontWeight: "700", color: COLORS.text, marginBottom: 10 },
  modalInput: { borderWidth: 1, borderColor: COLORS.border, borderRadius: 10, paddingHorizontal: 10, paddingVertical: 9, marginBottom: 8, backgroundColor: COLORS.bg },
});
