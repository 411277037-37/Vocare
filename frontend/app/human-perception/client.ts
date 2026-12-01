import type {
  HumanPerceptionFrame,
  PerceptionCapabilities,
  PerceptionPositionPublisher,
  RoverControlCommandPublisher,
} from "./types";

export function perceptionApiBaseUrl(): string {
  const env = (import.meta as { env?: Record<string, string | undefined> }).env;
  const configured = env?.VITE_CAREBOT_API_BASE_URL?.trim();
  if (configured) return configured.replace(/\/$/, "");
  if (typeof window !== "undefined" && window.location?.hostname) {
    return `${window.location.protocol}//${window.location.hostname}:5001`;
  }
  return "";
}

function perceptionHeaders(): HeadersInit {
  const env = (import.meta as { env?: Record<string, string | undefined> }).env;
  const token = env?.VITE_CAREBOT_API_TOKEN?.trim();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export async function fetchPerceptionCapabilities(
  base: string,
  signal?: AbortSignal,
): Promise<PerceptionCapabilities> {
  const response = await fetch(`${base}/api/perception/capabilities`, {
    headers: perceptionHeaders(),
    cache: "no-store",
    signal,
  });
  if (!response.ok) {
    throw new Error(`HTTP ${response.status}`);
  }
  return (await response.json()) as PerceptionCapabilities;
}

export async function analyzePerceptionFrame(
  base: string,
  frameBlob: Blob,
  signal?: AbortSignal,
): Promise<HumanPerceptionFrame> {
  const form = new FormData();
  form.append("frame", frameBlob, "frame.jpg");
  const response = await fetch(`${base}/api/perception/frame`, {
    method: "POST",
    headers: perceptionHeaders(),
    body: form,
    cache: "no-store",
    signal,
  });
  if (!response.ok) {
    throw new Error(`HTTP ${response.status}`);
  }
  return (await response.json()) as HumanPerceptionFrame;
}

/**
 * Default no-op publisher. Future Raspberry Pi / ROS 2 integration can inject a
 * WebSocket or HTTP bridge implementation of `PerceptionPositionPublisher`.
 */
export const noopPositionPublisher: PerceptionPositionPublisher = {
  publish() {
    // Intentionally a no-op until a Raspberry Pi / ROS 2 bridge is attached.
  },
};

/**
 * Default no-op rover control publisher. Future Raspberry Pi / ROS 2 integration
 * can inject a WebSocket/HTTP bridge publishing `Ros2ControlCommandMessage` to `/cmd_vel`.
 */
export const noopRoverControlPublisher: RoverControlCommandPublisher = {
  publish() {
    // Web simulation only; motor hardware is not connected yet.
  },
  emergencyStop() {
    // Web simulation only; hardware e-stop hook reserved for Raspberry Pi / ROS 2.
  },
};
