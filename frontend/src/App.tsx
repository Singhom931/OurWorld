import { useEffect, useState } from "react";

type AppKey = "files" | "gallery" | "messages" | "vault" | "challenges" | "settings";
const API_BASE = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/$/, "");
const apps: { key: AppKey; label: string; icon: string; detail: string }[] = [
  { key: "files", label: "Files", icon: "▤", detail: "Shared files are stored in the private OurWorld Telegram storage channel." },
  { key: "gallery", label: "Gallery", icon: "▧", detail: "A shared space for photos, videos and albums." },
  { key: "messages", label: "Messages", icon: "✉", detail: "Private conversations and shared activity." },
  { key: "vault", label: "Secret Vault", icon: "◈", detail: "Encrypted, permission-controlled private storage. Vault encryption is not enabled yet." },
  { key: "challenges", label: "Challenges", icon: "✦", detail: "Voluntary quests, points and rewards. Participation is always optional." },
  { key: "settings", label: "Settings", icon: "⚙", detail: "Your world, appearance and privacy controls." },
];

type StoredFile = { id: string; name: string; size: number; created_at?: string };
type ChallengeInfo = { id: string; title: string; prompt: string; reward: number; level?: string; status: string };
export default function App() {
  const [active, setActive] = useState<AppKey | null>(null);
  const challengeId = new URLSearchParams(window.location.search).get("challenge_id") || "";
  const [challenge, setChallenge] = useState<ChallengeInfo | null>(null);
  const [challengeMessage, setChallengeMessage] = useState("");
  const [challengeBusy, setChallengeBusy] = useState(false);
  const [clock, setClock] = useState(() => new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }));
  const [apiStatus, setApiStatus] = useState<"checking" | "online" | "offline">("checking");
  const [files, setFiles] = useState<StoredFile[]>([]);
  const [fileMessage, setFileMessage] = useState("");
  const [fileBusy, setFileBusy] = useState(false);
  const initData = window.Telegram?.WebApp?.initData || "";
  useEffect(() => {
    const timer = window.setInterval(() => setClock(new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })), 30000);
    let mounted = true;
    if (!API_BASE) setApiStatus("offline");
    else fetch(API_BASE + "/health").then((r) => { if (mounted) setApiStatus(r.ok ? "online" : "offline"); }).catch(() => { if (mounted) setApiStatus("offline"); });
    window.Telegram?.WebApp?.ready();
    return () => { mounted = false; window.clearInterval(timer); };
  }, []);
  useEffect(() => {
    if (active !== "files" || !initData || !API_BASE) return;
    fetch(API_BASE + "/api/v1/files", { headers: { "X-Telegram-Init-Data": initData } })
      .then(async (r) => { if (!r.ok) throw new Error((await r.json()).detail || "Could not load files."); return r.json(); })
      .then((data) => { setFiles(data.files || []); setFileMessage(""); })
      .catch((error: Error) => setFileMessage(error.message));
  }, [active, initData]);
  async function uploadSelected(file?: File) {
    if (!file) return;
    setFileBusy(true); setFileMessage("");
    try {
      const body = new FormData(); body.append("file", file);
      const response = await fetch(API_BASE + "/api/v1/files", { method: "POST", headers: { "X-Telegram-Init-Data": initData }, body });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Upload failed.");
      setFiles((current) => [...current, payload]); setFileMessage("Uploaded to your private Telegram storage channel.");
    } catch (error) { setFileMessage(error instanceof Error ? error.message : "Upload failed."); }
    finally { setFileBusy(false); }
  }
  useEffect(() => {
    if (!challengeId || !initData || !API_BASE) return;
    fetch(API_BASE + "/api/v1/challenges/" + encodeURIComponent(challengeId), {
      headers: { "X-Telegram-Init-Data": initData },
    }).then(async (response) => {
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Could not load this challenge.");
      setChallenge(payload);
    }).catch((error: Error) => setChallengeMessage(error.message));
  }, [challengeId, initData]);

  async function submitChallengeFiles(selectedFiles?: FileList | null) {
    if (!selectedFiles?.length || !challengeId) return;
    const files = Array.from(selectedFiles);
    setChallengeBusy(true); setChallengeMessage("");
    try {
      const body = new FormData();
      files.forEach((file) => body.append("files", file));
      const response = await fetch(API_BASE + "/api/v1/challenges/" + encodeURIComponent(challengeId) + "/submit", {
        method: "POST", headers: { "X-Telegram-Init-Data": initData }, body,
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Submission failed.");
      setChallengeMessage(payload.message || "Your media was submitted.");
    } catch (error) {
      setChallengeMessage(error instanceof Error ? error.message : "Submission failed.");
    } finally {
      setChallengeBusy(false);
    }
  }

  async function downloadFile(file: StoredFile) {
    try {
      const response = await fetch(API_BASE + "/api/v1/files/" + file.id + "/download", { headers: { "X-Telegram-Init-Data": initData } });
      if (!response.ok) throw new Error("Download failed.");
      const blob = await response.blob(); const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a"); anchor.href = url; anchor.download = file.name; anchor.click(); URL.revokeObjectURL(url);
    } catch (error) { setFileMessage(error instanceof Error ? error.message : "Download failed."); }
  }
  const selected = apps.find((app) => app.key === active);
  if (challengeId) {
    return <main className="desktop challenge-upload-screen">
      <header className="topbar"><div className="brand"><span className="brand-mark">O</span> OURWORLD <span className="os-label">CHALLENGE SUBMISSION</span></div></header>
      <section className="challenge-upload-card">
        <p className="eyebrow">OURWORLD CHALLENGE</p>
        <h1>{challenge?.title || "Submit your media"}</h1>
        {challenge ? <><p className="challenge-prompt">{challenge.prompt}</p><p className="challenge-reward">Reward · {challenge.reward} points</p></> : !challengeMessage ? <p>Loading challenge…</p> : null}
        {challenge && !challengeMessage.startsWith("Submission saved") && !challengeMessage.includes("sent to your partner") && <div className="challenge-upload-actions">
          <label className="upload-button">{challengeBusy ? "Uploading…" : "▧ Choose from gallery"}
            <input type="file" accept="image/*,video/*,audio/*" multiple disabled={challengeBusy || !initData} onChange={(event) => { void submitChallengeFiles(event.currentTarget.files); event.currentTarget.value = ""; }} />
          </label>
          <label className="upload-button camera-button">{challengeBusy ? "Uploading…" : "◎ Take a photo / video"}
            <input type="file" accept="image/*,video/*" capture="environment" disabled={challengeBusy || !initData} onChange={(event) => { void submitChallengeFiles(event.currentTarget.files); event.currentTarget.value = ""; }} />
          </label>
          <p className="upload-hint">Choose an existing photo or video, or use your device camera. You can select multiple files from your gallery in one submission; camera capture is one at a time.</p>
        </div>}
        {challengeMessage && <p className="file-message">{challengeMessage}</p>}
        {challengeMessage.startsWith("Submission saved") || challengeMessage.includes("sent to your partner") ? <button className="upload-button" onClick={() => window.Telegram?.WebApp?.close?.()}>Done</button> : null}
        {!initData && <p className="file-message">Open this screen inside Telegram to submit.</p>}
      </section>
    </main>;
  }
  return <main className="desktop">
    <header className="topbar"><div className="brand"><span className="brand-mark">O</span> OURWORLD <span className="os-label">PRIVATE OS</span></div><div className="top-status"><span className={"online-dot " + (apiStatus !== "online" ? "status-muted" : "")} /> {apiStatus === "online" ? "API CONNECTED" : apiStatus === "checking" ? "CONNECTING" : "API OFFLINE"} <span>{clock}</span></div></header>
    <section className="welcome"><p className="eyebrow">YOUR SHARED DIGITAL SPACE</p><h1>A world of <em>your own.</em></h1><p className="subheading">A private place for the two of you to create, collect and explore.</p></section>
    <section className="app-grid" aria-label="OurWorld applications">{apps.map((app) => <button className="app-icon" key={app.key} onClick={() => setActive(app.key)}><span className={"app-glyph glyph-" + app.key}>{app.icon}</span><span>{app.label}</span></button>)}</section>
    {selected && <section className="window" role="dialog" aria-label={selected.label}><div className="window-bar"><span>{selected.icon} &nbsp; {selected.label}</span><button className="close-button" onClick={() => setActive(null)} aria-label="Close window">×</button></div><div className="window-content"><p className="eyebrow">OURWORLD APPLICATION</p><h2>{selected.label}</h2><p>{selected.detail}</p>
      {selected.key === "files" ? <div className="file-panel">{!initData && <p>Open OurWorld from Telegram to authenticate and access shared files.</p>}<label className="upload-button">{fileBusy ? "Uploading…" : "＋ Upload a file"}<input type="file" disabled={!initData || fileBusy} onChange={(event) => { void uploadSelected(event.target.files?.[0]); event.currentTarget.value = ""; }} /></label>{fileMessage && <p className="file-message">{fileMessage}</p>}<div className="file-list">{files.map((file) => <button className="file-row" key={file.id} onClick={() => void downloadFile(file)}><span>▤ {file.name}</span><small>{(file.size / 1024 / 1024).toFixed(2)} MB · Download</small></button>)}</div></div> : <span className="coming-soon">FOUNDATION BUILD · FEATURES ROLLING OUT</span>}
    </div></section>}
    <nav className="dock" aria-label="Application dock">{apps.slice(0, 5).map((app) => <button key={app.key} title={app.label} onClick={() => setActive(app.key)}>{app.icon}</button>)}</nav>
    <footer>OURWORLD · BUILT FOR TWO <span>PRIVATE BY DESIGN</span></footer>
  </main>;
}
