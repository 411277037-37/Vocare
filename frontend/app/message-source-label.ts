import type { ApiMessage } from "./vocare-api";

export function messageSourceLabel(source: ApiMessage["source"]): string | undefined {
  switch (source) {
    case "ai_generated": return "AI 代理";
    case "ai_assisted": return "AI 輔助回覆";
    case "template": return "系統回覆";
    default: return undefined;
  }
}
