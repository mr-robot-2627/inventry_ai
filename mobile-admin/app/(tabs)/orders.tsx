import { Ionicons } from "@expo/vector-icons";
import React, { useCallback, useEffect, useState } from "react";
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
  Switch,
  Text,
  TextInput,
  View,
} from "react-native";
import { OrderKpis, OrderLineItem, OrderSummary } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { COLORS, formatINR } from "../../lib/theme";

const STATUS_OPTS = ["all", "confirmed", "packed", "out_for_delivery", "delivered", "cancelled"] as const;

export default function OrdersScreen() {
  const { api, pulseVersion } = useAuth();
  const [orders, setOrders] = useState<OrderSummary[]>([]);
  const [kpis, setKpis] = useState<OrderKpis>({
    total_orders: 0,
    confirmed_packed: 0,
    out_for_delivery: 0,
    delivered: 0,
    net_revenue: 0,
  });
  const [statusFilter, setStatusFilter] = useState("all");
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);

  const [detailOrder, setDetailOrder] = useState<OrderSummary | null>(null);
  const [detailItems, setDetailItems] = useState<OrderLineItem[]>([]);
  const [notifyCustomer, setNotifyCustomer] = useState(true);

  const loadData = useCallback(async () => {
    if (!api) return;
    try {
      const res = await api.getOrders({ status: statusFilter, q: search.trim() });
      setOrders(res.orders);
      setKpis(res.kpis);
    } catch (err) {
      Alert.alert("Orders Error", err instanceof Error ? err.message : "Error loading orders");
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [api, statusFilter, search]);

  useEffect(() => {
    loadData();
  }, [loadData, pulseVersion]);

  const openOrder = async (ord: OrderSummary) => {
    if (!api) return;
    setDetailOrder(ord);
    try {
      const res = await api.getOrderDetail(ord.order_id);
      setDetailOrder(res.order);
      setDetailItems(res.items);
    } catch (err) {
      Alert.alert("Detail Error", err instanceof Error ? err.message : "Error");
    }
  };

  const handleStatusChange = async (newStatus: string) => {
    if (!api || !detailOrder) return;
    try {
      await api.updateOrderStatus(detailOrder.order_id, newStatus, notifyCustomer);
      setDetailOrder({ ...detailOrder, status: newStatus });
      await loadData();
    } catch (err) {
      Alert.alert("Status Update Failed", err instanceof Error ? err.message : "Error");
    }
  };

  const handleExportExcel = async () => {
    if (!api) return;
    try {
      await api.downloadAndShare(
        `/api/orders/export.xlsx?status=${encodeURIComponent(statusFilter)}`,
        `kirana_orders_${statusFilter}.xlsx`,
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
      );
    } catch (err) {
      Alert.alert("Export Failed", err instanceof Error ? err.message : "Error");
    }
  };

  const handleSharePdf = async () => {
    if (!api || !detailOrder) return;
    try {
      await api.downloadAndShare(
        `/api/orders/${encodeURIComponent(detailOrder.order_id)}/invoice.pdf`,
        `invoice_${detailOrder.order_id}.pdf`,
        "application/pdf"
      );
    } catch (err) {
      Alert.alert("PDF Error", err instanceof Error ? err.message : "Error");
    }
  };

  const handleSendPdfToCustomer = async () => {
    if (!api || !detailOrder) return;
    try {
      const res = await api.sendOrderPdfToCustomer(detailOrder.order_id);
      const status = res.deliveries?.[0]?.status ?? "sent";
      Alert.alert("Invoice Sent", `Delivery status: ${status}`);
    } catch (err) {
      Alert.alert("Send Failed", err instanceof Error ? err.message : "Error");
    }
  };

  const handleDeleteOrder = () => {
    if (!api || !detailOrder) return;
    Alert.alert("Delete Order", `Permanently delete ${detailOrder.order_id} and restore deducted stock?`, [
      { text: "Cancel", style: "cancel" },
      {
        text: "Delete & Restore Stock",
        style: "destructive",
        onPress: async () => {
          try {
            await api.deleteOrder(detailOrder.order_id, true);
            setDetailOrder(null);
            await loadData();
          } catch (err) {
            Alert.alert("Delete Failed", err instanceof Error ? err.message : "Error");
          }
        },
      },
    ]);
  };

  const statusColor = (st: string) => {
    if (st === "delivered") return { bg: COLORS.primaryBg, fg: COLORS.primary };
    if (st === "out_for_delivery") return { bg: COLORS.amberBg, fg: COLORS.amber };
    if (st === "cancelled") return { bg: COLORS.dangerBg, fg: COLORS.danger };
    return { bg: COLORS.blueBg, fg: COLORS.blue };
  };

  return (
    <View style={styles.container}>
      <ScrollView horizontal showsHorizontalScrollIndicator={false} style={styles.kpiScroll} contentContainerStyle={styles.kpiRow}>
        <View style={styles.kpiChip}><Text style={styles.kpiVal}>{kpis.total_orders}</Text><Text style={styles.kpiLbl}>Orders</Text></View>
        <View style={styles.kpiChip}><Text style={styles.kpiVal}>{kpis.confirmed_packed}</Text><Text style={styles.kpiLbl}>Pending</Text></View>
        <View style={styles.kpiChip}><Text style={[styles.kpiVal, { color: COLORS.amber }]}>{kpis.out_for_delivery}</Text><Text style={styles.kpiLbl}>Out</Text></View>
        <View style={styles.kpiChip}><Text style={[styles.kpiVal, { color: COLORS.primary }]}>{formatINR(kpis.net_revenue)}</Text><Text style={styles.kpiLbl}>Revenue</Text></View>
      </ScrollView>

      <View style={styles.toolbar}>
        <TextInput value={search} onChangeText={setSearch} placeholder="Order ID, name, phone..." style={styles.searchInput} />
        <Pressable style={styles.primaryBtn} onPress={handleExportExcel}>
          <Ionicons name="download-outline" size={16} color={COLORS.white} />
          <Text style={styles.primaryBtnText}>Excel</Text>
        </Pressable>
      </View>

      <View style={styles.filterWrap}>
        <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.pillRow}>
          {STATUS_OPTS.map((st) => (
            <Pressable key={st} style={[styles.pill, statusFilter === st && styles.pillActive]} onPress={() => setStatusFilter(st)}>
              <Text style={[styles.pillText, statusFilter === st && styles.pillTextActive]}>{st.replace(/_/g, " ")}</Text>
            </Pressable>
          ))}
        </ScrollView>
      </View>

      {loading ? (
        <ActivityIndicator size="large" color={COLORS.primary} style={{ marginTop: 40 }} />
      ) : (
        <FlatList
          data={orders}
          keyExtractor={(o) => o.order_id}
          refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => { setRefreshing(true); loadData(); }} />}
          contentContainerStyle={{ padding: 12, paddingBottom: 32 }}
          ListEmptyComponent={
            <View style={styles.emptyBox}>
              <Text style={styles.emptyTitle}>No orders yet</Text>
              <Text style={styles.emptySub}>Confirmed Telegram and WhatsApp orders appear here live.</Text>
            </View>
          }
          renderItem={({ item }) => {
            const c = statusColor(item.status);
            return (
              <Pressable style={styles.card} onPress={() => openOrder(item)}>
                <View style={styles.cardTop}>
                  <View style={{ flex: 1 }}>
                    <Text style={styles.ordTitle}>{item.order_id} • {item.customer_name}</Text>
                    <Text style={styles.meta}>{item.created_at}</Text>
                  </View>
                  <View style={[styles.badge, { backgroundColor: c.bg }]}>
                    <Text style={[styles.badgeText, { color: c.fg }]}>{item.status.replace(/_/g, " ").toUpperCase()}</Text>
                  </View>
                </View>
                <Text style={styles.addr} numberOfLines={2}>{item.delivery_address || "No delivery address"}</Text>
                <View style={styles.cardBottom}>
                  <Text style={styles.total}>{formatINR(item.total_amount)}</Text>
                  {item.phone ? (
                    <Pressable style={styles.callBtn} onPress={() => Linking.openURL(`tel:${item.phone}`)}>
                      <Ionicons name="call-outline" size={14} color={COLORS.primary} />
                      <Text style={styles.callText}>{item.phone}</Text>
                    </Pressable>
                  ) : null}
                </View>
              </Pressable>
            );
          }}
        />
      )}

      {/* Order Detail Modal */}
      <Modal visible={detailOrder !== null} animationType="slide" transparent>
        <View style={styles.modalBackdrop}>
          {detailOrder ? (
            <ScrollView contentContainerStyle={styles.modalCard}>
              <Text style={styles.modalTitle}>{detailOrder.order_id}</Text>
              <Text style={styles.ordSub}>
                {detailOrder.customer_name} ({detailOrder.phone || "N/A"})
              </Text>
              <Text style={styles.meta}>{detailOrder.delivery_address || "N/A"}</Text>

              <Text style={styles.secLabel}>Line Items</Text>
              {detailItems.map((it, idx) => (
                <View key={idx} style={styles.lineRow}>
                  <Text style={{ flex: 1, color: COLORS.text }}>{it.qty}x {it.item_name}</Text>
                  <Text style={{ fontWeight: "700", color: COLORS.text }}>{formatINR(it.line_total)}</Text>
                </View>
              ))}
              <Text style={styles.totalLine}>
                Subtotal {formatINR(detailOrder.subtotal)} • GST {formatINR(detailOrder.tax_amount)} • Total {formatINR(detailOrder.total_amount)}
              </Text>

              <View style={styles.notifyRow}>
                <Text style={{ fontWeight: "600", color: COLORS.text }}>Notify customer on status update</Text>
                <Switch value={notifyCustomer} onValueChange={setNotifyCustomer} />
              </View>

              <View style={styles.statusGrid}>
                {(["packed", "out_for_delivery", "delivered", "cancelled"] as const).map((st) => (
                  <Pressable
                    key={st}
                    style={[
                      styles.statusBtn,
                      detailOrder.status === st && { opacity: 0.45 },
                      st === "cancelled" ? { borderColor: COLORS.danger } : null,
                    ]}
                    disabled={detailOrder.status === st}
                    onPress={() => handleStatusChange(st)}
                  >
                    <Text style={{ fontWeight: "700", fontSize: 12, color: st === "cancelled" ? COLORS.danger : COLORS.text }}>
                      {st.replace(/_/g, " ").toUpperCase()}
                    </Text>
                  </Pressable>
                ))}
              </View>

              <View style={styles.actionRow}>
                <Pressable style={[styles.primaryBtn, { flex: 1, justifyContent: "center" }]} onPress={handleSharePdf}>
                  <Text style={styles.primaryBtnText}>PDF Invoice</Text>
                </Pressable>
                <Pressable style={[styles.blueBtn, { flex: 1 }]} onPress={handleSendPdfToCustomer}>
                  <Text style={styles.primaryBtnText}>Send PDF</Text>
                </Pressable>
              </View>

              <View style={styles.modalBtns}>
                <Pressable style={styles.dangerBtn} onPress={handleDeleteOrder}>
                  <Text style={styles.primaryBtnText}>Delete Order</Text>
                </Pressable>
                <Pressable style={styles.cancelBtn} onPress={() => setDetailOrder(null)}>
                  <Text>Close</Text>
                </Pressable>
              </View>
            </ScrollView>
          ) : null}
        </View>
      </Modal>
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: COLORS.bg },
  kpiScroll: { maxHeight: 74, flexGrow: 0 },
  kpiRow: { paddingHorizontal: 12, paddingVertical: 10, gap: 8 },
  kpiChip: {
    backgroundColor: COLORS.card,
    borderWidth: 1,
    borderColor: COLORS.border,
    borderRadius: 12,
    paddingHorizontal: 14,
    paddingVertical: 8,
    minWidth: 82,
    alignItems: "center",
  },
  kpiVal: { fontSize: 16, fontWeight: "700", color: COLORS.text },
  kpiLbl: { fontSize: 11, color: COLORS.textMuted },
  toolbar: { flexDirection: "row", paddingHorizontal: 12, gap: 8, alignItems: "center" },
  searchInput: {
    flex: 1,
    backgroundColor: COLORS.card,
    borderWidth: 1,
    borderColor: COLORS.border,
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 9,
  },
  primaryBtn: {
    flexDirection: "row",
    alignItems: "center",
    gap: 5,
    backgroundColor: COLORS.primary,
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 10,
  },
  blueBtn: {
    backgroundColor: COLORS.blue,
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 10,
    alignItems: "center",
  },
  primaryBtnText: { color: COLORS.white, fontWeight: "700", fontSize: 13 },
  filterWrap: { marginTop: 8, maxHeight: 40 },
  pillRow: { paddingHorizontal: 12, gap: 6, alignItems: "center" },
  pill: { paddingHorizontal: 12, paddingVertical: 6, borderRadius: 16, backgroundColor: COLORS.card, borderWidth: 1, borderColor: COLORS.border },
  pillActive: { backgroundColor: COLORS.navy, borderColor: COLORS.navy },
  pillText: { fontSize: 12, color: COLORS.text, fontWeight: "600", textTransform: "capitalize" },
  pillTextActive: { color: COLORS.white },
  card: { backgroundColor: COLORS.card, borderRadius: 14, padding: 14, marginBottom: 10, borderWidth: 1, borderColor: COLORS.border },
  cardTop: { flexDirection: "row", alignItems: "flex-start", gap: 8 },
  ordTitle: { fontSize: 15, fontWeight: "700", color: COLORS.text },
  ordSub: { fontSize: 14, fontWeight: "600", color: COLORS.text },
  meta: { fontSize: 12, color: COLORS.textMuted, marginTop: 2 },
  addr: { fontSize: 13, color: COLORS.text, marginTop: 8 },
  cardBottom: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", marginTop: 10 },
  total: { fontSize: 16, fontWeight: "700", color: COLORS.text },
  callBtn: { flexDirection: "row", alignItems: "center", gap: 4, backgroundColor: COLORS.primaryBg, paddingHorizontal: 10, paddingVertical: 5, borderRadius: 8 },
  callText: { fontSize: 12, fontWeight: "600", color: COLORS.primary },
  badge: { paddingHorizontal: 8, paddingVertical: 4, borderRadius: 8 },
  badgeText: { fontSize: 11, fontWeight: "700" },
  emptyBox: { alignItems: "center", padding: 36 },
  emptyTitle: { fontSize: 16, fontWeight: "700", color: COLORS.text },
  emptySub: { fontSize: 13, color: COLORS.textMuted, marginTop: 4, textAlign: "center" },
  modalBackdrop: { flex: 1, backgroundColor: "rgba(15,23,42,0.45)", justifyContent: "center", padding: 16 },
  modalCard: { backgroundColor: COLORS.card, borderRadius: 16, padding: 18 },
  modalTitle: { fontSize: 18, fontWeight: "700", color: COLORS.text, marginBottom: 4 },
  secLabel: { fontSize: 13, fontWeight: "700", color: COLORS.text, marginTop: 14, marginBottom: 6 },
  lineRow: { flexDirection: "row", justifyContent: "space-between", paddingVertical: 6, borderBottomWidth: 1, borderBottomColor: COLORS.border },
  totalLine: { marginTop: 8, fontSize: 13, fontWeight: "700", color: COLORS.text },
  notifyRow: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", marginTop: 14 },
  statusGrid: { flexDirection: "row", flexWrap: "wrap", gap: 8, marginTop: 12 },
  statusBtn: { borderWidth: 1, borderColor: COLORS.border, borderRadius: 8, paddingHorizontal: 10, paddingVertical: 8, backgroundColor: COLORS.bg },
  actionRow: { flexDirection: "row", gap: 8, marginTop: 14 },
  modalBtns: { flexDirection: "row", justifyContent: "space-between", marginTop: 14 },
  dangerBtn: { backgroundColor: COLORS.danger, borderRadius: 10, paddingHorizontal: 14, paddingVertical: 10 },
  cancelBtn: { borderWidth: 1, borderColor: COLORS.border, borderRadius: 10, paddingHorizontal: 14, paddingVertical: 10 },
});
