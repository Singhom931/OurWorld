import { useState } from "react";

type AppKey = "files" | "gallery" | "messages" | "vault" | "challenges" | "settings";
const apps: { key: AppKey; label: string; icon: string; detail: string }[] = [
  { key: "files", label: "Files", icon: "▤", detail: "Shared folders and documents will live here." },
  { key: "gallery", label: "Gallery", icon: "▧", detail: "A shared space for photos, videos and albums." },
  { key: "messages", label: "Messages", icon: "✉", detail: "Private conversations and shared activity." },
  { key: "vault", label: "Secret Vault", icon: "◈", detail: "Encrypted, permission-controlled private storage." },
  { key: "challenges", label: "Challenges", icon: "✦", detail: "Voluntary quests, points and rewards." },
  { key: "settings", label: "Settings", icon: "⚙", detail: "Your world, appearance and privacy controls." },
];

export default function App() {
  const [active, setActive] = useState<AppKey | null>(null);
  const [clock] = useState(() => new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }));
  const selected = apps.find((app) => app.key === active);
  return <main className="desktop">
    <header className="topbar"><div className="brand"><span className="brand-mark">O</span> OURWORLD <span className="os-label">PRIVATE OS</span></div><div className="top-status"><span className="online-dot" /> PRIVATE SPACE <span>{clock}</span></div></header>
    <section className="welcome"><p className="eyebrow">YOUR SHARED DIGITAL SPACE</p><h1>A world of <em>your own.</em></h1><p className="subheading">A private place for the two of you to create, collect and explore.</p></section>
    <section className="app-grid" aria-label="OurWorld applications">{apps.map((app) => <button className="app-icon" key={app.key} onClick={() => setActive(app.key)}><span className={`app-glyph glyph-${app.key}`}>{app.icon}</span><span>{app.label}</span></button>)}</section>
    {selected && <section className="window" role="dialog" aria-label={selected.label}><div className="window-bar"><span>{selected.icon} &nbsp; {selected.label}</span><button className="close-button" onClick={() => setActive(null)} aria-label="Close window">×</button></div><div className="window-content"><p className="eyebrow">OURWORLD APPLICATION</p><h2>{selected.label}</h2><p>{selected.detail}</p><span className="coming-soon">FOUNDATION BUILD · MORE FEATURES COMING</span></div></section>}
    <nav className="dock" aria-label="Application dock">{apps.slice(0, 5).map((app) => <button key={app.key} title={app.label} onClick={() => setActive(app.key)}>{app.icon}</button>)}</nav>
    <footer>OURWORLD · BUILT FOR TWO <span>PRIVATE BY DESIGN</span></footer>
  </main>;
}
