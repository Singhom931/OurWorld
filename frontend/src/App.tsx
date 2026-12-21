import { useEffect, useState } from "react";

const API_BASE = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/$/, "");
type MediaRef = { index: number; media_type: string; filename: string };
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
};
type GalleryPayload = { challenges: Challenge[] };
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

export default function App() {
  const params = new URLSearchParams(window.location.search);
  const challengeId = params.get("challenge_id") || "";
  const submissionId = params.get("submission_id") || "";
  const initData = window.Telegram?.WebApp?.initData || "";
  const userId = currentTelegramUserId(initData);
  const [tab, setTab] = useState<"challenges" | "gallery">(submissionId ? "gallery" : "challenges");
  const [gallery, setGallery] = useState<Challenge[]>([]);
  const [galleryMessage, setGalleryMessage] = useState("");
  const [loading, setLoading] = useState(false);
  const [mediaUrls, setMediaUrls] = useState<MediaUrls>({});
  const [challenge, setChallenge] = useState<Pick<Challenge, "id" | "title" | "prompt" | "reward" | "level" | "status"> | null>(null);
  const [challengeMessage, setChallengeMessage] = useState("");
  const [challengeBusy, setChallengeBusy] = useState(false);
  const [reviewBusy, setReviewBusy] = useState("");
  const [reviewMessage, setReviewMessage] = useState("");

  async function loadGallery() {
    if (!initData || !API_BASE) return;
    setLoading(true);
    try {
      const response = await fetch(API_BASE + "/api/v1/gallery", { headers: { "X-Telegram-Init-Data": initData } });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Could not load the shared gallery.");
      setGallery((payload as GalleryPayload).challenges || []);
      setGalleryMessage("");
    } catch (error) {
      setGalleryMessage(error instanceof Error ? error.message : "Could not load gallery.");
    } finally { setLoading(false); }
  }

  useEffect(() => {
    window.Telegram?.WebApp?.ready();
    window.Telegram?.WebApp?.expand?.();
    void loadGallery();
  }, [initData]);

  useEffect(() => {
    if (!initData || !API_BASE || !gallery.length) return;
    let cancelled = false;
    const created: string[] = [];
    const jobs = gallery.flatMap((item) => item.submissions.flatMap((submission) =>
      submission.media.map((media) => {
        const key = mediaKey(item.id, submission.id, media.index);
        const url = API_BASE + "/api/v1/gallery/" + encodeURIComponent(item.id) + "/submissions/" + encodeURIComponent(submission.id) + "/media/" + media.index;
        return fetch(url, { headers: { "X-Telegram-Init-Data": initData } })
          .then(async (response) => {
            if (!response.ok) return [key, ""] as const;
            const objectUrl = URL.createObjectURL(await response.blob());
            created.push(objectUrl);
            return [key, objectUrl] as const;
          })
          .catch(() => [key, ""] as const);
      })
    ));
    Promise.all(jobs).then((entries) => {
      if (!cancelled) setMediaUrls(Object.fromEntries(entries.filter((entry) => entry[1])));
    });
    return () => { cancelled = true; created.forEach((url) => URL.revokeObjectURL(url)); };
  }, [gallery, initData]);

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
    setChallengeBusy(true); setChallengeMessage("");
    try {
      const body = new FormData();
      Array.from(selectedFiles).forEach((file) => body.append("files", file));
      const response = await fetch(API_BASE + "/api/v1/challenges/" + encodeURIComponent(challengeId) + "/submit", {
        method: "POST", headers: { "X-Telegram-Init-Data": initData }, body,
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Submission failed.");
      setChallengeMessage(payload.message || "Your media was submitted.");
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
    } catch (error) {
      setReviewMessage(error instanceof Error ? error.message : "Review action failed.");
    } finally { setReviewBusy(""); }
  }

  if (challengeId && !submissionId) {
    return <main className="miniapp upload-page">
      <header className="app-header"><a className="wordmark" href="/">OURWORLD</a><span>CHALLENGE SUBMISSION</span></header>
      <section className="upload-card">
        <p className="eyebrow">YOUR CHALLENGE</p>
        <h1>{challenge?.title || "Submit media"}</h1>
        {challenge ? <><p className="challenge-prompt">{challenge.prompt}</p><p className="reward">Reward · {challenge.reward} points</p></> : <p>{challengeMessage || "Loading challenge…"}</p>}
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
      <div className="section-heading"><div><p className="eyebrow">YOUR SHARED WORLD</p><h1>Challenges</h1></div><button className="refresh-button" onClick={() => void loadGallery()}>↻ Refresh</button></div>
      {loading && !gallery.length && <p className="muted">Loading challenges…</p>}
      {!loading && !gallery.length && <p className="empty-state">No challenges yet. New challenges will appear here.</p>}
      {gallery.map((item) => {
        const isTarget = item.targets.includes(userId);
        const ownPending = item.submissions.some((s) => s.user_id === userId && s.status === "awaiting_review");
        const closed = ["completed", "declined", "withdrawn"].includes(item.status);
        return <article className="challenge-card" key={item.id}>
          <div className="card-top"><span className="kind">{item.kind || "Challenge"}</span><span className={"status status-" + item.status}>{niceStatus(item.status)}</span></div>
          <h2>{item.title}</h2><p className="challenge-prompt">{item.prompt}</p>
          <div className="card-meta"><span>{item.level || "Custom"}</span><span>{item.reward} points</span><span>{item.submissions.length} submission(s)</span></div>
          {isTarget && !closed && !ownPending && <a className="primary-button submit-link" href={"?challenge_id=" + encodeURIComponent(item.id)}>Submit media</a>}
          {ownPending && <p className="muted small">Your submission is awaiting review.</p>}
          <button className="subtle-link" onClick={() => setTab("gallery")}>View submissions →</button>
        </article>;
      })}
    </section>}
    {tab === "gallery" && <section className="gallery-section">
      <div className="section-heading"><div><p className="eyebrow">VISIBLE TO BOTH PARTICIPANTS</p><h1>Shared gallery</h1></div><button className="refresh-button" onClick={() => void loadGallery()}>↻ Refresh</button></div>
      {gallery.flatMap((item) => item.submissions.map((submission) => ({ item, submission }))).length === 0 && <p className="empty-state">Submissions will appear here after they're uploaded.</p>}
      {gallery.flatMap((item) => item.submissions.map((submission) => ({ item, submission }))).map(({ item, submission }) => {
        const expectedReviewer = item.reviewers?.[submission.user_id] || item.reviewer_id || "";
        const canReview = expectedReviewer === userId && submission.status === "awaiting_review";
        const focused = item.id === challengeId && submission.id === submissionId;
        return <article className={"submission-card " + (focused ? "focused" : "")} key={item.id + submission.id}>
          <div className="submission-heading"><div><p className="eyebrow">{item.title}</p><h2>{submission.user_id === userId ? "Your submission" : "Partner submission"}</h2></div><span className={"status status-" + submission.status}>{niceStatus(submission.status)}</span></div>
          <div className="media-grid">
            {submission.media.map((media) => {
              const url = mediaUrls[mediaKey(item.id, submission.id, media.index)];
              return <div className="media-tile" key={media.index}>
                {!url ? <span className="muted">Loading media…</span> :
                  media.media_type === "photo" ? <a href={url} target="_blank" rel="noreferrer"><img src={url} alt={media.filename || "Challenge submission"} /></a> :
                  media.media_type === "video" || media.media_type === "video_note" ? <video src={url} controls playsInline /> :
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
    </section>}
    <footer className="app-footer">OURWORLD · SHARED BETWEEN TWO INVITED ACCOUNTS</footer>
  </main>;
}
