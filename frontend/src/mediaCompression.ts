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


const VIDEO_COMPRESS_THRESHOLD = 12 * 1024 * 1024;
const VIDEO_TARGET_BYTES = 42 * 1024 * 1024;
const VIDEO_MAX_EDGE = 1280;

/**
 * Re-encode large videos in the browser so the original never has to be sent
 * to the API. Uses native MediaRecorder codecs; if the browser cannot safely
 * capture/re-encode the video, it returns the original file instead.
 */
export async function optimizeVideoUpload(file: File): Promise<File> {
  if (!file.type.startsWith("video/") || file.size <= VIDEO_COMPRESS_THRESHOLD) return file;
  if (typeof document === "undefined" || typeof MediaRecorder === "undefined") return file;

  const inputUrl = URL.createObjectURL(file);
  const video = document.createElement("video");
  video.preload = "metadata";
  video.playsInline = true;
  video.muted = false;
  video.src = inputUrl;

  let sourceStream: MediaStream | undefined;
  let canvasStream: MediaStream | undefined;
  let audioContext: AudioContext | undefined;
  let recorder: MediaRecorder | undefined;
  let animationFrame = 0;

  try {
    await new Promise<void>((resolve, reject) => {
      video.onloadedmetadata = () => resolve();
      video.onerror = () => reject(new Error("This video format could not be opened for compression."));
    });
    const duration = Number.isFinite(video.duration) ? video.duration : 0;
    if (!duration || !video.videoWidth || !video.videoHeight) return file;

    const scale = Math.min(1, VIDEO_MAX_EDGE / Math.max(video.videoWidth, video.videoHeight));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(2, Math.round(video.videoWidth * scale / 2) * 2);
    canvas.height = Math.max(2, Math.round(video.videoHeight * scale / 2) * 2);
    const context = canvas.getContext("2d");
    const captureVideo = video as HTMLVideoElement & { captureStream?: () => MediaStream };
    if (!context || typeof canvas.captureStream !== "function" || typeof captureVideo.captureStream !== "function") return file;

    const capturedSource = captureVideo.captureStream();
    sourceStream = capturedSource;
    const capturedCanvas = canvas.captureStream(24);
    canvasStream = capturedCanvas;
    let audioTracks = capturedSource.getAudioTracks();
    if (typeof AudioContext !== "undefined") {
      audioContext = new AudioContext();
      const audioSource = audioContext.createMediaElementSource(video);
      const audioDestination = audioContext.createMediaStreamDestination();
      audioSource.connect(audioDestination);
      await audioContext.resume();
      audioTracks = audioDestination.stream.getAudioTracks();
    }
    const tracks = [
      ...capturedCanvas.getVideoTracks(),
      ...audioTracks,
    ];
    if (!tracks.some((track) => track.kind === "video")) return file;
    const combined = new MediaStream(tracks);

    const estimatedVideoBitrate = Math.floor((VIDEO_TARGET_BYTES * 8) / duration) - 96_000;
    const videoBitsPerSecond = Math.max(350_000, Math.min(1_500_000, estimatedVideoBitrate));
    const mimeCandidates = [
      "video/webm;codecs=vp9,opus",
      "video/webm;codecs=vp8,opus",
      "video/webm",
      "video/mp4",
    ];
    const mimeType = mimeCandidates.find((candidate) => MediaRecorder.isTypeSupported(candidate));
    if (!mimeType) return file;

    const chunks: BlobPart[] = [];
    const output = await new Promise<Blob>((resolve, reject) => {
      try {
        recorder = new MediaRecorder(combined, {
          mimeType,
          videoBitsPerSecond,
          audioBitsPerSecond: 96_000,
        });
      } catch {
        reject(new Error("This browser does not support video compression."));
        return;
      }
      recorder.ondataavailable = (event) => {
        if (event.data.size) chunks.push(event.data);
      };
      recorder.onerror = () => reject(new Error("Video compression failed."));
      recorder.onstop = () => resolve(new Blob(chunks, { type: recorder?.mimeType || mimeType }));

      const drawFrame = () => {
        if (video.paused || video.ended) return;
        context.drawImage(video, 0, 0, canvas.width, canvas.height);
        animationFrame = requestAnimationFrame(drawFrame);
      };

      recorder.start(1000);
      video.onended = () => {
        if (recorder?.state === "recording") recorder.stop();
      };
      video.play().then(() => {
        context.drawImage(video, 0, 0, canvas.width, canvas.height);
        animationFrame = requestAnimationFrame(drawFrame);
      }).catch(reject);
    });

    if (!output.size || output.size >= file.size) return file;
    const extension = output.type.includes("mp4") ? "mp4" : "webm";
    const baseName = file.name.replace(/\.[^.]+$/, "") || "video";
    return new File([output], baseName + "-compressed." + extension, {
      type: output.type || "video/webm",
      lastModified: file.lastModified,
    });
  } catch {
    // Keep the original if the browser codec or capture API is unavailable.
    return file;
  } finally {
    if (animationFrame) cancelAnimationFrame(animationFrame);
    if (recorder?.state === "recording") recorder.stop();
    sourceStream?.getTracks().forEach((track) => track.stop());
    canvasStream?.getTracks().forEach((track) => track.stop());
    if (audioContext && audioContext.state !== "closed") await audioContext.close();
    video.pause();
    video.removeAttribute("src");
    video.load();
    URL.revokeObjectURL(inputUrl);
  }
}
