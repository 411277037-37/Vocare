export type CameraDeviceOption = {
  deviceId: string;
  label: string;
};

export type FacingMode = "user" | "environment";

export function friendlyCameraError(error: unknown): string {
  const name = error instanceof Error ? error.name : "";
  const detail = error instanceof Error && error.message ? `（${name || "Error"}: ${error.message}）` : name ? `（${name}）` : "";
  if (name === "NotAllowedError" || name === "PermissionDeniedError" || name === "SecurityError") {
    return `瀏覽器或系統未允許使用攝影機，請在網址列與系統隱私權設定中允許相機後重試。${detail}`;
  }
  if (name === "NotFoundError" || name === "DevicesNotFoundError" || name === "OverconstrainedError") {
    return `找不到可用的攝影機裝置，請確認相機已連接。${detail}`;
  }
  if (name === "NotReadableError" || name === "TrackStartError") {
    return `攝影機正被其他應用程式佔用，請關閉後再試。${detail}`;
  }
  return `無法開啟攝影機${detail}`;
}

export async function listVideoInputDevices(): Promise<CameraDeviceOption[]> {
  if (typeof navigator === "undefined" || !navigator.mediaDevices?.enumerateDevices) {
    return [];
  }
  const devices = await navigator.mediaDevices.enumerateDevices();
  return devices
    .filter((device) => device.kind === "videoinput")
    .map((device, index) => ({
      deviceId: device.deviceId,
      label: device.label?.trim() || `攝影機 ${index + 1}`,
    }));
}

export async function openWebcamStream(options: {
  deviceId?: string;
  facingMode?: FacingMode;
  idealWidth?: number;
  idealHeight?: number;
} = {}): Promise<MediaStream> {
  if (typeof window !== "undefined" && window.isSecureContext === false) {
    throw new Error("目前網址不是安全連線，瀏覽器會封鎖攝影機，請改用本機安全網址開啟。");
  }
  if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) {
    throw new Error("目前瀏覽器不支援攝影機擷取，請使用 Chrome 或 Safari。");
  }

  const { deviceId, facingMode = "user", idealWidth = 640, idealHeight = 480 } = options;

  const primaryVideo: MediaTrackConstraints = deviceId
    ? {
        deviceId: { exact: deviceId },
        width: { ideal: idealWidth },
        height: { ideal: idealHeight },
      }
    : {
        facingMode: { ideal: facingMode },
        width: { ideal: idealWidth },
        height: { ideal: idealHeight },
      };

  try {
    return await navigator.mediaDevices.getUserMedia({ video: primaryVideo, audio: false });
  } catch (error) {
    const name = error instanceof Error ? error.name : "";
    if (name === "NotAllowedError" || name === "PermissionDeniedError" || name === "SecurityError") {
      throw error;
    }
    return await navigator.mediaDevices.getUserMedia({ video: true, audio: false });
  }
}

export function stopWebcamStream(stream: MediaStream | null): void {
  if (!stream) return;
  for (const track of stream.getTracks()) {
    track.stop();
  }
}

export async function captureVideoFrameBlob(
  video: HTMLVideoElement,
  scratchCanvas: HTMLCanvasElement,
  maxWidth = 640,
  quality = 0.72,
): Promise<Blob | null> {
  if (video.readyState < 2 || !video.videoWidth || !video.videoHeight) {
    return null;
  }
  const scale = Math.min(1, maxWidth / video.videoWidth);
  const targetWidth = Math.max(1, Math.round(video.videoWidth * scale));
  const targetHeight = Math.max(1, Math.round(video.videoHeight * scale));
  scratchCanvas.width = targetWidth;
  scratchCanvas.height = targetHeight;

  const ctx = scratchCanvas.getContext("2d");
  if (!ctx) return null;
  ctx.drawImage(video, 0, 0, targetWidth, targetHeight);

  return new Promise<Blob | null>((resolve) =>
    scratchCanvas.toBlob((output) => resolve(output), "image/jpeg", quality),
  );
}

