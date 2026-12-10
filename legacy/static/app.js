"use strict";
const $ = (s) => document.querySelector(s);
const MK = {
  totals: { label: "Over/Under", lineOc: "O", cols: [["O", "Over"], ["U", "Under"]] },
  h2h: { label: "1X2", lineOc: null, cols: [["1", "1"], ["X", "X"], ["2", "2"]] },
  spreads: { label: "Handicap", lineOc: "H", cols: [["H", "Dom."], ["A", "Ext."]] },
};
const COLORS = { O: "var(--c1)", U: "var(--c2)", 1: "var(--c1)", X: "var(--cX)", 2: "var(--c2)", H: "var(--c1)", A: "var(--c2)" };
let state = null;
const open = new Set();
let leagueList = null;

const hhmm = (ts) => ts ? new Date(ts * 1000).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" }) : "—";
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmtPt = (mk, p) => p == null ? "" : mk === "spreads" ? (p > 0 ? "+" : "") + p : String(p);
const nowS = () => Date.now() / 1000;

async function api(path, body) {
  const r = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {});
  return r.json();
}

async function load() {
  state = await api("/api/state");
  renderStatus(state.status);
  render();
  renderAlerts();
}

function render() {
  renderBoard();
  renderLater();
}

function renderStatus(s) {
  const p = [];
  p.push(`<span><i class="dot ${s.polling ? "busy" : ""}"></i>${s.demo ? "<b>Mode démo</b>" : "The Odds API"}</span>`);
  p.push(`<span>Dernier relevé : <b>${hhmm(s.last_poll)}</b></span>`);
  p.push(`<span>Prochain : <b>${s.next_poll ? hhmm(s.next_poll) : "aucun match dans la fenêtre"}</b></span>`);
  if (s.remaining != null) p.push(`<span>Crédits restants : <b>${Math.round(s.remaining)}</b></span>`);
  if (s.error) p.push(`<span class="err">⚠ ${esc(s.error)}</span>`);
  const le = Object.entries(s.league_errors || {});
  if (le.length) p.push(`<span class="err" title="${esc(le.map(([k, v]) => k + " : " + v).join("\n"))}">⚠ ${le.length} championnat(s) en erreur</span>`);
  $("#status").innerHTML = p.join("");
}

function countdown(ts) {
  const m = Math.round((ts - nowS()) / 60);
  if (m <= 0) return `<span class="cd live">● commencé</span>`;
  return `<span class="cd ${m <= 15 ? "soon" : ""}">dans ${m} min</span><span class="league-tag">${hhmm(ts)}</span>`;
}

function priceCell(f, best, oc) {
  const d = f?.[oc], b = best?.[oc];
  if (!d) return b ? `<span class="muted">—</span><span class="mx">max <b>${b.price.toFixed(2)}</b> · ${esc(b.bookmaker)}</span>` : `<span class="muted">—</span>`;
  let cls = "odd", arrow = "";
  if (d.prev != null && d.prev_point === d.point && d.prev !== d.price) {
    cls += d.price > d.prev ? " up" : " down";
    arrow = d.price > d.prev ? " ▲" : " ▼";
  }
  let extra = "";
  if (b && b.price > d.price + 1e-9) extra = `<span class="mx">max <b>${b.price.toFixed(2)}</b> · ${esc(b.bookmaker)}</span>`;
  else if (b) cls += " isbest";
  const tip = d.prev != null && d.prev_point === d.point ? ` title="précédente : ${d.prev.toFixed(2)}"` : "";
  return `<span class="${cls}"${tip}>${d.price.toFixed(2)}${arrow}</span>${extra}`;
}

function lineCell(mk, f) {
  const oc = MK[mk].lineOc, d = f?.[oc];
  if (!d || d.point == null) return `<span class="muted">—</span>`;
  const moved = d.prev_point != null && d.prev_point !== d.point;
  return `<span class="line ${moved ? "moved" : ""}" ${moved ? `title="ligne précédente : ${fmtPt(mk, d.prev_point)}"` : ""}>${moved ? "⇄ " : ""}${fmtPt(mk, d.point)}</span>`;
}

function renderBoard() {
  const mks = state.markets;
  $("#win-label").textContent = `· coup d'envoi dans les ${state.config.window_minutes} min, cotes ${state.focus_title} relevées toutes les ${state.status.demo ? "8 s (démo)" : state.config.poll_minutes + " min"}`;
  const banner = $("#banner");
  if (state.missing_focus.length) {
    banner.hidden = false;
    banner.textContent = `${state.focus_title} absent des données reçues pour : ${state.missing_focus.join(", ")}. Seule la meilleure cote du marché y est affichée.`;
  } else banner.hidden = true;

  const evs = state.window;
  if (!evs.length) {
    $("#board").innerHTML = `<div class="card empty">Aucun match des championnats suivis ne commence dans les ${state.config.window_minutes} prochaines minutes.<br>Aucun crédit n'est consommé tant que c'est le cas.</div>`;
    return;
  }
  let head1 = `<th></th><th></th>`, head2 = `<th>Coup d'envoi</th><th style="text-align:left">Match</th>`;
  for (const mk of mks) {
    const m = MK[mk];
    const n = m.cols.length + (m.lineOc ? 1 : 0);
    head1 += `<th class="grp" colspan="${n}">${m.label} · ${esc(state.focus_title)}</th>`;
    head2 += (m.lineOc ? `<th class="grp">Ligne</th>` : "") + m.cols.map(([, l], i) => `<th class="${!m.lineOc && i === 0 ? "grp" : ""}">${l}</th>`).join("");
  }
  const ncol = 2 + mks.reduce((a, mk) => a + MK[mk].cols.length + (MK[mk].lineOc ? 1 : 0), 0);
  let html = `<div class="card"><table><thead><tr>${head1}</tr><tr>${head2}</tr></thead><tbody>`;
  for (const e of evs) {
    html += `<tr class="ev" data-id="${esc(e.id)}"><td class="when">${countdown(e.commence)}</td>
      <td class="match">${esc(e.home)} – ${esc(e.away)}<span class="league-tag">${esc(e.league_title || e.league)}</span></td>`;
    for (const mk of mks) {
      const m = MK[mk], f = e.focus?.[mk], b = e.best?.[mk];
      if (m.lineOc) html += `<td class="grp">${lineCell(mk, f)}</td>`;
      html += m.cols.map(([oc], i) => `<td class="${!m.lineOc && i === 0 ? "grp" : ""}">${priceCell(f, b, oc)}</td>`).join("");
    }
    html += `</tr>`;
    if (open.has(e.id)) html += `<tr class="detail" data-for="${esc(e.id)}"><td colspan="${ncol}"><div class="charts">Chargement…</div>${compareTable(e, mks)}</td></tr>`;
  }
  $("#board").innerHTML = html + `</tbody></table></div>`;
  for (const id of open) drawCharts(id);
}

function compareTable(e, mks) {
  const names = Object.keys(e.books).sort();
  if (!names.length) return `<p class="muted">Aucune cote reçue pour ce match.</p>`;
  let h = `<table class="compare"><tr><th style="text-align:left">Bookmaker</th>`;
  for (const mk of mks) h += `<th class="grp" colspan="${MK[mk].cols.length + (MK[mk].lineOc ? 1 : 0)}">${MK[mk].label}</th>`;
  h += `</tr>`;
  for (const n of names) {
    h += `<tr><td style="text-align:left">${esc(n)}</td>`;
    for (const mk of mks) {
      const m = MK[mk], q = e.books[n][mk] || {};
      if (m.lineOc) h += `<td class="grp">${q[m.lineOc] ? fmtPt(mk, q[m.lineOc].point) : "—"}</td>`;
      h += m.cols.map(([oc], i) => {
        const p = q[oc]?.price, b = e.best?.[mk]?.[oc];
        const isBest = b && p === b.price && (!m.lineOc || q[oc]?.point === e.focus?.[mk]?.[oc]?.point);
        return `<td class="${!m.lineOc && i === 0 ? "grp" : ""}">${p != null ? `<span class="odd ${isBest ? "isbest" : ""}">${p.toFixed(2)}</span>` : "—"}</td>`;
      }).join("");
    }
    h += `</tr>`;
  }
  return h + `</table>`;
}

async function drawCharts(id) {
  const box = document.querySelector(`tr.detail[data-for="${CSS.escape(id)}"] .charts`);
  if (!box) return;
  const hist = await api("/api/history?event=" + encodeURIComponent(id));
  const parts = state.markets.map((mk) => chart(mk, hist[mk] || {})).filter(Boolean);
  box.innerHTML = parts.length ? parts.join("") : `<span class="muted">Pas encore assez d'historique ${esc(state.focus_title)} pour tracer l'évolution.</span>`;
}

function chart(mk, h) {
  const m = MK[mk];
  const ocs = m.cols.map(([oc]) => oc).filter((oc) => h[oc]?.length);
  const pts = ocs.flatMap((oc) => h[oc]);
  if (pts.length < 2) return "";
  const W = 420, H = 150, P = 34;
  const t0 = Math.min(...pts.map((p) => p[0])), t1 = Math.max(nowS(), ...pts.map((p) => p[0]));
  const lo = Math.min(...pts.map((p) => p[1])) * 0.98, hi = Math.max(...pts.map((p) => p[1])) * 1.02;
  const x = (t) => P + ((t - t0) / Math.max(1, t1 - t0)) * (W - P - 10);
  const y = (v) => H - 20 - ((v - lo) / (hi - lo || 1)) * (H - 34);
  let svg = `<svg viewBox="0 0 ${W} ${H}" width="100%">`;
  for (let i = 0; i <= 2; i++) {
    const v = lo + ((hi - lo) * i) / 2;
    svg += `<line x1="${P}" x2="${W - 10}" y1="${y(v)}" y2="${y(v)}" stroke="var(--line)"/><text x="2" y="${y(v) + 4}" font-size="10" fill="var(--muted)">${v.toFixed(2)}</text>`;
  }
  svg += `<text x="${P}" y="${H - 4}" font-size="10" fill="var(--muted)">${hhmm(t0)}</text><text x="${W - 10}" y="${H - 4}" font-size="10" fill="var(--muted)" text-anchor="end">${hhmm(t1)}</text>`;
  if (m.lineOc && h[m.lineOc]) {  // changements de ligne
    const s = h[m.lineOc];
    for (let i = 1; i < s.length; i++) if (s[i][2] !== s[i - 1][2]) {
      const xx = x(s[i][0]);
      svg += `<line x1="${xx}" x2="${xx}" y1="8" y2="${H - 20}" stroke="var(--accent)" stroke-dasharray="3 3"/><text x="${xx + 3}" y="12" font-size="10" fill="var(--accent)">${fmtPt(mk, s[i][2])}</text>`;
    }
  }
  for (const oc of ocs) {
    const s = h[oc];
    let d = `M${x(s[0][0])},${y(s[0][1])}`;
    for (let i = 1; i < s.length; i++) d += ` H${x(s[i][0])} V${y(s[i][1])}`;
    svg += `<path d="${d} H${x(t1)}" fill="none" stroke="${COLORS[oc]}" stroke-width="2"/>`;
  }
  const first = m.lineOc && h[m.lineOc] ? ` · ligne de départ ${fmtPt(mk, h[m.lineOc][0][2])}` : "";
  const legend = `<div class="legend"><b>${m.label}</b> ${m.cols.filter(([oc]) => ocs.includes(oc)).map(([oc, l]) => `<span><i style="background:${COLORS[oc]}"></i>${l}</span>`).join("")}<span class="muted">${first}</span></div>`;
  return `<div>${legend}${svg}</div>`;
}

function renderLater() {
  const l = state.later;
  if (!l.length) { $("#later").innerHTML = `<div class="card empty">Rien de prévu dans les 24 h pour les championnats suivis.</div>`; return; }
  $("#later").innerHTML = `<div class="card"><table class="later"><tbody>${l.map((e) => {
    const m = Math.round((e.commence - nowS()) / 60);
    const when = m < 120 ? `dans ${m} min` : `dans ${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")}`;
    return `<tr><td class="when">${hhmm(e.commence)}</td><td class="muted">${when}</td><td>${esc(e.home)} – ${esc(e.away)}</td><td class="muted">${esc(e.league_title || e.league)}</td></tr>`;
  }).join("")}</tbody></table></div>`;
}

function renderAlerts() {
  const list = state.alerts;
  $("#alert-count").textContent = list.length;
  $("#alerts").innerHTML = list.length ? list.map((a) => alertItem(a)).join("")
    : `<li class="muted">Aucune alerte. Seuil : ${state.config.alert_threshold_pct} %, plus chaque changement de ligne.</li>`;
}
function alertItem(a, fresh) {
  const cls = a.kind === "line" ? "line" : a.pct > 0 ? "odd up" : "odd down";
  return `<li class="${fresh ? "fresh" : ""}"><b class="${cls}">${esc(a.title)}</b><br>${esc(a.text)}
    <div class="muted" style="font-size:11px">${hhmm(a.ts)}</div></li>`;
}

function toast(html) {
  const el = document.createElement("div");
  el.className = "toast";
  el.innerHTML = html;
  const box = $("#toasts");
  box.append(el);
  while (box.children.length > 3) box.firstElementChild.remove();
  setTimeout(() => el.remove(), 7000);
}

// ---- interactions
$("#board").addEventListener("click", (ev) => {
  const tr = ev.target.closest("tr.ev");
  if (!tr) return;
  const id = tr.dataset.id;
  open.has(id) ? open.delete(id) : open.add(id);
  renderBoard();
});
$("#btn-refresh").onclick = () => api("/api/refresh", {});
$("#btn-settings").onclick = async () => {
  const s = $("#settings");
  s.hidden = !s.hidden;
  if (!s.hidden) await fillSettings();
};

async function fillSettings() {
  const c = state.config;
  document.querySelectorAll("input[name=mk]").forEach((i) => (i.checked = state.markets.includes(i.value)));
  $("#window").value = c.window_minutes;
  $("#poll").value = c.poll_minutes;
  $("#threshold").value = c.alert_threshold_pct;
  if (!leagueList) {
    const ls = await api("/api/leagues");
    if (ls.error) { $("#leagues").innerHTML = `<span class="err">${esc(ls.error)}</span>`; return; }
    leagueList = ls.sort((a, b) => a.title.localeCompare(b.title));
    const sel = new Set(c.leagues);
    $("#leagues").innerHTML = leagueList.map((l) => `<label data-q="${esc((l.title + " " + l.key).toLowerCase())}" class="${sel.has(l.key) ? "on" : ""}"><input type="checkbox" value="${esc(l.key)}" ${sel.has(l.key) ? "checked" : ""}> ${esc(l.title)}</label>`).join("");
  }
  updateBudget();
}
$("#lg-filter").addEventListener("input", (e) => {
  const q = e.target.value.toLowerCase().trim();
  document.querySelectorAll("#leagues label").forEach((l) => (l.hidden = q && !l.dataset.q.includes(q)));
});
$("#leagues").addEventListener("change", (e) => { e.target.parentElement.classList.toggle("on", e.target.checked); updateBudget(); });
["#window", "#poll"].forEach((s) => $(s).addEventListener("input", updateBudget));
document.querySelectorAll("input[name=mk]").forEach((i) => i.addEventListener("change", updateBudget));

function updateBudget() {
  const n = document.querySelectorAll("input[name=mk]:checked").length || 1;
  const polls = Math.ceil(Number($("#window").value) / Math.max(1, Number($("#poll").value)));
  const per = n * polls;
  $("#lg-count").textContent = document.querySelectorAll("#leagues input:checked").length;
  $("#budget").innerHTML = `Coût : <b>${n} crédit${n > 1 ? "s" : ""}</b> par relevé et par championnat → environ <b>${per} crédits par créneau de coup d'envoi</b> ` +
    `(les matchs simultanés d'un même championnat sont relevés ensemble). Offre gratuite : 500 crédits/mois ≈ ${Math.floor(500 / per)} créneaux. Le calendrier est gratuit.`;
}

$("#btn-save").onclick = async () => {
  const body = {
    markets: [...document.querySelectorAll("input[name=mk]:checked")].map((i) => i.value),
    window_minutes: Number($("#window").value),
    poll_minutes: Number($("#poll").value),
    alert_threshold_pct: Number($("#threshold").value),
  };
  if (leagueList) body.leagues = [...document.querySelectorAll("#leagues input:checked")].map((i) => i.value);
  await api("/api/config", body);
  $("#settings").hidden = true;
  toast("Réglages enregistrés, calendrier rechargé.");
};

// ---- temps réel (Server-Sent Events)
function connect() {
  const es = new EventSource("/api/stream");
  es.addEventListener("status", (e) => { if (state) { state.status = JSON.parse(e.data); renderStatus(state.status); } });
  es.addEventListener("update", () => load());
  es.addEventListener("alert", (e) => {
    const a = JSON.parse(e.data);
    toast(alertItem(a));
    if ("Notification" in window && Notification.permission === "granted")
      new Notification(a.title, { body: a.text });
  });
  es.onerror = () => { es.close(); setTimeout(connect, 3000); };
}
if ("Notification" in window && Notification.permission === "default")
  document.addEventListener("click", () => Notification.requestPermission(), { once: true });

setInterval(() => state && render(), 30000);  // comptes à rebours
load().then(connect);
