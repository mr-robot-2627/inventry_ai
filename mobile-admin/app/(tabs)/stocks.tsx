import { Ionicons } from "@expo/vector-icons";
import * as DocumentPicker from "expo-document-picker";
import * as FileSystem from "expo-file-system";
import React, { useCallback, useEffect, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  FlatList,
  Modal,
  Platform,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import { InventoryKpis, ProductItem, StockMovement } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { COLORS, formatINR } from "../../lib/theme";

const STATUS_FILTERS = ["All", "In stock", "Low stock", "Out of stock"] as const;

export default function StocksScreen() {
  const { api, pulseVersion } = useAuth();
  const [items, setItems] = useState<ProductItem[]>([]);
  const [categories, setCategories] = useState<string[]>([]);
  const [kpis, setKpis] = useState<InventoryKpis>({
    active_products: 0,
    total_units: 0,
    low_stock: 0,
    out_of_stock: 0,
  });
  const [search, setSearch] = useState("");
  const [catFilter, setCatFilter] = useState("All");
  const [statusFilter, setStatusFilter] = useState<string>("All");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);

  // Add Product modal
  const [addOpen, setAddOpen] = useState(false);
  const [addName, setAddName] = useState("");
  const [addSku, setAddSku] = useState("");
  const [addCategory, setAddCategory] = useState("general");
  const [addUnit, setAddUnit] = useState("pack");
  const [addPrice, setAddPrice] = useState("50");
  const [addGst, setAddGst] = useState("5");
  const [addStock, setAddStock] = useState("20");
  const [addThresh, setAddThresh] = useState("5");
  const [addAliases, setAddAliases] = useState("");

  // Selected product detail modal
  const [selected, setSelected] = useState<ProductItem | null>(null);
  const [adjQty, setAdjQty] = useState("10");
  const [adjReason, setAdjReason] = useState("Restock / adjustment");
  const [editPrice, setEditPrice] = useState("");
  const [editGst, setEditGst] = useState("");
  const [editThresh, setEditThresh] = useState("");
  const [editAliases, setEditAliases] = useState("");

  // Stock movements modal
  const [movesOpen, setMovesOpen] = useState(false);
  const [movements, setMovements] = useState<StockMovement[]>([]);

  const loadData = useCallback(async () => {
    if (!api) return;
    try {
      const res = await api.getInventory({ q: search.trim(), category: catFilter, status: statusFilter });
      setItems(res.items);
      setCategories(["All", ...res.categories]);
      setKpis(res.kpis);
    } catch (err) {
      Alert.alert("Inventory Error", err instanceof Error ? err.message : "Failed to load inventory");
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [api, search, catFilter, statusFilter]);

  useEffect(() => {
    loadData();
  }, [loadData, pulseVersion]);

  const openDetail = (item: ProductItem) => {
    setSelected(item);
    setAdjQty("10");
    setAdjReason("Admin stock adjustment");
    setEditPrice(String(item.price));
    setEditGst(String(item.gst_rate));
    setEditThresh(String(item.reorder_threshold));
    setEditAliases(item.aliases || "");
  };

  const handleQuickAdjust = async (item: ProductItem, delta: number) => {
    if (!api) return;
    try {
      await api.adjustStock(item.item_id, delta, "Quick mobile adjustment");
      await loadData();
    } catch (err) {
      Alert.alert("Stock Adjust Failed", err instanceof Error ? err.message : "Error");
    }
  };

  const handleCustomAdjust = async (sign: 1 | -1) => {
    if (!api || !selected) return;
    const val = Math.abs(parseInt(adjQty || "0", 10));
    if (!val) {
      Alert.alert("Invalid quantity", "Enter a positive whole number.");
      return;
    }
    try {
      await api.adjustStock(selected.item_id, sign * val, adjReason.trim() || "Mobile adjustment");
      setSelected(null);
      await loadData();
    } catch (err) {
      Alert.alert("Adjustment Failed", err instanceof Error ? err.message : "Error");
    }
  };

  const handleSaveEdits = async () => {
    if (!api || !selected) return;
    try {
      await api.updateProduct(selected.item_id, {
        price: Number(editPrice),
        gst_rate: Number(editGst),
        reorder_threshold: parseInt(editThresh || "0", 10),
        aliases: editAliases,
      });
      setSelected(null);
      await loadData();
    } catch (err) {
      Alert.alert("Update Failed", err instanceof Error ? err.message : "Error");
    }
  };

  const handleDeleteProduct = (item: ProductItem) => {
    if (!api) return;
    Alert.alert("Delete Product", `Remove "${item.name}" from store inventory?`, [
      { text: "Cancel", style: "cancel" },
      {
        text: "Delete",
        style: "destructive",
        onPress: async () => {
          try {
            await api.deleteProduct(item.item_id, true);
            setSelected(null);
            await loadData();
          } catch (err) {
            Alert.alert("Delete Failed", err instanceof Error ? err.message : "Error");
          }
        },
      },
    ]);
  };

  const handleAddProduct = async () => {
    if (!api) return;
    if (!addName.trim() || !addSku.trim()) {
      Alert.alert("Missing fields", "Product name and SKU are required.");
      return;
    }
    try {
      await api.addProduct({
        name: addName.trim(),
        sku: addSku.trim(),
        category: addCategory.trim() || "general",
        unit: addUnit.trim() || "pack",
        price: Number(addPrice || 0),
        gst_rate: Number(addGst || 5),
        stock_qty: parseInt(addStock || "0", 10),
        reorder_threshold: parseInt(addThresh || "5", 10),
        aliases: addAliases,
      });
      setAddOpen(false);
      setAddName("");
      setAddSku("");
      setAddAliases("");
      await loadData();
    } catch (err) {
      Alert.alert("Add Product Failed", err instanceof Error ? err.message : "Error");
    }
  };

  const handleImportCsv = async () => {
    if (!api) return;
    try {
      const pick = await DocumentPicker.getDocumentAsync({ type: ["text/csv", "text/comma-separated-values", "*/*"] });
      if (pick.canceled || !pick.assets?.length) return;
      const uri = pick.assets[0].uri;
      let text = "";
      if (Platform.OS === "web") {
        text = await (await fetch(uri)).text();
      } else {
        text = await FileSystem.readAsStringAsync(uri);
      }
      const res = await api.importInventoryCsvText(text);
      Alert.alert(
        "CSV Import Complete",
        `Added ${res.added} product(s).${res.errors.length ? `\nIssues: ${res.errors.slice(0, 3).join("; ")}` : ""}`
      );
      await loadData();
    } catch (err) {
      Alert.alert("CSV Import Failed", err instanceof Error ? err.message : "Error");
    }
  };

  const openMovements = async () => {
    if (!api) return;
    try {
      const res = await api.getMovements();
      setMovements(res.movements);
      setMovesOpen(true);
    } catch (err) {
      Alert.alert("Movements Error", err instanceof Error ? err.message : "Error");
    }
  };

  const badgeStyle = (status: string) => {
    if (status === "Out of stock") return { bg: COLORS.dangerBg, fg: COLORS.danger };
    if (status === "Low stock") return { bg: COLORS.amberBg, fg: COLORS.amber };
    return { bg: COLORS.primaryBg, fg: COLORS.primary };
  };

  return (
    <View style={styles.container}>
      {/* KPI Strip */}
      <ScrollView horizontal showsHorizontalScrollIndicator={false} style={styles.kpiScroll} contentContainerStyle={styles.kpiRow}>
        <View style={styles.kpiChip}><Text style={styles.kpiVal}>{kpis.active_products}</Text><Text style={styles.kpiLbl}>Products</Text></View>
        <View style={styles.kpiChip}><Text style={styles.kpiVal}>{kpis.total_units}</Text><Text style={styles.kpiLbl}>Units</Text></View>
        <View style={styles.kpiChip}><Text style={[styles.kpiVal, { color: COLORS.amber }]}>{kpis.low_stock}</Text><Text style={styles.kpiLbl}>Low</Text></View>
        <View style={styles.kpiChip}><Text style={[styles.kpiVal, { color: COLORS.danger }]}>{kpis.out_of_stock}</Text><Text style={styles.kpiLbl}>Out</Text></View>
      </ScrollView>

      {/* Search + Actions */}
      <View style={styles.toolbar}>
        <TextInput
          value={search}
          onChangeText={setSearch}
          placeholder="Search SKU, name, alias..."
          style={styles.searchInput}
        />
        <Pressable style={styles.primaryBtn} onPress={() => setAddOpen(true)}>
          <Ionicons name="add" size={18} color={COLORS.white} />
          <Text style={styles.primaryBtnText}>Add</Text>
        </Pressable>
        <Pressable style={styles.secondaryBtn} onPress={handleImportCsv}>
          <Ionicons name="document-text-outline" size={16} color={COLORS.text} />
        </Pressable>
        <Pressable style={styles.secondaryBtn} onPress={openMovements}>
          <Ionicons name="swap-vertical-outline" size={16} color={COLORS.text} />
        </Pressable>
      </View>

      {/* Status + Category Pills */}
      <View style={styles.filterWrap}>
        <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.pillRow}>
          {STATUS_FILTERS.map((st) => (
            <Pressable
              key={st}
              style={[styles.pill, statusFilter === st && styles.pillActive]}
              onPress={() => setStatusFilter(st)}
            >
              <Text style={[styles.pillText, statusFilter === st && styles.pillTextActive]}>{st}</Text>
            </Pressable>
          ))}
          {categories.filter((c) => c !== "All").map((cat) => (
            <Pressable
              key={`cat_${cat}`}
              style={[styles.pill, catFilter === cat && styles.pillActive]}
              onPress={() => setCatFilter(catFilter === cat ? "All" : cat)}
            >
              <Text style={[styles.pillText, catFilter === cat && styles.pillTextActive]}>{cat}</Text>
            </Pressable>
          ))}
        </ScrollView>
      </View>

      {loading ? (
        <ActivityIndicator size="large" color={COLORS.primary} style={{ marginTop: 40 }} />
      ) : (
        <FlatList
          data={items}
          keyExtractor={(it) => String(it.item_id)}
          refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => { setRefreshing(true); loadData(); }} />}
          contentContainerStyle={{ padding: 12, paddingBottom: 32 }}
          ListEmptyComponent={
            <View style={styles.emptyBox}>
              <Text style={styles.emptyTitle}>No products found</Text>
              <Text style={styles.emptySub}>Tap + Add or import a CSV catalog to add products.</Text>
            </View>
          }
          renderItem={({ item }) => {
            const b = badgeStyle(item.stock_status);
            return (
              <Pressable style={styles.card} onPress={() => openDetail(item)}>
                <View style={styles.cardTop}>
                  <View style={{ flex: 1 }}>
                    <Text style={styles.itemName}>{item.name}</Text>
                    <Text style={styles.itemMeta}>
                      {item.sku} • {item.category} • {formatINR(item.price)}/{item.unit} • GST {item.gst_rate}%
                    </Text>
                  </View>
                  <View style={[styles.badge, { backgroundColor: b.bg }]}>
                    <Text style={[styles.badgeText, { color: b.fg }]}>
                      {item.stock_qty} {item.stock_status === "In stock" ? "in stock" : item.stock_status}
                    </Text>
                  </View>
                </View>

                <View style={styles.quickRow}>
                  <Pressable
                    style={[styles.adjBtn, item.stock_qty <= 0 && styles.disabledBtn]}
                    disabled={item.stock_qty <= 0}
                    onPress={() => handleQuickAdjust(item, -1)}
                  >
                    <Text style={styles.adjBtnText}>-1</Text>
                  </Pressable>
                  <Pressable style={styles.adjBtn} onPress={() => handleQuickAdjust(item, 1)}>
                    <Text style={styles.adjBtnText}>+1</Text>
                  </Pressable>
                  <Pressable style={styles.adjBtn} onPress={() => handleQuickAdjust(item, 5)}>
                    <Text style={styles.adjBtnText}>+5</Text>
                  </Pressable>
                  <View style={{ flex: 1 }} />
                  <Text style={styles.tapEdit}>Tap for details ›</Text>
                </View>
              </Pressable>
            );
          }}
        />
      )}

      {/* Add Product Modal */}
      <Modal visible={addOpen} animationType="slide" transparent>
        <View style={styles.modalBackdrop}>
          <ScrollView contentContainerStyle={styles.modalCard}>
            <Text style={styles.modalTitle}>Add New Product</Text>
            <TextInput style={styles.modalInput} placeholder="Product Name *" value={addName} onChangeText={setAddName} />
            <TextInput style={styles.modalInput} placeholder="SKU *" autoCapitalize="characters" value={addSku} onChangeText={setAddSku} />
            <View style={styles.row2}>
              <TextInput style={[styles.modalInput, styles.half]} placeholder="Category" value={addCategory} onChangeText={setAddCategory} />
              <TextInput style={[styles.modalInput, styles.half]} placeholder="Unit (pack/kg)" value={addUnit} onChangeText={setAddUnit} />
            </View>
            <View style={styles.row2}>
              <TextInput style={[styles.modalInput, styles.half]} placeholder="Price (₹)" keyboardType="decimal-pad" value={addPrice} onChangeText={setAddPrice} />
              <TextInput style={[styles.modalInput, styles.half]} placeholder="GST %" keyboardType="decimal-pad" value={addGst} onChangeText={setAddGst} />
            </View>
            <View style={styles.row2}>
              <TextInput style={[styles.modalInput, styles.half]} placeholder="Opening Stock" keyboardType="number-pad" value={addStock} onChangeText={setAddStock} />
              <TextInput style={[styles.modalInput, styles.half]} placeholder="Alert At" keyboardType="number-pad" value={addThresh} onChangeText={setAddThresh} />
            </View>
            <TextInput style={styles.modalInput} placeholder="Hinglish aliases (comma-separated)" value={addAliases} onChangeText={setAddAliases} />
            <View style={styles.modalBtns}>
              <Pressable style={styles.cancelBtn} onPress={() => setAddOpen(false)}><Text>Cancel</Text></Pressable>
              <Pressable style={styles.saveBtn} onPress={handleAddProduct}><Text style={styles.saveBtnText}>Add Product</Text></Pressable>
            </View>
          </ScrollView>
        </View>
      </Modal>

      {/* Product Detail / Adjust Modal */}
      <Modal visible={selected !== null} animationType="slide" transparent>
        <View style={styles.modalBackdrop}>
          {selected ? (
            <ScrollView contentContainerStyle={styles.modalCard}>
              <Text style={styles.modalTitle}>{selected.name}</Text>
              <Text style={styles.itemMeta}>SKU: {selected.sku} • Current Stock: {selected.stock_qty}</Text>

              <Text style={styles.secLabel}>Adjust Stock (+/-)</Text>
              <View style={styles.row2}>
                <TextInput style={[styles.modalInput, styles.half]} keyboardType="number-pad" value={adjQty} onChangeText={setAdjQty} placeholder="Qty" />
                <TextInput style={[styles.modalInput, styles.half]} value={adjReason} onChangeText={setAdjReason} placeholder="Reason" />
              </View>
              <View style={styles.row2}>
                <Pressable style={[styles.saveBtn, styles.half]} onPress={() => handleCustomAdjust(1)}>
                  <Text style={styles.saveBtnText}>+ Add Stock</Text>
                </Pressable>
                <Pressable style={[styles.warnBtn, styles.half]} onPress={() => handleCustomAdjust(-1)}>
                  <Text style={styles.saveBtnText}>- Remove Stock</Text>
                </Pressable>
              </View>

              <Text style={styles.secLabel}>Edit Details</Text>
              <View style={styles.row2}>
                <TextInput style={[styles.modalInput, { flex: 1 }]} keyboardType="decimal-pad" value={editPrice} onChangeText={setEditPrice} placeholder="Price" />
                <TextInput style={[styles.modalInput, { flex: 1 }]} keyboardType="decimal-pad" value={editGst} onChangeText={setEditGst} placeholder="GST%" />
                <TextInput style={[styles.modalInput, { flex: 1 }]} keyboardType="number-pad" value={editThresh} onChangeText={setEditThresh} placeholder="Alert" />
              </View>
              <TextInput style={styles.modalInput} value={editAliases} onChangeText={setEditAliases} placeholder="Aliases (comma-separated)" />

              <View style={styles.modalBtns}>
                <Pressable style={styles.dangerBtn} onPress={() => handleDeleteProduct(selected)}>
                  <Text style={styles.saveBtnText}>Delete</Text>
                </Pressable>
                <Pressable style={styles.cancelBtn} onPress={() => setSelected(null)}><Text>Close</Text></Pressable>
                <Pressable style={styles.saveBtn} onPress={handleSaveEdits}><Text style={styles.saveBtnText}>Save</Text></Pressable>
              </View>
            </ScrollView>
          ) : null}
        </View>
      </Modal>

      {/* Movements Modal */}
      <Modal visible={movesOpen} animationType="slide" transparent>
        <View style={styles.modalBackdrop}>
          <View style={[styles.modalCard, { maxHeight: "80%" }]}>
            <Text style={styles.modalTitle}>Recent Stock Movements</Text>
            <FlatList
              data={movements}
              keyExtractor={(m) => String(m.id)}
              renderItem={({ item: m }) => (
                <View style={{ paddingVertical: 8, borderBottomWidth: 1, borderBottomColor: COLORS.border }}>
                  <Text style={{ fontWeight: "600", color: COLORS.text }}>
                    {m.item_name} ({m.delta > 0 ? `+${m.delta}` : m.delta}) → {m.new_qty}
                  </Text>
                  <Text style={{ fontSize: 12, color: COLORS.textMuted }}>
                    {m.actor} • {m.reason} • {m.created_at}
                  </Text>
                </View>
              )}
              ListEmptyComponent={<Text style={styles.itemMeta}>No movements logged yet.</Text>}
            />
            <Pressable style={[styles.cancelBtn, { marginTop: 12, alignSelf: "flex-end" }]} onPress={() => setMovesOpen(false)}>
              <Text>Close</Text>
            </Pressable>
          </View>
        </View>
      </Modal>
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: COLORS.bg },
  kpiScroll: { maxHeight: 74, flexGrow: 0 },
  kpiRow: { paddingHorizontal: 12, paddingVertical: 10, gap: 8, alignItems: "center" },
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
  kpiVal: { fontSize: 17, fontWeight: "700", color: COLORS.text },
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
    fontSize: 14,
  },
  primaryBtn: {
    flexDirection: "row",
    alignItems: "center",
    gap: 4,
    backgroundColor: COLORS.primary,
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 10,
  },
  primaryBtnText: { color: COLORS.white, fontWeight: "700", fontSize: 14 },
  secondaryBtn: {
    backgroundColor: COLORS.card,
    borderWidth: 1,
    borderColor: COLORS.border,
    borderRadius: 10,
    padding: 10,
  },
  filterWrap: { marginTop: 8, maxHeight: 40 },
  pillRow: { paddingHorizontal: 12, gap: 6, alignItems: "center" },
  pill: {
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 16,
    backgroundColor: COLORS.card,
    borderWidth: 1,
    borderColor: COLORS.border,
  },
  pillActive: { backgroundColor: COLORS.navy, borderColor: COLORS.navy },
  pillText: { fontSize: 12, color: COLORS.text, fontWeight: "600" },
  pillTextActive: { color: COLORS.white },
  card: {
    backgroundColor: COLORS.card,
    borderRadius: 14,
    padding: 14,
    marginBottom: 10,
    borderWidth: 1,
    borderColor: COLORS.border,
  },
  cardTop: { flexDirection: "row", alignItems: "flex-start", gap: 8 },
  itemName: { fontSize: 15, fontWeight: "700", color: COLORS.text },
  itemMeta: { fontSize: 12, color: COLORS.textMuted, marginTop: 2 },
  badge: { paddingHorizontal: 9, paddingVertical: 4, borderRadius: 8 },
  badgeText: { fontSize: 12, fontWeight: "700" },
  quickRow: { flexDirection: "row", alignItems: "center", gap: 8, marginTop: 12 },
  adjBtn: {
    backgroundColor: COLORS.bg,
    borderWidth: 1,
    borderColor: COLORS.border,
    borderRadius: 8,
    paddingHorizontal: 12,
    paddingVertical: 6,
  },
  disabledBtn: { opacity: 0.4 },
  adjBtnText: { fontWeight: "700", color: COLORS.text, fontSize: 13 },
  tapEdit: { fontSize: 12, color: COLORS.textMuted },
  emptyBox: { alignItems: "center", padding: 36 },
  emptyTitle: { fontSize: 16, fontWeight: "700", color: COLORS.text },
  emptySub: { fontSize: 13, color: COLORS.textMuted, marginTop: 4, textAlign: "center" },
  modalBackdrop: { flex: 1, backgroundColor: "rgba(15,23,42,0.45)", justifyContent: "center", padding: 16 },
  modalCard: { backgroundColor: COLORS.card, borderRadius: 16, padding: 18 },
  modalTitle: { fontSize: 18, fontWeight: "700", color: COLORS.text, marginBottom: 10 },
  secLabel: { fontSize: 13, fontWeight: "700", color: COLORS.text, marginTop: 14, marginBottom: 6 },
  modalInput: {
    borderWidth: 1,
    borderColor: COLORS.border,
    borderRadius: 10,
    paddingHorizontal: 10,
    paddingVertical: 9,
    marginBottom: 8,
    backgroundColor: COLORS.bg,
  },
  row2: { flexDirection: "row", gap: 8 },
  half: { flex: 1 },
  modalBtns: { flexDirection: "row", justifyContent: "flex-end", gap: 8, marginTop: 14 },
  cancelBtn: { paddingHorizontal: 14, paddingVertical: 10, borderRadius: 10, borderWidth: 1, borderColor: COLORS.border },
  saveBtn: { backgroundColor: COLORS.primary, paddingHorizontal: 16, paddingVertical: 10, borderRadius: 10, alignItems: "center" },
  warnBtn: { backgroundColor: COLORS.amber, paddingHorizontal: 16, paddingVertical: 10, borderRadius: 10, alignItems: "center" },
  dangerBtn: { backgroundColor: COLORS.danger, paddingHorizontal: 14, paddingVertical: 10, borderRadius: 10 },
  saveBtnText: { color: COLORS.white, fontWeight: "700" },
});
