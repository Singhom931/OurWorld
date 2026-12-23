import { useEffect, useState } from "react";
import { optimizeImageUpload, optimizeVideoUpload } from "./mediaCompression";

import { createMediaThumbnail } from "./galleryThumbnail";

const API_BASE = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/$/, "");
type MediaRef = { index: number; media_type: string; filename: string; has_thumbnail?: boolean };
type GalleryPreview = { id: string; user_id: string; submission_id?: string; media_index?: number };
type Submission = {
  id: string;
  user_id: string;
  status: string;
  submitted_at?: string;
  reviewed_at?: string;
  media: MediaRef[];
};
type Challenge = {
  id: string;
  kind: string;
  title: string;
  prompt: string;
  reward: number;
  level?: string;
  status: string;
  targets: string[];
  reviewers?: Record<string, string>;
  reviewer_id?: string;
  creator_id?: string;
  created_at?: string;
  submissions: Submission[];
  submission_count?: number;
  gallery_previews?: GalleryPreview[];
};
type ChallengeCard = Omit<Challenge, "submissions"> & { submission_count: number; own_pending: boolean };
type GalleryPayload = { challenges: Challenge[]; gallery?: Challenge[] };
type AdminPayload = { members: { user_id: string; balance: number }[]; challenges: Challenge[]; ledger: { user_id: string; delta: number; reason: string; at: string }[] };
type MediaUrls = Record<string, string>;

function currentTelegramUserId(initData: string): string {
  try {
    const raw = new URLSearchParams(initData).get("user");
    return raw ? String(JSON.parse(raw).id || "") : "";
  } catch { return ""; }
}
function mediaKey(challengeId: string, submissionId: string, index: number) {
  return challengeId + ":" + submissionId + ":" + index;
}
function niceStatus(status: string) {
  return status.replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function VideoMedia({ src, filename }: { src: string; filename: string }) {
  const [buffering, setBuffering] = useState(true);
  const [expanded, setExpanded] = useState(false);
  const [failed, setFailed] = useState(false);

  return <div className="video-player">
    <video
      src={src}
      controls
      playsInline
      preload="metadata"
      aria-label={filename || "Submitted video"}
      onLoadStart={() => { setBuffering(true); setFailed(false); }}
      onWaiting={() => setBuffering(true)}
      onStalled={() => setBuffering(true)}
      onCanPlay={() => setBuffering(false)}
      onPlaying={() => setBuffering(false)}
      onPause={() => setBuffering(false)}
      onError={() => { setBuffering(false); setFailed(true); }}
    />
    {buffering && !failed && <span className="video-loading" role="status"><span className="loading-spinner" />Loading video…</span>}
    {failed && <span className="video-error" role="alert">Video could not be played. Try refreshing the gallery.</span>}
    <button className="video-expand" type="button" onClick={() => setExpanded(true)} aria-label="Open video in large player">⛶ Expand</button>
    {expanded && <div className="video-lightbox" role="dialog" aria-modal="true" aria-label="Video player" onClick={() => setExpanded(false)}>
      <button className="video-close" type="button" onClick={() => setExpanded(false)} aria-label="Close video">✕</button>
      <div className="video-lightbox-content" onClick={(event) => event.stopPropagation()}>
        <video
          src={src}
          controls
          autoPlay
          preload="auto"
          aria-label={filename || "Submitted video"}
          onLoadStart={() => setBuffering(true)}
          onWaiting={() => setBuffering(true)}
          onStalled={() => setBuffering(true)}
          onCanPlay={() => setBuffering(false)}
          onPlaying={() => setBuffering(false)}
          onError={() => setFailed(true)}
        />
        {buffering && !failed && <span className="video-loading large" role="status"><span className="loading-spinner" />Buffering video…</span>}
        {failed && <span className="video-error">Video could not be played. Try refreshing the gallery.</span>}
      </div>
    </div>}
  </div>;
}

export default function App() {
  const params = new URLSearchParams(window.location.search);
  const challengeId = params.get("challenge_id") || "";
  const submissionId = params.get("submission_id") || "";
  const adminMode = params.get("admin") === "1";
  const initData = window.Telegram?.WebApp?.initData || "";
  const userId = currentTelegramUserId(initData);
  const [tab, setTab] = useState<"challenges" | "gallery">(submissionId || params.get("view") === "gallery" ? "gallery" : "challenges");
  const [gallery, setGallery] = useState<ChallengeCard[]>([]);
  const [sharedGallery, setSharedGallery] = useState<Challenge[]>([]);
  const [expandedGalleryId, setExpandedGalleryId] = useState("");
  const [galleryLoadingId, setGalleryLoadingId] = useState("");
  const [adminData, setAdminData] = useState<AdminPayload | null>(null);
  const [adminMessage, setAdminMessage] = useState("");
  const [adminBusy, setAdminBusy] = useState("");
  const [previewBackfillBusy, setPreviewBackfillBusy] = useState(false);
  const [pointUser, setPointUser] = useState("");
  const [pointDelta, setPointDelta] = useState("10");
  const [pointReason, setPointReason] = useState("Admin adjustment");
  const [galleryMessage, setGalleryMessage] = useState("");
  const [loading, setLoading] = useState(false);
  const [mediaUrls, setMediaUrls] = useState<MediaUrls>({});
  const [mediaLoadingKey, setMediaLoadingKey] = useState("");
  const [thumbnailUrls, setThumbnailUrls] = useState<MediaUrls>({});
  const [previewUrls, setPreviewUrls] = useState<MediaUrls>({});
  const [challenge, setChallenge] = useState<Pick<Challenge, "id" | "title" | "prompt" | "reward" | "level" | "status"> | null>(null);
  const [challengeMessage, setChallengeMessage] = useState("");
  const [challengeBusy, setChallengeBusy] = useState(false);
  const [reviewBusy, setReviewBusy] = useState("");
  const [reviewMessage, setReviewMessage] = useState("");

  async function loadChallenges() {
    if (!initData || !API_BASE) return;
    setLoading(true);
    try {
      const response = await fetch(API_BASE + "/api/v1/challenges", { headers: { "X-Telegram-Init-Data": initData } });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Could not load challenges.");
      setGallery((payload.challenges || []) as ChallengeCard[]);
      setGalleryMessage("");
    } catch (error) {
      setGalleryMessage(error instanceof Error ? error.message : "Could not load challenges.");
    } finally { setLoading(false); }
  }

  async function loadGallery() {
    if (!initData || !API_BASE) return;
    setLoading(true);
    try {
      const response = await fetch(API_BASE + "/api/v1/gallery", { headers: { "X-Telegram-Init-Data": initData } });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Could not load the shared gallery.");
      setSharedGallery((payload as GalleryPayload).gallery || (payload as GalleryPayload).challenges || []);
      setGalleryMessage("");
    } catch (error) {
      setGalleryMessage(error instanceof Error ? error.message : "Could not load gallery.");
    } finally { setLoading(false); }
  }

  async function loadGalleryChallenge(challengeIdToLoad: string) {
    if (!initData || !API_BASE) return;
    setGalleryLoadingId(challengeIdToLoad);
    try {
      const response = await fetch(API_BASE + "/api/v1/gallery/" + encodeURIComponent(challengeIdToLoad), {
        headers: { "X-Telegram-Init-Data": initData },
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Could not load these submissions.");
      setSharedGallery((current) => current.map((item) => item.id === challengeIdToLoad ? payload as Challenge : item));
      setExpandedGalleryId(challengeIdToLoad);
      setGalleryMessage("");
    } catch (error) {
      setGalleryMessage(error instanceof Error ? error.message : "Could not load submissions.");
    } finally { setGalleryLoadingId(""); }
  }

  async function loadMedia(item: Challenge, submission: Submission, media: MediaRef) {
    const key = mediaKey(item.id, submission.id, media.index);
    if (mediaUrls[key] || mediaLoadingKey === key) return;
    setMediaLoadingKey(key);
    const url = API_BASE + "/api/v1/gallery/" + encodeURIComponent(item.id) + "/submissions/" + encodeURIComponent(submission.id) + "/media/" + media.index;
    try {
      const response = await fetch(url, { headers: { "X-Telegram-Init-Data": initData } });
      if (!response.ok) throw new Error("Media could not be loaded.");
      const objectUrl = URL.createObjectURL(await response.blob());
      setMediaUrls((current) => ({ ...current, [key]: objectUrl }));
    } catch (error) {
      setGalleryMessage(error instanceof Error ? error.message : "Media could not be loaded.");
    } finally { setMediaLoadingKey((current) => current === key ? "" : current); }
  }

  async function openGalleryPreview(item: Challenge, preview: GalleryPreview) {
    if (!preview.submission_id || preview.media_index === undefined) {
      setGalleryMessage("This preview is not linked to its original media yet. Refresh the gallery and try again.");
      return;
    }
    let detailed = item;
    if (!(item.submissions || []).length) {
      setGalleryLoadingId(item.id);
      try {
        const response = await fetch(API_BASE + "/api/v1/gallery/" + encodeURIComponent(item.id), {
          headers: { "X-Telegram-Init-Data": initData },
        });
        const payload = await response.json();
        if (!response.ok) throw new Error(payload.detail || "Could not load this submission.");
        detailed = payload as Challenge;
        setSharedGallery((current) => current.map((entry) => entry.id === item.id ? detailed : entry));
      } catch (error) {
        setGalleryMessage(error instanceof Error ? error.message : "Could not load this submission.");
        return;
      } finally { setGalleryLoadingId(""); }
    }
    const submission = (detailed.submissions || []).find((entry) => entry.id === preview.submission_id);
    const media = submission?.media.find((entry) => entry.index === preview.media_index);
    if (!submission || !media) {
      setGalleryMessage("The original media for this preview could not be found.");
      return;
    }
    setExpandedGalleryId(item.id);
    await loadMedia(detailed, submission, media);
  }

  async function loadAdmin() {
    if (!initData || !API_BASE) return;
    setAdminBusy("loading"); setAdminMessage("");
    try {
      const response = await fetch(API_BASE + "/api/v1/admin/dashboard", { headers: { "X-Telegram-Init-Data": initData } });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Could not load admin dashboard.");
      setAdminData(payload as AdminPayload);
      setPointUser((payload.members?.[0]?.user_id) || "");
    } catch (error) {
      setAdminMessage(error instanceof Error ? error.message : "Could not load admin dashboard.");
    } finally { setAdminBusy(""); }
  }

  async function backfillGalleryPreviews(force = false) {
    if (!initData || !API_BASE || (previewBackfillBusy && !force)) return;
    setPreviewBackfillBusy(true);
    setAdminMessage("Preparing historical gallery previews…");
    let offset = 0;
    let processed = 0;
    let generated = 0;
    let reused = 0;
    let skipped = 0;
    try {
      while (true) {
        const response = await fetch(API_BASE + "/api/v1/admin/gallery/previews/backfill", {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Telegram-Init-Data": initData },
          body: JSON.stringify({ offset, limit: 5 }),
        });
        const payload = await response.json();
        if (!response.ok) throw new Error(payload.detail || "Could not generate historical previews.");
        processed += Number(payload.processed || 0);
        generated += Number(payload.generated || 0);
        reused += Number(payload.reused || 0);
        skipped += Number(payload.skipped || 0);
        setAdminMessage("Processed " + processed + " media items · generated " + generated + " previews…");
        if (!payload.has_more) break;
        const nextOffset = Number(payload.next_offset);
        if (!Number.isInteger(nextOffset) || nextOffset <= offset) {
          throw new Error("Preview migration stopped because its continuation cursor did not advance.");
        }
        offset = nextOffset;
      }
      setAdminMessage("Historical previews complete · " + generated + " generated, " + reused + " existing previews reused, " + skipped + " unsupported or unavailable items skipped.");
    } catch (error) {
      setAdminMessage(error instanceof Error ? error.message : "Historical preview generation failed.");
    } finally {
      setPreviewBackfillBusy(false);
    }
  }

  async function resetAndRegenerateGalleryPreviews() {
    if (!initData || !API_BASE || previewBackfillBusy) return;
    if (!window.confirm("Remove every existing gallery preview reference, including placeholder previews, then regenerate previews from the original submitted media? Existing submissions and original media will not be deleted.")) return;
    setPreviewBackfillBusy(true);
    setAdminMessage("Clearing old gallery previews…");
    try {
      const response = await fetch(API_BASE + "/api/v1/admin/gallery/previews/reset", {
        method: "POST",
        headers: { "X-Telegram-Init-Data": initData },
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Could not clear old gallery previews.");
      setPreviewBackfillBusy(false);
      await backfillGalleryPreviews(true);
    } catch (error) {
      setAdminMessage(error instanceof Error ? error.message : "Could not reset gallery previews.");
      setPreviewBackfillBusy(false);
    }
  }

  async function adminAction(key: string, url: string, method: "DELETE" | "POST", body?: unknown) {
    if (!window.confirm(key.startsWith("delete-challenge:") ? "Delete this challenge and remove its submissions from the gallery? Stored media deletion will also be attempted." : key.startsWith("delete-submission:") ? "Delete this submission and remove it from the gallery?" : "Apply this points adjustment?")) return;
    setAdminBusy(key); setAdminMessage("");
    try {
      const response = await fetch(API_BASE + url, {
        method,
        headers: { "Content-Type": "application/json", "X-Telegram-Init-Data": initData },
        ...(body ? { body: JSON.stringify(body) } : {}),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Admin action failed.");
      setAdminMessage("Saved successfully.");
      await loadAdmin();
    } catch (error) {
      setAdminMessage(error instanceof Error ? error.message : "Admin action failed.");
    } finally { setAdminBusy(""); }
  }

  useEffect(() => {
    window.Telegram?.WebApp?.ready();
    window.Telegram?.WebApp?.expand?.();
    // The media-submission screen needs only the selected challenge details.
    // Do not load the entire gallery and all stored media in the background.
    if (!challengeId && tab === "challenges") void loadChallenges();
    if (adminMode) void loadAdmin();
  }, [initData, adminMode, challengeId, tab]);

  useEffect(() => {
    if (tab === "gallery" && !challengeId && !submissionId) void loadGallery();
  }, [tab, initData]);

  useEffect(() => {
    if (tab !== "gallery" || !initData || !API_BASE || !sharedGallery.length) return;
    let cancelled = false;
    const jobs = sharedGallery.flatMap((item) => (item.gallery_previews || []).map((preview) => ({
      key: item.id + ":" + preview.id,
      url: API_BASE + "/api/v1/gallery/" + encodeURIComponent(item.id) + "/preview/" + encodeURIComponent(preview.id),
    }))).filter((job) => !previewUrls[job.key]);
    let cursor = 0;
    async function worker() {
      while (!cancelled) {
        const job = jobs[cursor++];
        if (!job) return;
        try {
          const response = await fetch(job.url, { headers: { "X-Telegram-Init-Data": initData } });
          if (!response.ok) continue;
          const objectUrl = URL.createObjectURL(await response.blob());
          if (cancelled) { URL.revokeObjectURL(objectUrl); continue; }
          setPreviewUrls((current) => {
            if (current[job.key]) { URL.revokeObjectURL(objectUrl); return current; }
            return { ...current, [job.key]: objectUrl };
          });
        } catch { /* Keep the placeholder for an unavailable preview. */ }
      }
    }
    void Promise.all(Array.from({ length: Math.min(6, jobs.length) }, () => worker()));
    return () => { cancelled = true; };
  }, [sharedGallery, initData, tab]);

  useEffect(() => {
    if (!challengeId || submissionId || !initData || !API_BASE) return;
    fetch(API_BASE + "/api/v1/challenges/" + encodeURIComponent(challengeId), {
      headers: { "X-Telegram-Init-Data": initData },
    }).then(async (response) => {
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Could not load this challenge.");
      setChallenge(payload);
    }).catch((error: Error) => setChallengeMessage(error.message));
  }, [challengeId, submissionId, initData]);

  async function submitChallengeFiles(selectedFiles?: FileList | null) {
    if (!selectedFiles?.length || !challengeId) return;
    const originals = Array.from(selectedFiles);
    setChallengeBusy(true); setChallengeMessage("");
    try {
      const prepared: File[] = [];
      let originalBytes = 0;
      let preparedBytes = 0;
      setChallengeMessage("Compressing large photos and videos where your browser supports it…");
      for (const original of originals) {
        originalBytes += original.size;
        const imageOptimized = await optimizeImageUpload(original);
        const file = await optimizeVideoUpload(imageOptimized);
        if (file.size > 50 * 1024 * 1024) {
          throw new Error(file.name + " is larger than 50 MB. Please trim or compress this file before uploading.");
        }
        prepared.push(file);
        preparedBytes += file.size;
      }
      if (preparedBytes > 80 * 1024 * 1024) {
        throw new Error("The combined upload must be 80 MB or less. Try uploading fewer files at a time.");
      }
      const body = new FormData();
      prepared.forEach((file) => body.append("files", file));
      for (let index = 0; index < prepared.length; index += 1) {
        const thumbnail = await createMediaThumbnail(prepared[index]);
        if (thumbnail) body.append("thumbnail_files", thumbnail, "preview-" + index + ".webp");
      }
      setChallengeMessage("Uploading media securely to your private gallery…");
      const response = await fetch(API_BASE + "/api/v1/challenges/" + encodeURIComponent(challengeId) + "/submit", {
        method: "POST", headers: { "X-Telegram-Init-Data": initData }, body,
      });
      const payload = await response.json().catch(() => ({} as { detail?: string; message?: string; }));
      if (!response.ok) {
        const fallback = "Submission failed (HTTP " + response.status + "). Check the gallery before retrying in case Telegram stored the media.";
        throw new Error(payload.detail || fallback);
      }
      const saved = Math.max(0, originalBytes - preparedBytes);
      const optimizationNote = saved > 0
        ? " Media compression saved " + (saved / (1024 * 1024)).toFixed(1) + " MB."
        : "";
      setChallengeMessage((payload.message || "Your media was submitted.") + optimizationNote);
    } catch (error) {
      setChallengeMessage(error instanceof Error ? error.message : "Submission failed.");
    } finally { setChallengeBusy(false); }
  }
  async function reviewSubmission(item: Challenge, submission: Submission, action: "approve" | "revise") {
    const key = item.id + ":" + submission.id;
    setReviewBusy(key); setReviewMessage("");
    try {
      const response = await fetch(API_BASE + "/api/v1/gallery/" + encodeURIComponent(item.id) + "/submissions/" + encodeURIComponent(submission.id) + "/review", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Telegram-Init-Data": initData },
        body: JSON.stringify({ action }),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Review action failed.");
      setReviewMessage(action === "approve" ? "Submission approved." : "Revision requested.");
      await loadGallery();
      await loadChallenges();
    } catch (error) {
      setReviewMessage(error instanceof Error ? error.message : "Review action failed.");
    } finally { setReviewBusy(""); }
  }

  if (adminMode) {
    return <main className="miniapp admin-page">
      <header className="app-header">
        <div><a className="wordmark" href="/">OURWORLD</a><p>Administrator workspace</p></div>
        <span className="private-label">ADMIN ONLY</span>
      </header>
      <div className="section-heading"><div><p className="eyebrow">CONTROL CENTRE</p><h1>Admin dashboard</h1></div><div className="section-actions"><button className="secondary-button" disabled={previewBackfillBusy || !!adminBusy} onClick={() => void backfillGalleryPreviews()}>{previewBackfillBusy ? "Generating previews…" : "Generate missing previews"}</button><button className="danger-button" disabled={previewBackfillBusy || !!adminBusy} onClick={() => void resetAndRegenerateGalleryPreviews()}>{previewBackfillBusy ? "Refreshing previews…" : "Clear & regenerate previews"}</button><button className="refresh-button" onClick={() => { void loadAdmin(); }}>↻ Refresh</button></div></div>
      {adminMessage && <p className="notice">{adminMessage}</p>}
      {!adminData && <p className="muted">{adminBusy === "loading" ? "Loading admin data…" : "Admin data unavailable."}</p>}
      {adminData && <>
        <section className="admin-panel">
          <p className="eyebrow">POINT BALANCES</p><h2>Manage both accounts</h2>
          <div className="admin-members">
            {adminData.members.map((member) => <div className="admin-member" key={member.user_id}><span>{member.user_id}</span><strong>{member.balance} points</strong></div>)}
          </div>
          <div className="admin-point-form">
            <label>Account<select value={pointUser} onChange={(event) => setPointUser(event.target.value)}>{adminData.members.map((member) => <option key={member.user_id} value={member.user_id}>{member.user_id}</option>)}</select></label>
            <label>Adjustment (+/- points)<input type="number" value={pointDelta} onChange={(event) => setPointDelta(event.target.value)} /></label>
            <label>Reason<input value={pointReason} onChange={(event) => setPointReason(event.target.value)} maxLength={90} /></label>
            <button className="primary-button" disabled={!pointUser || !Number.isInteger(Number(pointDelta)) || Number(pointDelta) === 0 || !!adminBusy} onClick={() => void adminAction("points", "/api/v1/admin/points", "POST", { user_id: pointUser, delta: Number(pointDelta), reason: pointReason })}>Apply points adjustment</button>
          </div>
        </section>
        <section className="admin-panel">
          <div className="section-heading compact"><div><p className="eyebrow">ALL RECORDS</p><h2>Challenges and submissions</h2></div><a className="secondary-button" href="/?view=gallery">Open combined gallery</a></div>
          {adminData.challenges.length === 0 && <p className="empty-state">No challenges exist.</p>}
          {adminData.challenges.map((item) => <article className="admin-challenge" key={item.id}>
            <div><strong>{item.title}</strong><p>{item.id} · {item.status} · {item.reward} points</p><small>Targets: {(item.targets || []).join(", ")}</small></div>
            <button className="danger-button" disabled={!!adminBusy} onClick={() => void adminAction("delete-challenge:" + item.id, "/api/v1/admin/challenges/" + encodeURIComponent(item.id), "DELETE")}>Delete challenge</button>
            {(item.submissions || []).map((submission) => <div className="admin-submission" key={submission.id}>
              <span>{submission.user_id} · {submission.status} · {submission.id}</span>
              <button className="danger-button small-danger" disabled={!!adminBusy} onClick={() => void adminAction("delete-submission:" + submission.id, "/api/v1/admin/challenges/" + encodeURIComponent(item.id) + "/submissions/" + encodeURIComponent(submission.id), "DELETE")}>Remove from gallery</button>
            </div>)}
          </article>)}
        </section>
        <section className="admin-panel">
          <p className="eyebrow">RECENT POINT ACTIVITY</p>
          {adminData.ledger.slice().reverse().map((entry, index) => <div className="admin-member" key={entry.at + index}><span>{entry.user_id} · {entry.reason}</span><strong>{entry.delta > 0 ? "+" : ""}{entry.delta}</strong></div>)}
        </section>
      </>}
      <footer className="app-footer">ADMIN ACTIONS ARE RESTRICTED BY SERVER-SIDE TELEGRAM ID CHECKS</footer>
    </main>;
  }

  if (challengeId && !submissionId) {
    return <main className="miniapp upload-page">
      <header className="app-header"><a className="wordmark" href="/">OURWORLD</a><span>CHALLENGE SUBMISSION</span></header>
      <section className="upload-card">
        <p className="eyebrow">YOUR CHALLENGE</p>
        <h1>{challenge?.title || "Submit media"}</h1>
        {challenge ? <><p className="challenge-prompt">{challenge.prompt}</p><p className="reward">Reward · {challenge.reward} points</p></> : <p>{challengeMessage || "Loading challenge…"}</p>}
        {challenge && <p className="muted small">Large photos and videos are compressed automatically when your browser supports it. Videos are resized to up to 720p/1280px and re-encoded at a lower bitrate. Files up to 50 MB each and 80 MB combined are supported; larger videos are stored in parts and reassembled in the gallery.</p>}
        {challenge && !challengeMessage && <div className="upload-actions">
          <label className="primary-button">{challengeBusy ? "Uploading…" : "Choose from gallery"}
            <input type="file" accept="image/*,video/*,audio/*" multiple disabled={challengeBusy || !initData} onChange={(event) => { void submitChallengeFiles(event.currentTarget.files); event.currentTarget.value = ""; }} />
          </label>
          <label className="secondary-button">{challengeBusy ? "Uploading…" : "Take a photo / video"}
            <input type="file" accept="image/*,video/*" capture="environment" disabled={challengeBusy || !initData} onChange={(event) => { void submitChallengeFiles(event.currentTarget.files); event.currentTarget.value = ""; }} />
          </label>
        </div>}
        {challengeMessage && <p className="notice">{challengeMessage}</p>}
        {!initData && <p className="notice">Open this screen inside Telegram to submit.</p>}
        <a className="text-link" href="/">Back to OurWorld</a>
      </section>
    </main>;
  }

  return <main className="miniapp">
    <header className="app-header">
      <div><a className="wordmark" href="/">OURWORLD</a><p>Two people · One shared space</p></div>
      <span className="private-label">PRIVATE GALLERY</span>
    </header>
    <nav className="tabs">
      <button className={tab === "challenges" ? "active" : ""} onClick={() => setTab("challenges")}>Challenges <span>{gallery.length}</span></button>
      <button className={tab === "gallery" ? "active" : ""} onClick={() => setTab("gallery")}>Shared gallery</button>
    </nav>
    {reviewMessage && <p className="notice global-notice">{reviewMessage}</p>}
    {!initData && <p className="notice">Open OurWorld from Telegram to access the shared space.</p>}
    {galleryMessage && <p className="notice">{galleryMessage}</p>}
    {tab === "challenges" && <section className="challenge-list">
      <div className="section-heading"><div><p className="eyebrow">YOUR SHARED WORLD</p><h1>Challenges</h1></div><button className="refresh-button" onClick={() => void loadChallenges()}>↻ Refresh</button></div>
      {loading && !gallery.length && <p className="muted">Loading challenges…</p>}
      {!loading && !gallery.length && <p className="empty-state">No challenges yet. New challenges will appear here.</p>}
      {gallery.map((item) => {
        const isTarget = item.targets.includes(userId);
        const ownPending = item.own_pending;
        const closed = ["completed", "declined", "withdrawn"].includes(item.status);
        return <article className="challenge-card" key={item.id}>
          <div className="card-top"><span className="kind">{item.kind || "Challenge"}</span><span className={"status status-" + item.status}>{niceStatus(item.status)}</span></div>
          <h2>{item.title}</h2><p className="challenge-prompt">{item.prompt}</p>
          <div className="card-meta"><span>{item.level || "Custom"}</span><span>{item.reward} points</span><span>{item.submission_count} submission(s)</span></div>
          {isTarget && !closed && !ownPending && <a className="primary-button submit-link" href={"?challenge_id=" + encodeURIComponent(item.id)}>Submit media</a>}
          {ownPending && <p className="muted small">Your submission is awaiting review.</p>}
          <button className="subtle-link" onClick={() => setTab("gallery")}>View submissions →</button>
        </article>;
      })}
    </section>}
    {tab === "gallery" && <section className="gallery-section">
      <div className="section-heading"><div><p className="eyebrow">VISIBLE TO BOTH PARTICIPANTS</p><h1>Shared gallery</h1></div><button className="refresh-button" onClick={() => void loadGallery()}>↻ Refresh</button></div>
      {loading && !sharedGallery.length && <p className="muted">Loading shared gallery…</p>}
      {!loading && !sharedGallery.length && <p className="empty-state">No shared challenges yet.</p>}
      {sharedGallery.map((item) => {
        const expanded = expandedGalleryId === item.id;
        const submissions = item.submissions || [];
        return <article className="gallery-challenge" key={item.id}>
          <div className="gallery-challenge-heading">
            <div><p className="eyebrow">{item.kind || "Challenge"} · {niceStatus(item.status)}</p><h2>{item.title}</h2>
              <p className="muted small">{item.submission_count || 0} submission(s)</p></div>
            <div className="gallery-preview-strip" aria-label="Recent submission thumbnails">
              {(item.gallery_previews || []).map((preview) => {
                const key = item.id + ":" + preview.id;
                const previewUrl = previewUrls[key];
                return <button className="gallery-preview-button" type="button" key={preview.id} disabled={galleryLoadingId === item.id}
                  onClick={() => void openGalleryPreview(item, preview)} aria-label="Open submission media directly">
                  {previewUrl ? <img src={previewUrl} alt="Submission thumbnail" loading="lazy" /> : <span className="gallery-preview-placeholder" />}
                </button>;
              })}
              {!(item.gallery_previews || []).length && <span className="gallery-no-preview">No previews yet</span>}
              {galleryLoadingId === item.id && <span className="gallery-no-preview">Loading…</span>}
            </div>
          </div>
          {expanded && <>
            {!submissions.length && <p className="empty-state">No submissions for this challenge yet.</p>}
            {submissions.map((submission) => {
              const expectedReviewer = item.reviewers?.[submission.user_id] || item.reviewer_id || "";
              const canReview = expectedReviewer === userId && submission.status === "awaiting_review";
              const focused = item.id === challengeId && submission.id === submissionId;
              return <article className={"submission-card " + (focused ? "focused" : "")} key={item.id + submission.id}>
                <div className="submission-heading"><div><p className="eyebrow">{item.title}</p><h2>{submission.user_id === userId ? "Your submission" : "Partner submission"}</h2></div><span className={"status status-" + submission.status}>{niceStatus(submission.status)}</span></div>
                <div className="media-grid">
                  {submission.media.map((media) => {
                    const key = mediaKey(item.id, submission.id, media.index);
                    const url = mediaUrls[key];
                    const thumbnailUrl = thumbnailUrls[key];
                    const isVideo = media.media_type === "video" || media.media_type === "video_note";
                    return <div className="media-tile" key={media.index}>
                      {!url ? <button className={thumbnailUrl ? "media-thumb" : "media-load-button"} type="button" disabled={mediaLoadingKey === key} onClick={() => void loadMedia(item, submission, media)}>
                        {thumbnailUrl ? <img src={thumbnailUrl} alt={media.filename || "Media thumbnail"} /> : <span className="media-load-icon">{isVideo ? "▶" : media.media_type === "photo" ? "▧" : "↓"}</span>}
                        {isVideo && <span className="media-play-overlay">▶</span>}
                        {mediaLoadingKey === key && <span className="media-loading-overlay" role="status"><span className="loading-spinner" />Loading…</span>}
                        {!thumbnailUrl && mediaLoadingKey !== key && <span>{isVideo ? "Play video" : media.media_type === "photo" ? "View photo" : "Open file"}</span>}
                        {!thumbnailUrl && <small>{media.filename || media.media_type}</small>}
                      </button> :
                        media.media_type === "photo" ? <a href={url} target="_blank" rel="noreferrer"><img src={url} alt={media.filename || "Challenge submission"} /></a> :
                        isVideo ? <VideoMedia src={url} filename={media.filename || "Submitted video"} /> :
                        media.media_type === "voice" || media.media_type === "audio" ? <audio src={url} controls /> :
                        <a className="file-link" href={url} target="_blank" rel="noreferrer">{media.filename || "Open submitted file"}</a>}
                    </div>;
                  })}
                </div>
                <div className="submission-footer"><span>{submission.submitted_at ? new Date(submission.submitted_at).toLocaleString() : "Submission"}</span>
                  {canReview && <div className="review-actions">
                    <button className="primary-button" disabled={reviewBusy === item.id + ":" + submission.id} onClick={() => void reviewSubmission(item, submission, "approve")}>{reviewBusy === item.id + ":" + submission.id ? "Saving…" : "Approve"}</button>
                    <button className="secondary-button" disabled={reviewBusy === item.id + ":" + submission.id} onClick={() => void reviewSubmission(item, submission, "revise")}>Request revision</button>
                  </div>}
                </div>
              </article>;
            })}
          </>}
        </article>;
      })}
    </section>}
    <footer className="app-footer">OURWORLD · SHARED BETWEEN TWO INVITED ACCOUNTS</footer>
  </main>;
}

    if (!window.confirm(key.startsWith("delete-challenge:") ? "Delete this challenge and remove its submissions from the gallery? Stored media deletion will also be attempted." : key.startsWith("delete-submission:") ? "Delete this submission and remove it from the gallery?" : "Apply this points adjustment?")) return;
    setAdminBusy(key); setAdminMessage("");
    try {
      const response = await fetch(API_BASE + url, {
        method,
        headers: { "Content-Type": "application/json", "X-Telegram-Init-Data": initData },
        ...(body ? { body: JSON.stringify(body) } : {}),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Admin action failed.");
      setAdminMessage("Saved successfully.");
      await loadAdmin();
    } catch (error) {
      setAdminMessage(error instanceof Error ? error.message : "Admin action failed.");
    } finally { setAdminBusy(""); }
  }

  useEffect(() => {
    window.Telegram?.WebApp?.ready();
    window.Telegram?.WebApp?.expand?.();
    // The media-submission screen needs only the selected challenge details.
    // Do not load the entire gallery and all stored media in the background.
    if (!challengeId && tab === "challenges") void loadChallenges();
    if (adminMode) void loadAdmin();
  }, [initData, adminMode, challengeId, tab]);

  useEffect(() => {
    if (tab === "gallery" && !challengeId && !submissionId) void loadGallery();
  }, [tab, initData]);

  useEffect(() => {
    if (tab !== "gallery" || !initData || !API_BASE || !sharedGallery.length) return;
    let cancelled = false;
    const jobs = sharedGallery.flatMap((item) => (item.gallery_previews || []).map((preview) => ({
      key: item.id + ":" + preview.id,
      url: API_BASE + "/api/v1/gallery/" + encodeURIComponent(item.id) + "/preview/" + encodeURIComponent(preview.id),
    }))).filter((job) => !previewUrls[job.key]);
    let cursor = 0;
    async function worker() {
      while (!cancelled) {
        const job = jobs[cursor++];
        if (!job) return;
        try {
          const response = await fetch(job.url, { headers: { "X-Telegram-Init-Data": initData } });
          if (!response.ok) continue;
          const objectUrl = URL.createObjectURL(await response.blob());
          if (cancelled) { URL.revokeObjectURL(objectUrl); continue; }
          setPreviewUrls((current) => {
            if (current[job.key]) { URL.revokeObjectURL(objectUrl); return current; }
            return { ...current, [job.key]: objectUrl };
          });
        } catch { /* Keep the placeholder for an unavailable preview. */ }
      }
    }
    void Promise.all(Array.from({ length: Math.min(6, jobs.length) }, () => worker()));
    return () => { cancelled = true; };
  }, [sharedGallery, initData, tab]);

  useEffect(() => {
    if (!challengeId || submissionId || !initData || !API_BASE) return;
    fetch(API_BASE + "/api/v1/challenges/" + encodeURIComponent(challengeId), {
      headers: { "X-Telegram-Init-Data": initData },
    }).then(async (response) => {
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Could not load this challenge.");
      setChallenge(payload);
    }).catch((error: Error) => setChallengeMessage(error.message));
  }, [challengeId, submissionId, initData]);

  async function submitChallengeFiles(selectedFiles?: FileList | null) {
    if (!selectedFiles?.length || !challengeId) return;
    const originals = Array.from(selectedFiles);
    setChallengeBusy(true); setChallengeMessage("");
    try {
      const prepared: File[] = [];
      let originalBytes = 0;
      let preparedBytes = 0;
      setChallengeMessage("Compressing large photos and videos where your browser supports it…");
      for (const original of originals) {
        originalBytes += original.size;
        const imageOptimized = await optimizeImageUpload(original);
        const file = await optimizeVideoUpload(imageOptimized);
        if (file.size > 50 * 1024 * 1024) {
          throw new Error(file.name + " is larger than 50 MB. Please trim or compress this file before uploading.");
        }
        prepared.push(file);
        preparedBytes += file.size;
      }
      if (preparedBytes > 80 * 1024 * 1024) {
        throw new Error("The combined upload must be 80 MB or less. Try uploading fewer files at a time.");
      }
      const body = new FormData();
      prepared.forEach((file) => body.append("files", file));
      for (let index = 0; index < prepared.length; index += 1) {
        const thumbnail = await createMediaThumbnail(prepared[index]);
        if (thumbnail) body.append("thumbnail_files", thumbnail, "preview-" + index + ".webp");
      }
      setChallengeMessage("Uploading media securely to your private gallery…");
      const response = await fetch(API_BASE + "/api/v1/challenges/" + encodeURIComponent(challengeId) + "/submit", {
        method: "POST", headers: { "X-Telegram-Init-Data": initData }, body,
      });
      const payload = await response.json().catch(() => ({} as { detail?: string; message?: string; }));
      if (!response.ok) {
        const fallback = "Submission failed (HTTP " + response.status + "). Check the gallery before retrying in case Telegram stored the media.";
        throw new Error(payload.detail || fallback);
      }
      const saved = Math.max(0, originalBytes - preparedBytes);
      const optimizationNote = saved > 0
        ? " Media compression saved " + (saved / (1024 * 1024)).toFixed(1) + " MB."
        : "";
      setChallengeMessage((payload.message || "Your media was submitted.") + optimizationNote);
    } catch (error) {
      setChallengeMessage(error instanceof Error ? error.message : "Submission failed.");
    } finally { setChallengeBusy(false); }
  }
  async function reviewSubmission(item: Challenge, submission: Submission, action: "approve" | "revise") {
    const key = item.id + ":" + submission.id;
    setReviewBusy(key); setReviewMessage("");
    try {
      const response = await fetch(API_BASE + "/api/v1/gallery/" + encodeURIComponent(item.id) + "/submissions/" + encodeURIComponent(submission.id) + "/review", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Telegram-Init-Data": initData },
        body: JSON.stringify({ action }),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Review action failed.");
      setReviewMessage(action === "approve" ? "Submission approved." : "Revision requested.");
      await loadGallery();
      await loadChallenges();
    } catch (error) {
      setReviewMessage(error instanceof Error ? error.message : "Review action failed.");
    } finally { setReviewBusy(""); }
  }

  if (adminMode) {
    return <main className="miniapp admin-page">
      <header className="app-header">
        <div><a className="wordmark" href="/">OURWORLD</a><p>Administrator workspace</p></div>
        <span className="private-label">ADMIN ONLY</span>
      </header>
      <div className="section-heading"><div><p className="eyebrow">CONTROL CENTRE</p><h1>Admin dashboard</h1></div><div className="section-actions"><button className="secondary-button" disabled={previewBackfillBusy || !!adminBusy} onClick={() => void backfillGalleryPreviews()}>{previewBackfillBusy ? "Generating previews…" : "Generate older previews"}</button><button className="refresh-button" onClick={() => { void loadAdmin(); }}>↻ Refresh</button></div></div>
      {adminMessage && <p className="notice">{adminMessage}</p>}
      {!adminData && <p className="muted">{adminBusy === "loading" ? "Loading admin data…" : "Admin data unavailable."}</p>}
      {adminData && <>
        <section className="admin-panel">
          <p className="eyebrow">POINT BALANCES</p><h2>Manage both accounts</h2>
          <div className="admin-members">
            {adminData.members.map((member) => <div className="admin-member" key={member.user_id}><span>{member.user_id}</span><strong>{member.balance} points</strong></div>)}
          </div>
          <div className="admin-point-form">
            <label>Account<select value={pointUser} onChange={(event) => setPointUser(event.target.value)}>{adminData.members.map((member) => <option key={member.user_id} value={member.user_id}>{member.user_id}</option>)}</select></label>
            <label>Adjustment (+/- points)<input type="number" value={pointDelta} onChange={(event) => setPointDelta(event.target.value)} /></label>
            <label>Reason<input value={pointReason} onChange={(event) => setPointReason(event.target.value)} maxLength={90} /></label>
            <button className="primary-button" disabled={!pointUser || !Number.isInteger(Number(pointDelta)) || Number(pointDelta) === 0 || !!adminBusy} onClick={() => void adminAction("points", "/api/v1/admin/points", "POST", { user_id: pointUser, delta: Number(pointDelta), reason: pointReason })}>Apply points adjustment</button>
          </div>
        </section>
        <section className="admin-panel">
          <div className="section-heading compact"><div><p className="eyebrow">ALL RECORDS</p><h2>Challenges and submissions</h2></div><a className="secondary-button" href="/?view=gallery">Open combined gallery</a></div>
          {adminData.challenges.length === 0 && <p className="empty-state">No challenges exist.</p>}
          {adminData.challenges.map((item) => <article className="admin-challenge" key={item.id}>
            <div><strong>{item.title}</strong><p>{item.id} · {item.status} · {item.reward} points</p><small>Targets: {(item.targets || []).join(", ")}</small></div>
            <button className="danger-button" disabled={!!adminBusy} onClick={() => void adminAction("delete-challenge:" + item.id, "/api/v1/admin/challenges/" + encodeURIComponent(item.id), "DELETE")}>Delete challenge</button>
            {(item.submissions || []).map((submission) => <div className="admin-submission" key={submission.id}>
              <span>{submission.user_id} · {submission.status} · {submission.id}</span>
              <button className="danger-button small-danger" disabled={!!adminBusy} onClick={() => void adminAction("delete-submission:" + submission.id, "/api/v1/admin/challenges/" + encodeURIComponent(item.id) + "/submissions/" + encodeURIComponent(submission.id), "DELETE")}>Remove from gallery</button>
            </div>)}
          </article>)}
        </section>
        <section className="admin-panel">
          <p className="eyebrow">RECENT POINT ACTIVITY</p>
          {adminData.ledger.slice().reverse().map((entry, index) => <div className="admin-member" key={entry.at + index}><span>{entry.user_id} · {entry.reason}</span><strong>{entry.delta > 0 ? "+" : ""}{entry.delta}</strong></div>)}
        </section>
      </>}
      <footer className="app-footer">ADMIN ACTIONS ARE RESTRICTED BY SERVER-SIDE TELEGRAM ID CHECKS</footer>
    </main>;
  }

  if (challengeId && !submissionId) {
    return <main className="miniapp upload-page">
      <header className="app-header"><a className="wordmark" href="/">OURWORLD</a><span>CHALLENGE SUBMISSION</span></header>
      <section className="upload-card">
        <p className="eyebrow">YOUR CHALLENGE</p>
        <h1>{challenge?.title || "Submit media"}</h1>
        {challenge ? <><p className="challenge-prompt">{challenge.prompt}</p><p className="reward">Reward · {challenge.reward} points</p></> : <p>{challengeMessage || "Loading challenge…"}</p>}
        {challenge && <p className="muted small">Large photos and videos are compressed automatically when your browser supports it. Videos are resized to up to 720p/1280px and re-encoded at a lower bitrate. Files up to 50 MB each and 80 MB combined are supported; larger videos are stored in parts and reassembled in the gallery.</p>}
        {challenge && !challengeMessage && <div className="upload-actions">
          <label className="primary-button">{challengeBusy ? "Uploading…" : "Choose from gallery"}
            <input type="file" accept="image/*,video/*,audio/*" multiple disabled={challengeBusy || !initData} onChange={(event) => { void submitChallengeFiles(event.currentTarget.files); event.currentTarget.value = ""; }} />
          </label>
          <label className="secondary-button">{challengeBusy ? "Uploading…" : "Take a photo / video"}
            <input type="file" accept="image/*,video/*" capture="environment" disabled={challengeBusy || !initData} onChange={(event) => { void submitChallengeFiles(event.currentTarget.files); event.currentTarget.value = ""; }} />
          </label>
        </div>}
        {challengeMessage && <p className="notice">{challengeMessage}</p>}
        {!initData && <p className="notice">Open this screen inside Telegram to submit.</p>}
        <a className="text-link" href="/">Back to OurWorld</a>
      </section>
    </main>;
  }

  return <main className="miniapp">
    <header className="app-header">
      <div><a className="wordmark" href="/">OURWORLD</a><p>Two people · One shared space</p></div>
      <span className="private-label">PRIVATE GALLERY</span>
    </header>
    <nav className="tabs">
      <button className={tab === "challenges" ? "active" : ""} onClick={() => setTab("challenges")}>Challenges <span>{gallery.length}</span></button>
      <button className={tab === "gallery" ? "active" : ""} onClick={() => setTab("gallery")}>Shared gallery</button>
    </nav>
    {reviewMessage && <p className="notice global-notice">{reviewMessage}</p>}
    {!initData && <p className="notice">Open OurWorld from Telegram to access the shared space.</p>}
    {galleryMessage && <p className="notice">{galleryMessage}</p>}
    {tab === "challenges" && <section className="challenge-list">
      <div className="section-heading"><div><p className="eyebrow">YOUR SHARED WORLD</p><h1>Challenges</h1></div><button className="refresh-button" onClick={() => void loadChallenges()}>↻ Refresh</button></div>
      {loading && !gallery.length && <p className="muted">Loading challenges…</p>}
      {!loading && !gallery.length && <p className="empty-state">No challenges yet. New challenges will appear here.</p>}
      {gallery.map((item) => {
        const isTarget = item.targets.includes(userId);
        const ownPending = item.own_pending;
        const closed = ["completed", "declined", "withdrawn"].includes(item.status);
        return <article className="challenge-card" key={item.id}>
          <div className="card-top"><span className="kind">{item.kind || "Challenge"}</span><span className={"status status-" + item.status}>{niceStatus(item.status)}</span></div>
          <h2>{item.title}</h2><p className="challenge-prompt">{item.prompt}</p>
          <div className="card-meta"><span>{item.level || "Custom"}</span><span>{item.reward} points</span><span>{item.submission_count} submission(s)</span></div>
          {isTarget && !closed && !ownPending && <a className="primary-button submit-link" href={"?challenge_id=" + encodeURIComponent(item.id)}>Submit media</a>}
          {ownPending && <p className="muted small">Your submission is awaiting review.</p>}
          <button className="subtle-link" onClick={() => setTab("gallery")}>View submissions →</button>
        </article>;
      })}
    </section>}
    {tab === "gallery" && <section className="gallery-section">
      <div className="section-heading"><div><p className="eyebrow">VISIBLE TO BOTH PARTICIPANTS</p><h1>Shared gallery</h1></div><button className="refresh-button" onClick={() => void loadGallery()}>↻ Refresh</button></div>
      {loading && !sharedGallery.length && <p className="muted">Loading shared gallery…</p>}
      {!loading && !sharedGallery.length && <p className="empty-state">No shared challenges yet.</p>}
      {sharedGallery.map((item) => {
        const expanded = expandedGalleryId === item.id;
        const submissions = item.submissions || [];
        return <article className="gallery-challenge" key={item.id}>
          <div className="gallery-challenge-heading">
            <div><p className="eyebrow">{item.kind || "Challenge"} · {niceStatus(item.status)}</p><h2>{item.title}</h2>
              <p className="muted small">{item.submission_count || 0} submission(s)</p></div>
            <div className="gallery-preview-strip" aria-label="Recent submission thumbnails">
              {(item.gallery_previews || []).map((preview) => {
                const key = item.id + ":" + preview.id;
                const previewUrl = previewUrls[key];
                return <button className="gallery-preview-button" type="button" key={preview.id} disabled={galleryLoadingId === item.id}
                  onClick={() => void openGalleryPreview(item, preview)} aria-label="Open submission media directly">
                  {previewUrl ? <img src={previewUrl} alt="Submission thumbnail" loading="lazy" /> : <span className="gallery-preview-placeholder" />}
                </button>;
              })}
              {!(item.gallery_previews || []).length && <span className="gallery-no-preview">No previews yet</span>}
              {galleryLoadingId === item.id && <span className="gallery-no-preview">Loading…</span>}
            </div>
          </div>
          {expanded && <>
            {!submissions.length && <p className="empty-state">No submissions for this challenge yet.</p>}
            {submissions.map((submission) => {
              const expectedReviewer = item.reviewers?.[submission.user_id] || item.reviewer_id || "";
              const canReview = expectedReviewer === userId && submission.status === "awaiting_review";
              const focused = item.id === challengeId && submission.id === submissionId;
              return <article className={"submission-card " + (focused ? "focused" : "")} key={item.id + submission.id}>
                <div className="submission-heading"><div><p className="eyebrow">{item.title}</p><h2>{submission.user_id === userId ? "Your submission" : "Partner submission"}</h2></div><span className={"status status-" + submission.status}>{niceStatus(submission.status)}</span></div>
                <div className="media-grid">
                  {submission.media.map((media) => {
                    const key = mediaKey(item.id, submission.id, media.index);
                    const url = mediaUrls[key];
                    const thumbnailUrl = thumbnailUrls[key];
                    const isVideo = media.media_type === "video" || media.media_type === "video_note";
                    return <div className="media-tile" key={media.index}>
                      {!url ? <button className={thumbnailUrl ? "media-thumb" : "media-load-button"} type="button" disabled={mediaLoadingKey === key} onClick={() => void loadMedia(item, submission, media)}>
                        {thumbnailUrl ? <img src={thumbnailUrl} alt={media.filename || "Media thumbnail"} /> : <span className="media-load-icon">{isVideo ? "▶" : media.media_type === "photo" ? "▧" : "↓"}</span>}
                        {isVideo && <span className="media-play-overlay">▶</span>}
                        {mediaLoadingKey === key && <span className="media-loading-overlay" role="status"><span className="loading-spinner" />Loading…</span>}
                        {!thumbnailUrl && mediaLoadingKey !== key && <span>{isVideo ? "Play video" : media.media_type === "photo" ? "View photo" : "Open file"}</span>}
                        {!thumbnailUrl && <small>{media.filename || media.media_type}</small>}
                      </button> :
                        media.media_type === "photo" ? <a href={url} target="_blank" rel="noreferrer"><img src={url} alt={media.filename || "Challenge submission"} /></a> :
                        isVideo ? <VideoMedia src={url} filename={media.filename || "Submitted video"} /> :
                        media.media_type === "voice" || media.media_type === "audio" ? <audio src={url} controls /> :
                        <a className="file-link" href={url} target="_blank" rel="noreferrer">{media.filename || "Open submitted file"}</a>}
                    </div>;
                  })}
                </div>
                <div className="submission-footer"><span>{submission.submitted_at ? new Date(submission.submitted_at).toLocaleString() : "Submission"}</span>
                  {canReview && <div className="review-actions">
                    <button className="primary-button" disabled={reviewBusy === item.id + ":" + submission.id} onClick={() => void reviewSubmission(item, submission, "approve")}>{reviewBusy === item.id + ":" + submission.id ? "Saving…" : "Approve"}</button>
                    <button className="secondary-button" disabled={reviewBusy === item.id + ":" + submission.id} onClick={() => void reviewSubmission(item, submission, "revise")}>Request revision</button>
                  </div>}
                </div>
              </article>;
            })}
          </>}
        </article>;
      })}
    </section>}
    <footer className="app-footer">OURWORLD · SHARED BETWEEN TWO INVITED ACCOUNTS</footer>
  </main>;
}
