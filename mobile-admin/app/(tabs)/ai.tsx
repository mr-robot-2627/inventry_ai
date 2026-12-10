import { Ionicons } from "@expo/vector-icons";
import { Audio } from "expo-av";
import React, { useRef, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  FlatList,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import { useAuth } from "../../lib/auth";
import { COLORS } from "../../lib/theme";

interface ChatBubble {
  id: string;
  role: "user" | "assistant";
  content: string;
  meta?: string;
}

const SUGGESTIONS = [
  "What is today's revenue?",
  "Show all stocks and low stock items",
  "List recent orders",
  "Today's digital khata summary",
];

export default function AiChatScreen() {
  const { api } = useAuth();
  const [messages, setMessages] = useState<ChatBubble[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [recording, setRecording] = useState(false);
  const recRef = useRef<Audio.Recording | null>(null);

  const sendMessage = async (rawText: string) => {
    const clean = rawText.trim();
    if (!api || !clean || busy) return;
    setInput("");
    const userMsg: ChatBubble = { id: `u_${Date.now()}`, role: "user", content: clean };
    setMessages((prev) => [...prev, userMsg]);
    setBusy(true);
    try {
      const res = await api.sendAdminChat(clean, "mobile_admin");
      const toolsStr = res.tool_calls_made.map((t) => t.tool).join(", ") || "none";
      setMessages((prev) => [
        ...prev,
        {
          id: `a_${Date.now()}`,
          role: "assistant",
          content: res.reply,
          meta: `${res.model_used} • tools: ${toolsStr}`,
        },
      ]);
    } catch (err) {
      Alert.alert("AI Chat Error", err instanceof Error ? err.message : "Failed to reach Master Admin AI");
    } finally {
      setBusy(false);
    }
  };

  const toggleMic = async () => {
    if (!api) return;
    if (recording && recRef.current) {
      setRecording(false);
      setBusy(true);
      try {
        await recRef.current.stopAndUnloadAsync();
        const uri = recRef.current.getURI();
        recRef.current = null;
        if (uri) {
          const tr = await api.transcribeAudioUri(uri, "store");
          if (tr.success && tr.text) {
            setBusy(false);
            await sendMessage(tr.agent_text || tr.text);
            return;
          }
          Alert.alert("Voice Transcription", tr.error || "Could not understand voice note.");
        }
      } catch (err) {
        Alert.alert("Mic Error", err instanceof Error ? err.message : "Error");
      } finally {
        setBusy(false);
      }
      return;
    }

    try {
      const perm = await Audio.requestPermissionsAsync();
      if (!perm.granted) {
        Alert.alert("Microphone Permission", "Allow microphone access to speak to Master Admin AI.");
        return;
      }
      await Audio.setAudioModeAsync({ allowsRecordingIOS: true, playsInSilentModeIOS: true });
      const { recording: rec } = await Audio.Recording.createAsync(Audio.RecordingOptionsPresets.HIGH_QUALITY);
      recRef.current = rec;
      setRecording(true);
    } catch (err) {
      Alert.alert("Mic Error", err instanceof Error ? err.message : "Error");
    }
  };

  const handleClear = async () => {
    if (!api) return;
    await api.clearAdminChat("mobile_admin");
    setMessages([]);
  };

  return (
    <KeyboardAvoidingView
      behavior={Platform.OS === "ios" ? "padding" : undefined}
      keyboardVerticalOffset={90}
      style={styles.container}
    >
      <View style={styles.topRow}>
        <Text style={styles.topNote}>Master Admin AI • Full DB, SQL, Invoices & Khata</Text>
        <Pressable onPress={handleClear}><Text style={styles.clearTxt}>Clear</Text></Pressable>
      </View>

      {messages.length === 0 ? (
        <ScrollView horizontal showsHorizontalScrollIndicator={false} style={styles.sugScroll} contentContainerStyle={styles.sugRow}>
          {SUGGESTIONS.map((s) => (
            <Pressable key={s} style={styles.sugPill} onPress={() => sendMessage(s)}>
              <Text style={styles.sugTxt}>{s}</Text>
            </Pressable>
          ))}
        </ScrollView>
      ) : null}

      <FlatList
        data={messages}
        keyExtractor={(m) => m.id}
        contentContainerStyle={{ padding: 12, paddingBottom: 20 }}
        renderItem={({ item }) => (
          <View style={[styles.bubble, item.role === "user" ? styles.userBubble : styles.botBubble]}>
            <Text style={[styles.bubbleTxt, item.role === "user" && { color: COLORS.white }]}>{item.content}</Text>
            {item.meta ? <Text style={styles.metaTxt}>{item.meta}</Text> : null}
          </View>
        )}
      />

      {busy ? (
        <View style={{ paddingHorizontal: 14, paddingBottom: 6, flexDirection: "row", alignItems: "center", gap: 6 }}>
          <ActivityIndicator size="small" color={COLORS.primary} />
          <Text style={styles.topNote}>Running MCP tools...</Text>
        </View>
      ) : null}

      <View style={styles.inputBar}>
        <Pressable style={[styles.micBtn, recording && { backgroundColor: COLORS.danger }]} onPress={toggleMic}>
          <Ionicons name={recording ? "stop" : "mic"} size={20} color={COLORS.white} />
        </Pressable>
        <TextInput
          value={input}
          onChangeText={setInput}
          placeholder="Ask anything about store, orders, stock..."
          style={styles.input}
          onSubmitEditing={() => sendMessage(input)}
        />
        <Pressable style={styles.sendBtn} onPress={() => sendMessage(input)} disabled={busy}>
          <Ionicons name="send" size={18} color={COLORS.white} />
        </Pressable>
      </View>
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: COLORS.bg },
  topRow: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", paddingHorizontal: 14, paddingVertical: 8, backgroundColor: COLORS.card, borderBottomWidth: 1, borderBottomColor: COLORS.border },
  topNote: { fontSize: 12, color: COLORS.textMuted },
  clearTxt: { fontSize: 12, fontWeight: "700", color: COLORS.danger },
  sugScroll: { maxHeight: 48, flexGrow: 0 },
  sugRow: { paddingHorizontal: 12, paddingVertical: 8, gap: 8 },
  sugPill: { backgroundColor: COLORS.card, borderWidth: 1, borderColor: COLORS.border, borderRadius: 16, paddingHorizontal: 12, paddingVertical: 6 },
  sugTxt: { fontSize: 12, fontWeight: "600", color: COLORS.text },
  bubble: { borderRadius: 14, padding: 12, marginBottom: 8, maxWidth: "86%" },
  userBubble: { alignSelf: "flex-end", backgroundColor: COLORS.navy },
  botBubble: { alignSelf: "flex-start", backgroundColor: COLORS.card, borderWidth: 1, borderColor: COLORS.border },
  bubbleTxt: { fontSize: 14, color: COLORS.text, lineHeight: 20 },
  metaTxt: { fontSize: 10, color: COLORS.textMuted, marginTop: 5 },
  inputBar: { flexDirection: "row", padding: 10, gap: 8, backgroundColor: COLORS.card, borderTopWidth: 1, borderTopColor: COLORS.border, alignItems: "center" },
  micBtn: { backgroundColor: COLORS.navy, width: 42, height: 42, borderRadius: 10, alignItems: "center", justifyContent: "center" },
  input: { flex: 1, borderWidth: 1, borderColor: COLORS.border, borderRadius: 10, paddingHorizontal: 12, paddingVertical: 9, backgroundColor: COLORS.bg },
  sendBtn: { backgroundColor: COLORS.primary, width: 42, height: 42, borderRadius: 10, alignItems: "center", justifyContent: "center" },
});
