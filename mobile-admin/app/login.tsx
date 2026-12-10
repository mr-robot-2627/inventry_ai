import { Ionicons } from "@expo/vector-icons";
import { router } from "expo-router";
import { useState } from "react";
import {
  ActivityIndicator,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import { useAuth } from "../lib/auth";
import { COLORS } from "../lib/theme";

export default function LoginScreen() {
  const { signIn, serverUrl } = useAuth();
  const defaultUrl = Platform.OS === "web" ? "http://localhost:8001" : "http://192.168.5.214:8001";
  const [url, setUrl] = useState(serverUrl ?? defaultUrl);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleConnect = async () => {
    if (!url.trim()) {
      setError("Enter your Backend Server URL.");
      return;
    }
    setLoading(true);
    setError(null);
    try {
      await signIn(url);
      router.replace("/(tabs)/stocks");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not connect to store server.");
    } finally {
      setLoading(false);
    }
  };

  return (
    <KeyboardAvoidingView behavior={Platform.OS === "ios" ? "padding" : "height"} style={styles.container}>
      <View style={styles.card}>
        <View style={styles.logoRow}>
          <View style={styles.iconCircle}>
            <Ionicons name="storefront" size={28} color={COLORS.primary} />
          </View>
          <View>
            <Text style={styles.title}>Kirana Admin</Text>
            <Text style={styles.subtitle}>Mobile Store Operations Console</Text>
          </View>
        </View>

        <Text style={styles.label}>Backend Server URL</Text>
        <TextInput
          value={url}
          onChangeText={setUrl}
          autoCapitalize="none"
          autoCorrect={false}
          keyboardType="url"
          placeholder={defaultUrl}
          style={styles.input}
        />

        {error ? <Text style={styles.errorText}>{error}</Text> : null}

        <Pressable style={styles.btn} onPress={handleConnect} disabled={loading}>
          {loading ? (
            <ActivityIndicator color={COLORS.white} />
          ) : (
            <Text style={styles.btnText}>Connect to Store</Text>
          )}
        </Pressable>

        <Text style={styles.hint}>
          Tip: On a physical phone over Wi-Fi, use your PC LAN IP ({Platform.OS === "web" ? "http://192.168.5.214:8001" : defaultUrl}) while running `python run_all.py`.
        </Text>
      </View>
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: COLORS.bg, justifyContent: "center", padding: 20 },
  card: {
    backgroundColor: COLORS.card,
    borderRadius: 16,
    padding: 20,
    borderWidth: 1,
    borderColor: COLORS.border,
  },
  logoRow: { flexDirection: "row", alignItems: "center", gap: 12, marginBottom: 20 },
  iconCircle: {
    width: 48,
    height: 48,
    borderRadius: 12,
    backgroundColor: COLORS.primaryBg,
    alignItems: "center",
    justifyContent: "center",
  },
  title: { fontSize: 22, fontWeight: "700", color: COLORS.text },
  subtitle: { fontSize: 13, color: COLORS.textMuted },
  label: { fontSize: 13, fontWeight: "600", color: COLORS.text, marginBottom: 6, marginTop: 10 },
  input: {
    borderWidth: 1,
    borderColor: COLORS.border,
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 11,
    fontSize: 15,
    color: COLORS.text,
    backgroundColor: COLORS.bg,
  },
  errorText: { color: COLORS.danger, fontSize: 13, marginTop: 10, fontWeight: "500" },
  btn: {
    marginTop: 18,
    backgroundColor: COLORS.primary,
    borderRadius: 12,
    paddingVertical: 14,
    alignItems: "center",
  },
  btnText: { color: COLORS.white, fontSize: 16, fontWeight: "700" },
  hint: { marginTop: 14, fontSize: 12, color: COLORS.textMuted, lineHeight: 17 },
});
