export const COLORS = {
  bg: "#F8FAFC",
  card: "#FFFFFF",
  navy: "#0F172A",
  navySoft: "#1E293B",
  primary: "#059669",
  primaryDark: "#047857",
  primaryBg: "#ECFDF5",
  amber: "#D97706",
  amberBg: "#FFFBEB",
  danger: "#DC2626",
  dangerBg: "#FEF2F2",
  blue: "#2563EB",
  blueBg: "#EFF6FF",
  border: "#E2E8F0",
  text: "#0F172A",
  textMuted: "#64748B",
  white: "#FFFFFF",
} as const;

export function formatINR(value: number | string | null | undefined): string {
  const num = Number(value ?? 0);
  if (!Number.isFinite(num)) return "₹0.00";
  return `₹${num.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}
