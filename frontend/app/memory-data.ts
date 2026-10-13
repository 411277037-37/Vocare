export type MemoryCreatorRole = "senior" | "family";

export type MemoryMoment = {
  id: string;
  imageUrl: string;
  altText: string;
  title: string;
  description: string;
  memoryDate: string;
  createdBy: string;
  createdByRole: MemoryCreatorRole;
  temporary?: boolean;
};

export const DEMO_MEMORY_MOMENTS: readonly MemoryMoment[] = [
  {
    id: "demo-park",
    imageUrl: "/memories/park-walk.svg",
    altText: "家人在綠意公園裡一起散步的溫暖插畫",
    title: "和家人去公園散步",
    description: "天氣很好，大家一起散步聊天。",
    memoryDate: "2026-10-05",
    createdBy: "VoCare 示意資料",
    createdByRole: "family",
  },
  {
    id: "demo-table",
    imageUrl: "/memories/family-table.svg",
    altText: "一家人在餐桌旁共享晚餐的溫暖插畫",
    title: "一起吃晚餐",
    description: "家常菜很香，飯桌上有好多笑聲。",
    memoryDate: "2026-09-21",
    createdBy: "VoCare 示意資料",
    createdByRole: "senior",
  },
  {
    id: "demo-birthday",
    imageUrl: "/memories/birthday.svg",
    altText: "家人圍著蛋糕慶祝生日的柔和插畫",
    title: "溫暖的生日午後",
    description: "一起吹蠟燭，也一起分享了最喜歡的蛋糕。",
    memoryDate: "2026-08-16",
    createdBy: "VoCare 示意資料",
    createdByRole: "family",
  },
  {
    id: "demo-seaside",
    imageUrl: "/memories/seaside.svg",
    altText: "家人在海邊看夕陽的寧靜插畫",
    title: "海邊看夕陽",
    description: "海風輕輕吹，大家坐著看天空慢慢變色。",
    memoryDate: "2026-07-09",
    createdBy: "VoCare 示意資料",
    createdByRole: "senior",
  },
  {
    id: "demo-garden",
    imageUrl: "/memories/garden.svg",
    altText: "家人在花園裡照顧花草的生活插畫",
    title: "花園裡的新花",
    description: "一起澆水，發現角落開了一朵新的小花。",
    memoryDate: "2026-06-14",
    createdBy: "VoCare 示意資料",
    createdByRole: "family",
  },
];

export function formatMemoryDate(value: string) {
  const [year, month, day] = value.split("-");
  return year && month && day ? `${year} / ${month} / ${day}` : value;
}
