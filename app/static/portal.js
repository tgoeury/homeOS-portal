// HomeOS — portal.js
// Rendu des cartes à partir des instantanés poussés par /api/events (SSE).
// Tout le texte venant des services passe par textContent : aucune fiche ne
// peut injecter de HTML dans la page.
"use strict";

const STATUS = {
  online:   { label: "En ligne",   order: 0 },
  degraded: { label: "Dégradé",    order: 1 },
  offline:  { label: "Hors ligne", order: 2 },
  stopped:  { label: "Arrêté",     order: 3 },
  unknown:  { label: "Inconnu",    order: 4 },
};

const CATEGORIES = {
  dashboard: "Tableaux de bord",
  data:      "Données",
  security:  "Sécurité",
  finance:   "Finances",
  perso:     "Personnel",
  system:    "Système",
  ai:        "Intelligence",
};

const ICONS = {
  gauge: "◉", chart: "▤", database: "⛁", sync: "⇄", wallet: "¤",
  shield: "⛨", bot: "◎", tasks: "☰", home: "⌂", server: "▦",
};

let last = null;

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text;
  return e;
}

// Lien vers le service. Sur la même machine que le portail, on réutilise le
// hostname tapé dans le navigateur (le LAN joint le RPi par plusieurs IP),
// comme le font les boutons de topbar des dashboards.
function linkFor(info, hostLabel) {
  if (info.url) return info.url;
  if (info.port && (!info.host || info.host === hostLabel)) {
    return `${location.protocol}//${location.hostname}:${info.port}/`;
  }
  return null;
}

function ago(ts) {
  if (!ts) return "";
  const s = Math.max(0, Math.round(Date.now() / 1000 - ts));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}`;
  return `${Math.floor(s / 86400)} j`;
}

function statusDetail(svc) {
  if (svc.status === "degraded" && svc.health) {
    return svc.health.detail ? `/health : ${svc.health.detail}` : "/health en échec";
  }
  if (svc.status === "offline" && svc.last_online) {
    return `vu en ligne il y a ${ago(svc.last_online)}`;
  }
  return "";
}

function renderCard(svc, hostLabel) {
  const info = svc.info;
  const href = ["online", "degraded"].includes(svc.status) ? linkFor(info, hostLabel) : null;
  const card = el(href ? "a" : "div", `card card--${svc.status}`);
  if (href) {
    card.href = href;
    // Nouvel onglet : le portail reste ouvert en page d'accueil. noopener
    // empêche le service ouvert d'agir sur cet onglet via window.opener.
    card.target = "_blank";
    card.rel = "noopener noreferrer";
    card.title = `Ouvrir ${info.name} dans un nouvel onglet`;
  }
  card.dataset.id = svc.id;

  const head = el("div", "card__head");
  head.append(el("div", "card__icon", ICONS[info.icon] || "◆"));
  const title = el("div", "card__title");
  title.append(el("div", "card__name", info.name));
  if (info.description) title.append(el("div", "card__desc", info.description));
  head.append(title);
  if (href) head.append(el("span", "card__go", "▸"));
  card.append(head);

  const st = el("div", "card__status");
  st.append(el("span", "dot"));
  const since = svc.state_since ? ` · ${ago(svc.state_since)}` : "";
  st.append(el("span", null, STATUS[svc.status].label + since));
  card.append(st);

  const detail = statusDetail(svc);
  if (detail) card.append(el("div", "card__detail", detail));

  if (svc.status === "offline" || svc.status === "stopped" || svc.status === "unknown") {
    const btn = el("button", "card__forget", "Oublier");
    btn.type = "button";
    btn.title = "Retirer ce service du portail (service désinstallé ou désactivé)";
    btn.addEventListener("click", (ev) => { ev.preventDefault(); forget(svc.id, info.name); });
    card.append(btn);
  }

  const meta = el("div", "card__meta");
  const where = info.port ? `${info.host || ""}:${info.port}`
    : [info.host, info.url ? "" : "arrière-plan"].filter(Boolean).join(" · ");
  meta.append(el("span", null, where));
  const right = [];
  if (svc.health && svc.health.latency_ms != null) right.push(`${svc.health.latency_ms} ms`);
  if (info.version) right.push(`v${info.version}`);
  meta.append(el("span", null, right.join(" · ")));
  card.append(meta);
  return card;
}

function render(snap) {
  last = snap;
  const services = snap.services;

  document.getElementById("broker-banner").hidden = snap.broker_connected;
  const badge = document.getElementById("broker-badge");
  badge.querySelector(".dot").style.background = snap.broker_connected ? "var(--green)" : "var(--red)";
  badge.style.color = snap.broker_connected ? "var(--text)" : "var(--red)";
  document.getElementById("version").textContent = `HOMEOS PORTAL v${snap.version}`;

  // Résumé
  const counts = {};
  for (const s of services) counts[s.status] = (counts[s.status] || 0) + 1;
  const summary = document.getElementById("summary");
  summary.replaceChildren();
  const accents = { online: "var(--green)", degraded: "var(--yellow)", offline: "var(--red)", stopped: "var(--text-dim)" };
  for (const key of ["online", "degraded", "offline", "stopped"]) {
    if (!counts[key] && key !== "online") continue;
    const stat = el("div", "stat");
    stat.style.setProperty("--accent", accents[key]);
    stat.append(el("div", "stat__value", String(counts[key] || 0)));
    stat.append(el("div", "stat__label", STATUS[key].label));
    summary.append(stat);
  }

  // Groupes par catégorie (le serveur trie déjà par catégorie puis order).
  const groups = new Map();
  for (const s of services) {
    const cat = s.info.category || "autres";
    if (!groups.has(cat)) groups.set(cat, []);
    groups.get(cat).push(s);
  }
  const root = document.getElementById("groups");
  root.replaceChildren();
  for (const [cat, list] of groups) {
    const section = el("section", "group");
    section.append(el("h2", "group__title", CATEGORIES[cat] || cat));
    const grid = el("div", "grid");
    for (const s of list) grid.append(renderCard(s, snap.host_label));
    section.append(grid);
    root.append(section);
  }
  document.getElementById("empty").hidden = services.length > 0;
}

async function forget(id, name) {
  if (!confirm(`Retirer « ${name} » du portail ?\nIl réapparaîtra s'il s'annonce de nouveau.`)) return;
  const resp = await fetch(`/api/services/${encodeURIComponent(id)}`, { method: "DELETE" });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({}));
    alert(`Échec : ${body.detail || resp.status}`);
  }
}

function connect() {
  const conn = document.getElementById("conn");
  const es = new EventSource("/api/events");
  es.addEventListener("snapshot", (ev) => {
    conn.textContent = "● LIVE";
    conn.style.color = "var(--green)";
    render(JSON.parse(ev.data));
  });
  es.onerror = () => {
    conn.textContent = "○ PORTAIL INJOIGNABLE — reconnexion…";
    conn.style.color = "var(--red)";
  };
}

function tick() {
  const now = new Date();
  document.getElementById("clock-time").textContent = now.toLocaleTimeString("fr-FR", { hour12: false });
  document.getElementById("clock-date").textContent =
    now.toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long" });
}

tick();
setInterval(tick, 1000);
// Rafraîchit les durées (« depuis 3 min ») sans attendre un nouvel instantané.
setInterval(() => { if (last) render(last); }, 30000);
connect();
