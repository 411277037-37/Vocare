export const WATER_PRESETS = [150, 250, 350, 500] as const;

export function parseWaterAmount(value: string): number {
  if (!/^[0-9]+$/.test(value) || Number(value) < 1 || Number(value) > 2000) {
    throw new Error("請輸入 1 至 2000 ml 的整數飲水量，不可空白或使用小數。");
  }
  return Number(value);
}

export function createWaterSubmission() {
  let busy = false;
  // Retain a committed amount if only the summary request failed. Retrying
  // must fetch the summary instead of inserting the same drink again.
  let committed: number | null = null;
  return async (
    value: string,
    create: (amount: number) => Promise<unknown>,
    refresh: () => Promise<number | null>,
    update: (state: { busy: boolean; message: string; success: boolean }) => void,
  ) => {
    if (busy) return;
    let amount: number;
    try { amount = committed ?? parseWaterAmount(value); }
    catch (error) {
      update({ busy: false, message: (error as Error).message, success: false });
      return;
    }
    busy = true;
    update({ busy: true, message: "", success: false });
    try {
      if (committed === null) {
        await create(amount);
        committed = amount;
      }
      const total = await refresh();
      if (total === null) throw new Error("今日摘要尚未提供飲水量");
      committed = null;
      update({ busy: false, message: `已新增 ${amount} ml，今日累積 ${total} ml`, success: true });
    } catch (error) {
      const detail = error instanceof Error ? error.message : "請稍後重試";
      update({ busy: false, message: committed === null
        ? `飲水新增失敗：${detail}`
        : `飲水已寫入，但摘要更新失敗；請按新增按鈕重試更新（不會重複新增）：${detail}`, success: false });
    } finally { busy = false; }
  };
}
