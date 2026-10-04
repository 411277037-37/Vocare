export type SafetySensorSnapshot = {
  source: "unavailable" | "mock" | "hardware";
  cameraStatus: "unknown" | "normal" | "blocked" | "offline";
  fallDetected: boolean | null;
  confidence: number | null;
  lastInteractionAt: string | null;
  updatedAt: string | null;
};

// 正式模式預設值：硬體尚未串接時，不用假資料冒充真實偵測結果。
export const EMPTY_SAFETY_SENSOR_SNAPSHOT: SafetySensorSnapshot = {
  source: "unavailable",
  cameraStatus: "unknown",
  fallDetected: null,
  confidence: null,
  lastInteractionAt: null,
  updatedAt: null,
};

// 只保留給展示／前端開發測試使用；正式畫面預設不要使用這份資料。
export const DEMO_SAFETY_SENSOR_SNAPSHOT: SafetySensorSnapshot = {
  source: "mock",
  cameraStatus: "normal",
  fallDetected: false,
  confidence: 0.82,
  lastInteractionAt: null,
  updatedAt: null,
};