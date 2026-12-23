const THUMBNAIL_EDGE = 128;
const THUMBNAIL_QUALITY = 0.38;
const THUMBNAIL_MAX_BYTES = 32 * 1024;
function toWebp(canvas: HTMLCanvasElement): Promise<Blob | null> {
  return new Promise((resolve) => canvas.toBlob(resolve, "image/webp", THUMBNAIL_QUALITY));
}
/** Generate a tiny preview; the original media is uploaded separately and unchanged. */
export async function createMediaThumbnail(file: File): Promise<File | null> {
  if (!file.type.startsWith("image/") && !file.type.startsWith("video/")) return null;
  let bitmap: ImageBitmap | undefined;
  let objectUrl = "";
  let video: HTMLVideoElement | undefined;
  try {
    let source: CanvasImageSource; let width = 0; let height = 0;
    if (file.type.startsWith("image/")) {
      if (typeof createImageBitmap !== "function") return null;
      bitmap = await createImageBitmap(file); source = bitmap; width = bitmap.width; height = bitmap.height;
    } else {
      objectUrl = URL.createObjectURL(file); video = document.createElement("video");
      video.preload = "metadata"; video.muted = true; video.playsInline = true; video.src = objectUrl;
      await new Promise<void>((resolve, reject) => { video!.onloadedmetadata = () => resolve(); video!.onerror = () => reject(new Error("Preview unavailable")); });
      if (!Number.isFinite(video.duration) || !video.videoWidth || !video.videoHeight) return null;
      await new Promise<void>((resolve) => { video!.onseeked = () => resolve(); video!.currentTime = Math.min(0.1, Math.max(0, video!.duration / 10)); });
      source = video; width = video.videoWidth; height = video.videoHeight;
    }
    const scale = Math.min(1, THUMBNAIL_EDGE / Math.max(width, height));
    const canvas = document.createElement("canvas"); canvas.width = Math.max(1, Math.round(width * scale)); canvas.height = Math.max(1, Math.round(height * scale));
    const context = canvas.getContext("2d"); if (!context) return null;
    context.drawImage(source, 0, 0, canvas.width, canvas.height);
    let blob = await toWebp(canvas);
    if (!blob || blob.size > THUMBNAIL_MAX_BYTES) {
      const smaller = document.createElement("canvas"); smaller.width = Math.max(1, Math.round(canvas.width * 0.7)); smaller.height = Math.max(1, Math.round(canvas.height * 0.7));
      const smallerContext = smaller.getContext("2d"); if (!smallerContext) return null;
      smallerContext.drawImage(canvas, 0, 0, smaller.width, smaller.height); blob = await toWebp(smaller);
    }
    if (!blob || blob.size > THUMBNAIL_MAX_BYTES) return null;
    return new File([blob], "preview.webp", { type: "image/webp", lastModified: Date.now() });
  } catch { return null; }
  finally { bitmap?.close(); video?.pause(); video?.removeAttribute("src"); video?.load(); if (objectUrl) URL.revokeObjectURL(objectUrl); }
}
