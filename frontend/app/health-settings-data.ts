// Input bounds are shared by the form and target calculator; match SeniorSettingsUpdate.
export function validMeasurement(value: unknown, kind: "height" | "weight"): value is number {
  const [min, max] = kind === "height" ? [50, 250] : [10, 400];
  return typeof value === "number" && Number.isFinite(value) && value >= min && value <= max;
}
export function parseMeasurement(text: string, kind: "height" | "weight"): number | null {
  if (!/^\d+(?:\.\d+)?$/.test(text.trim())) return null;
  const value = Number(text.trim());
  return validMeasurement(value, kind) ? value : null;
}
export function dailyWaterTarget(weightKg: unknown): number | null {
  return validMeasurement(weightKg, "weight") ? Math.round(weightKg * 25) : null;
}
