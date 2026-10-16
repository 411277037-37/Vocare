export type MemoryCreatorRole = "senior" | "family";
export type MemoryImageStatus = "idle" | "loading" | "loaded" | "error";

export type MemoryMoment = {
  id: number;
  imageUrl: string | null;
  imageStatus: MemoryImageStatus;
  imageWidth: number | null;
  imageHeight: number | null;
  altText: string;
  title: string;
  description: string;
  memoryDate: string;
  createdBy: string;
  createdByRole: MemoryCreatorRole;
  createdByAccountId: number | null;
  createdAt: string;
  updatedAt: string;
};

export type MemoryMomentDraft = {
  title: string;
  description: string;
  memoryDate: string;
};

export function formatMemoryDate(value: string) {
  const [year, month, day] = value.split("-");
  return year && month && day ? `${year} / ${month} / ${day}` : value;
}
