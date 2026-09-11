// A future speech recognizer can pass its text here; no paid AI is involved.
function contactQuery(text: string): string {
  return text.replace(/[\s，。！？、,.!?]/g, "").replace(/^(請|幫我|麻煩|我要|我想要|我想)+/, "").replace(/^(打電話給|打電話|打給|聯絡)/, "").replace(/^(給|我的|我)/, "");
}

export function isEmergencyCallCommand(text: string): boolean {
  return ["119", "一一九"].includes(contactQuery(text));
}

export function matchContacts<T extends { name: string; relationship: string; is_active: boolean }>(text: string, contacts: T[]): T[] {
  const query = contactQuery(text);
  if (!query) return [];
  const aliases: Record<string, string[]> = {
    女兒: ["女兒", "閨女"], 兒子: ["兒子"], 照護聯絡人: ["照護聯絡人", "照護員", "照服員", "看護"],
  };
  return contacts.filter(contact => contact.is_active && (
    contact.name === query || contact.relationship === query ||
    `${contact.relationship}${contact.name}` === query ||
    (aliases[contact.relationship] ?? []).includes(query)
  ));
}

export const CALL_STATUS_LABELS = { initiated: "已建立", ringing: "Demo 響鈴中", connected: "Demo 接通中", ended: "已結束", cancelled: "已取消", failed: "失敗" } as const;
export const CALL_SOURCE_LABELS = { button: "按鈕", voice: "語音", emergency: "緊急選項" } as const;
