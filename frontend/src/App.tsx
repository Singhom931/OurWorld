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
export default function App() {
  const [active, setActive] = useState<AppKey | null>(null);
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
  async function downloadFile(file: StoredFile) {
    try {
      const response = await fetch(API_BASE + "/api/v1/files/" + file.id + "/download", { headers: { "X-Telegram-Init-Data": initData } });
      if (!response.ok) throw new Error("Download failed.");
      const blob = await response.blob(); const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a"); anchor.href = url; anchor.download = file.name; anchor.click(); URL.revokeObjectURL(url);
    } catch (error) { setFileMessage(error instanceof Error ? error.message : "Download failed."); }
  }
  const selected = apps.find((app) => app.key === active);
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
