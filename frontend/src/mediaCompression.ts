const IMAGE_TARGET_BYTES = 8.5 * 1024 * 1024;
const MAX_IMAGE_EDGE = 2560;

function canvasBlob(canvas: HTMLCanvasElement, type: string, quality: number): Promise<Blob | null> {
  return new Promise((resolve) => canvas.toBlob(resolve, type, quality));
}

/** Compress large still images in the browser before they reach the API. */
export async function optimizeImageUpload(file: File): Promise<File> {
  if (!file.type.startsWith("image/") || /image\/(gif|svg\+xml)/i.test(file.type) || file.size <= IMAGE_TARGET_BYTES) {
    return file;
  }
  if (typeof createImageBitmap !== "function") return file;

  let bitmap: ImageBitmap | undefined;
  try {
    bitmap = await createImageBitmap(file);
    let scale = Math.min(1, MAX_IMAGE_EDGE / Math.max(bitmap.width, bitmap.height));
    let best: Blob | null = null;

    for (let pass = 0; pass < 4; pass += 1) {
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(bitmap.width * scale));
      canvas.height = Math.max(1, Math.round(bitmap.height * scale));
      const context = canvas.getContext("2d");
      if (!context) return file;
      context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);

      for (const quality of [0.86, 0.76, 0.66, 0.56]) {
        const blob = await canvasBlob(canvas, "image/webp", quality);
        if (!blob) continue;
        if (!best || blob.size < best.size) best = blob;
        if (blob.size <= IMAGE_TARGET_BYTES) break;
      }
      if (best && best.size <= IMAGE_TARGET_BYTES) break;
      scale *= 0.82;
    }

    if (!best || best.size >= file.size) return file;
    const extension = best.type === "image/webp" ? "webp" : best.type === "image/jpeg" ? "jpg" : "png";
    const baseName = file.name.replace(/\.[^.]+$/, "") || "image";
    return new File([best], baseName + "." + extension, {
      type: best.type || "application/octet-stream",
      lastModified: file.lastModified,
    });
  } catch {
    // Unsupported image codecs or browser canvas restrictions should not block upload.
    return file;
  } finally {
    bitmap?.close();
  }
}
