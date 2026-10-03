export const CUP_SIZES = [150, 200, 240, 250, 300] as const;
export function validCup(value: unknown): value is number {
  return typeof value === "number" && CUP_SIZES.some(size => size === value);
}
export function cupSize(value: unknown): number { return validCup(value) ? value : 200; }
export function cups(ml: number | null, size: number): string {
  return ml === null || !Number.isFinite(ml) || ml < 0 ? "—" : new Intl.NumberFormat("zh-TW", { maximumFractionDigits: 1 }).format(ml / cupSize(size));
}
