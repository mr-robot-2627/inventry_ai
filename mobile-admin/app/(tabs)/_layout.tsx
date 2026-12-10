import { Ionicons } from "@expo/vector-icons";
import { Redirect, Tabs } from "expo-router";
import { Text, View } from "react-native";
import { useAuth } from "../../lib/auth";
import { COLORS } from "../../lib/theme";

export default function TabsLayout() {
  const { api, liveConnected, storeName } = useAuth();
  if (!api) {
    return <Redirect href="/login" />;
  }

  const LiveBadge = () => (
    <View style={{ flexDirection: "row", alignItems: "center", marginRight: 14, gap: 5 }}>
      <View
        style={{
          width: 8,
          height: 8,
          borderRadius: 4,
          backgroundColor: liveConnected ? COLORS.primary : COLORS.amber,
        }}
      />
      <Text style={{ fontSize: 11, fontWeight: "600", color: COLORS.textMuted }}>
        {liveConnected ? "LIVE" : "SYNC"}
      </Text>
    </View>
  );

  return (
    <Tabs
      screenOptions={{
        tabBarActiveTintColor: COLORS.primary,
        tabBarInactiveTintColor: COLORS.textMuted,
        headerStyle: { backgroundColor: COLORS.card },
        headerTitleStyle: { fontWeight: "700", color: COLORS.text },
        headerRight: () => <LiveBadge />,
        tabBarStyle: { borderTopColor: COLORS.border, backgroundColor: COLORS.card },
      }}
    >
      <Tabs.Screen
        name="stocks"
        options={{
          title: "Stocks",
          headerTitle: `${storeName} • Stocks`,
          tabBarIcon: ({ color, size }) => <Ionicons name="cube-outline" size={size} color={color} />,
        }}
      />
      <Tabs.Screen
        name="orders"
        options={{
          title: "Orders",
          headerTitle: "Orders & Invoices",
          tabBarIcon: ({ color, size }) => <Ionicons name="receipt-outline" size={size} color={color} />,
        }}
      />
      <Tabs.Screen
        name="khata"
        options={{
          title: "Khata",
          headerTitle: "Digital Khata",
          tabBarIcon: ({ color, size }) => <Ionicons name="book-outline" size={size} color={color} />,
        }}
      />
      <Tabs.Screen
        name="ai"
        options={{
          title: "AI Chat",
          headerTitle: "Master Admin AI",
          tabBarIcon: ({ color, size }) => <Ionicons name="sparkles-outline" size={size} color={color} />,
        }}
      />
      <Tabs.Screen
        name="more"
        options={{
          title: "More",
          headerTitle: "CRM, Alerts & Settings",
          tabBarIcon: ({ color, size }) => <Ionicons name="grid-outline" size={size} color={color} />,
        }}
      />
    </Tabs>
  );
}
