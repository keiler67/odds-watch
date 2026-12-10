"use strict";
const $ = (s) => document.querySelector(s);
const MKL = { totals: "Over/Under", "1x2": "1X2", spreads: "Handicap asiatique" };
let state = null;
const open = new Set();
let tourList = null;

const hhmm = (ts) => ts ? new Date(ts * 1000).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" }) : "—";
const dayhm = (ts) => {
  const d = new Date(ts * 1000), t = new Date();
  const day = d.toDateString() === t.toDateString() ? "" : d.toLocaleDateString("fr-FR", { weekday: "short", day: "numeric" }) + " ";
  return day + hhmm(ts);
};
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const nowS = () => Date.now() / 1000;
const f2 = (v) => v == null ? "—" : Number(v).toFixed(2);

async function api(path, body) {
  const r = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {});
  return r.json();
}

async function load() {
  state = await api("/api/state");
  renderStatus(state.status);
  renderBoard();
  renderAlerts();
}

function renderStatus(s) {
  const p = [];
  p.push(`<span><i class="dot ${s.polling ? "busy" : ""}"></i>${s.demo ? "<b>Mode démo</b>" : "OddsPapi"}</span>`);
  if (s.limit != null) p.push(`<span title="Quota mensuel, remis à zéro le 1er (UTC)">Requêtes : <b>${s.used}/${s.limit}</b> ce mois</span>`);
  if (s.allow != null) p.push(`<span title="Budget du jour = quota restant (moins la réserve) / jours restants">Aujourd'hui : <b>${s.today}/${s.allow}</b></span>`);
  p.push(`<span>Calendrier : <b>${s.last_sched ? dayhm(s.last_sched) : "—"}</b></span>`);
  p.push(`<span>Prochain relevé : <b>${s.next_poll ? dayhm(s.next_poll) : s.demo ? "toutes les 8 s" : "aucun prévu"}</b></span>`);
  if (s.warn) p.push(`<span class="warn">⚠ ${esc(s.warn)}</span>`);
  if (s.error) p.push(`<span class="err">⚠ ${esc(s.error)}</span>`);
  $("#status").innerHTML = p.join("");
}

function countdown(ts) {
  const m = Math.round((ts - nowS()) / 60);
  if (m <= 0) return `<span class="cd live">● commencé</span>`;
  const txt = m < 120 ? `dans ${m} min` : `dans ${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")}`;
  return `<span class="cd ${m <= 20 ? "soon" : ""}">${txt}</span><span class="league-tag">${dayhm(ts)}</span>`;
}

function edgeCls(e) {
  if (e == null) return "";
  if (e >= state.config.value_threshold_pct) return "val";
  if (e <= -state.config.low_threshold_pct) return "low";
  return e > 0 ? "pos" : "neg";
}
const edgeTxt = (e) => e == null ? "" : `${e > 0 ? "+" : ""}${e.toFixed(1)} %`;

function oddCell(ln, withLabel) {
  if (!ln) return `<span class="muted">—</span>`;
  let arrow = "";
  if (ln.prev != null && ln.prev !== ln.price) arrow = ln.price > ln.prev ? ` <span class="up">▲</span>` : ` <span class="down">▼</span>`;
  const tip = `${state.focus_title} ${f2(ln.price)}${ln.prev != null ? " (avant : " + f2(ln.prev) + ")" : ""}` +
    (ln.fair ? ` · juste ${f2(ln.fair)} (${ln.src})` : " · pas de référence");
  return `<span class="odd" title="${esc(tip)}">${withLabel ? `<small>${esc(ln.label)}</small> ` : ""}${f2(ln.price)}${arrow}</span>` +
    (ln.edge != null ? `<span class="edge ${edgeCls(ln.edge)}">${edgeTxt(ln.edge)}</span>` : `<span class="edge muted">sans réf.</span>`);
}

function snapsCell(e) {
  const done = e.snaps.length > 2 ? `${e.snaps.length} (dernier ${hhmm(e.snaps[e.snaps.length - 1])})` : e.snaps.map((t) => hhmm(t)).join(", ");
  const plan = e.planned.map((t) => hhmm(t)).join(", ");
  return `${done ? `<span title="relevés effectués">✓ ${done}</span>` : ""}${plan ? `<span class="league-tag">prévu ${plan}</span>` : ""}` +
    (!done && !plan ? `<span class="muted">—</span>` : "");
}

function renderBoard() {
  const c = state.config, mks = state.markets;
  $("#sub").textContent = `· ${state.fixtures.length} match(s) sous ${c.schedule_hours_ahead} h · ${state.focus_title} comparé à la cote juste ${state.sharp_title} (sinon consensus) · relevés à H-${c.snapshots_minutes.join(" et H-")} min`;
  const banner = $("#banner");
  if (!c.tournaments.length) {
    banner.hidden = false;
    banner.innerHTML = "Aucun championnat suivi : choisis-en dans ⚙ Réglages (la liste indique ceux qui ont des matchs 1xBet dans les 48 h).";
  } else banner.hidden = true;
  const evs = state.fixtures;
  if (!evs.length) {
    $("#board").innerHTML = `<div class="card empty">Aucun match à venir avec des cotes ${esc(state.focus_title)} dans les championnats suivis.<br>` +
      `Le calendrier est rechargé toutes les ${c.schedule_refresh_hours} h (1 requête).</div>`;
    return;
  }
  const showTot = mks.includes("totals"), show12 = mks.includes("1x2"), showAh = mks.includes("spreads");
  let head = `<th>Coup d'envoi</th><th style="text-align:left">Match</th><th>Relevés</th><th class="grp">Meilleur écart</th>`;
  if (showTot) head += `<th class="grp" colspan="3">O/U principal · ${esc(state.focus_title)}</th>`;
  if (show12) head += `<th class="grp" colspan="3">1X2 · ${esc(state.focus_title)}</th>`;
  if (showAh) head += `<th class="grp" colspan="2">Handicap principal</th>`;
  head += `<th></th>`;
  const ncol = 5 + (showTot ? 3 : 0) + (show12 ? 3 : 0) + (showAh ? 2 : 0);
  let html = `<div class="card"><table><thead><tr>${head}</tr></thead><tbody>`;
  for (const e of evs) {
    const main = (mk, oc) => e.main.find((l) => l.mk === mk && l.oc === oc);
    const best = e.best && e.best.edge > 0 ? e.best : null;
    html += `<tr class="ev ${best && best.edge >= c.value_threshold_pct ? "hot" : ""}" data-id="${esc(e.id)}">
      <td class="when">${countdown(e.start)}</td>
      <td class="match">${esc(e.home)} – ${esc(e.away)}<span class="league-tag">${esc(e.league)}</span></td>
      <td class="snaps">${snapsCell(e)}</td>
      <td class="grp">${best ? oddCell(best, true) : e.snaps.length ? `<span class="muted">${e.has_ref ? "aucun écart positif" : "pas de référence"}</span>` : `<span class="muted">—</span>`}</td>`;
    if (showTot) {
      const o = main("totals", "O"), u = main("totals", "U");
      html += `<td class="grp"><span class="line">${o ? o.line : "—"}</span></td><td>${oddCell(o)}</td><td>${oddCell(u)}</td>`;
    }
    if (show12) html += ["1", "X", "2"].map((oc, i) => `<td class="${i === 0 ? "grp" : ""}">${oddCell(main("1x2", oc))}</td>`).join("");
    if (showAh) {
      const h = main("spreads", "H"), a = main("spreads", "A");
      html += `<td class="grp">${h ? `<small class="line">${h.line > 0 ? "+" : ""}${h.line}</small> ` : ""}${oddCell(h)}</td><td>${oddCell(a)}</td>`;
    }
    html += e.start * 1000 <= Date.now()
      ? `<td><button class="snap" disabled title="Match commencé : l'offre gratuite OddsPapi ne donne pas les cotes en direct">⟳</button></td></tr>`
      : `<td><button class="snap" data-snap="${esc(e.id)}" title="Relever ce match maintenant (1 requête, tous les bookmakers)">⟳</button></td></tr>`;
    if (open.has(e.id)) html += `<tr class="detail" data-for="${esc(e.id)}"><td colspan="${ncol}"><div class="det">Chargement…</div></td></tr>`;
  }
  $("#board").innerHTML = html + `</tbody></table></div>`;
  for (const id of open) drawDetail(id);
}

async function drawDetail(id) {
  const box = document.querySelector(`tr.detail[data-for="${CSS.escape(id)}"] .det`);
  if (!box) return;
  const d = await api("/api/detail?fixture=" + encodeURIComponent(id));
  if (!d.lines.length) { box.innerHTML = `<span class="muted">Pas encore de relevé pour ce match. Bouton ⟳ pour le relever maintenant (1 requête).</span>`; return; }
  const mks = state.markets;
  let h = `<div class="muted" style="margin-bottom:6px">Relevés : ${d.snaps.map(dayhm).join(", ")} · bookmakers comparés : ${esc(d.books.join(", "))}</div><div class="dgrid">`;
  for (const mk of mks) {
    const ls = d.lines.filter((l) => l.mk === mk);
    if (!ls.length) continue;
    h += `<table class="compare"><tr><th style="text-align:left">${MKL[mk]}</th><th>${esc(state.focus_title)}</th><th>avant</th><th>${esc(state.sharp_title)}</th><th>juste</th><th>écart</th><th style="text-align:left">meilleure autre</th></tr>`;
    for (const l of ls) {
      h += `<tr class="${l.main ? "mainline" : ""}"><td style="text-align:left">${esc(l.label)}</td><td><b>${f2(l.price)}</b></td><td class="muted">${l.prev != null && l.prev !== l.price ? f2(l.prev) : ""}</td>` +
        `<td>${f2(l.sharp)}</td><td title="${esc(l.src || "")}">${f2(l.fair)}${l.src === "consensus" ? "<sup>c</sup>" : ""}</td>` +
        `<td><span class="edge ${edgeCls(l.edge)}">${edgeTxt(l.edge)}</span></td>` +
        `<td style="text-align:left" class="muted">${l.best ? `${f2(l.best.price)} · ${esc(l.best.bk)}` : ""}</td></tr>`;
    }
    h += `</table>`;
  }
  box.innerHTML = h + `</div><p class="muted" style="font-size:11px">juste = cote ${esc(state.sharp_title)} sans marge ; <sup>c</sup> = consensus (médiane d'au moins 3 bookmakers, hors famille 1xBet) quand ${esc(state.sharp_title)} n'a pas la ligne. Ligne surlignée = ligne principale ${esc(state.focus_title)}.</p>`;
}

function renderAlerts() {
  const kinds = new Set([...document.querySelectorAll("input[name=af]:checked")].map((i) => i.value));
  const list = state.alerts.filter((a) => kinds.has(a.kind));
  $("#alert-count").textContent = list.length;
  $("#alerts").innerHTML = list.length ? list.map((a) => alertItem(a)).join("")
    : `<li class="muted">Aucune alerte. Value dès +${state.config.value_threshold_pct} %, anomalie dès −${state.config.low_threshold_pct} %.</li>`;
}
function alertItem(a, fresh) {
  const cls = { value: "val", low: "low", move: a.pct > 0 ? "pos" : "neg", line: "line" }[a.kind];
  return `<li class="${fresh ? "fresh" : ""}"><b class="atitle ${cls}">${esc(a.title)}</b><br>${esc(a.text)}
    <div class="muted" style="font-size:11px">${hhmm(a.ts)}${a.start ? " · coup d'envoi " + dayhm(a.start) : ""}</div></li>`;
}

function toast(html) {
  const el = document.createElement("div");
  el.className = "toast";
  el.innerHTML = html;
  const box = $("#toasts");
  box.append(el);
  while (box.children.length > 3) box.firstElementChild.remove();
  setTimeout(() => el.remove(), 8000);
}

// ---- interactions
$("#board").addEventListener("click", async (ev) => {
  const b = ev.target.closest("button[data-snap]");
  if (b) {
    ev.stopPropagation();
    b.disabled = true;
    const r = await api("/api/snap", { fixture: b.dataset.snap });
    toast(r.ok ? "Relevé demandé (1 requête)." : r.error || "Relevé impossible.");
    return;
  }
  const tr = ev.target.closest("tr.ev");
  if (!tr) return;
  const id = tr.dataset.id;
  open.has(id) ? open.delete(id) : open.add(id);
  renderBoard();
});
document.querySelectorAll("input[name=af]").forEach((i) => i.addEventListener("change", renderAlerts));
$("#btn-snapall").onclick = async () => {
  const p = await api("/api/snapall");
  if (p.error) return toast(p.error);
  if (!p.matches) return toast("Aucun match à venir dans les championnats suivis.");
  const how = p.mode === "tournaments" ? `regroupés par championnat (${p.leagues} championnat(s))` : "un par match";
  if (!confirm(`Relever maintenant ${p.matches} match(s), ${how} : ${p.cost} requête(s) OddsPapi. Continuer ?`)) return;
  await api("/api/snapall", {});
  toast(`Relevé lancé : ${p.matches} match(s), ${p.cost} requête(s).`);
};
$("#btn-refresh").onclick = () => { api("/api/refresh", {}); toast("Calendrier en cours de rechargement (1 requête)."); };
$("#btn-settings").onclick = async () => {
  const s = $("#settings");
  s.hidden = !s.hidden;
  if (!s.hidden) await fillSettings();
};

async function fillSettings() {
  const c = state.config;
  document.querySelectorAll("input[name=mk]").forEach((i) => (i.checked = state.markets.includes(i.value)));
  $("#snaps").value = c.snapshots_minutes.join(", ");
  $("#vt").value = c.value_threshold_pct;
  $("#lt").value = c.low_threshold_pct;
  $("#mt").value = c.move_threshold_pct;
  $("#mx").value = c.max_alert_odds;
  $("#sched").value = c.schedule_refresh_hours;
  $("#reserve").value = c.budget_reserve;
  if (!tourList) await loadTours("/api/tournaments");
  updateBudget();
}

async function loadTours(path, body) {
  const ls = await api(path, body);
  if (ls.error) { $("#leagues").innerHTML = `<span class="err">${esc(ls.error)}</span>`; return; }
  const sel = new Set(tourList ? [...document.querySelectorAll("#leagues input:checked")].map((i) => Number(i.value)) : state.config.tournaments);
  tourList = ls.sort((a, b) => (sel.has(b.id) - sel.has(a.id)) || (b.upcoming - a.upcoming) ||
    (a.category + a.name).localeCompare(b.category + b.name));
  $("#leagues").innerHTML = tourList.map((t) => {
    const on = sel.has(t.id);
    return `<label data-q="${esc((t.category + " " + t.name).toLowerCase())}" data-up="${t.upcoming}" ` +
      `data-w="${t.women ? 1 : 0}" data-r="${t.region}" class="${on ? "on" : ""}">` +
      `<input type="checkbox" value="${t.id}" ${on ? "checked" : ""}> ${esc(t.category)} · ${esc(t.name)}` +
      `${t.upcoming ? ` <span class="pill sm">${t.upcoming}</span>` : ""}</label>`;
  }).join("");
  filterTours();
}
function filterTours() {
  const q = $("#lg-filter").value.toLowerCase().trim(), only = $("#lg-only").checked;
  const women = $("#lg-women").checked, region = $("#lg-region").value;
  document.querySelectorAll("#leagues label").forEach((l) => {
    const on = l.querySelector("input").checked;
    l.hidden = !on && ((q && !l.dataset.q.includes(q)) || (only && l.dataset.up === "0") ||
      (women && l.dataset.w !== "1") || (region && l.dataset.r !== region));
  });
}
function checkAll(value, visibleOnly) {
  document.querySelectorAll("#leagues label").forEach((l) => {
    if (visibleOnly && l.hidden) return;
    l.querySelector("input").checked = value;
    l.classList.toggle("on", value);
  });
  updateBudget();
}
$("#lg-all").onclick = () => checkAll(true, true);
$("#lg-none").onclick = () => { checkAll(false, false); filterTours(); };
$("#lg-women").addEventListener("change", filterTours);
$("#lg-region").addEventListener("change", filterTours);
$("#lg-filter").addEventListener("input", filterTours);
$("#lg-only").addEventListener("change", filterTours);
$("#btn-tour").onclick = () => loadTours("/api/tournaments/refresh", {});
$("#leagues").addEventListener("change", (e) => { e.target.parentElement.classList.toggle("on", e.target.checked); updateBudget(); });
["#snaps", "#sched"].forEach((s) => $(s).addEventListener("input", updateBudget));

function parseSnaps() {
  return [...new Set($("#snaps").value.split(/[ ,;]+/).map(Number).filter((x) => x > 0))].sort((a, b) => b - a);
}
function updateBudget() {
  const checked = [...document.querySelectorAll("#leagues input:checked")];
  $("#lg-count").textContent = checked.length;
  const perDay = checked.reduce((s, i) => s + Number(i.parentElement.dataset.up || 0), 0) / 2;  // matchs sur 48 h
  const n = parseSnaps().length || 1;
  const sched = 24 / Math.max(6, Number($("#sched").value) || 24);
  const st = state.status;
  const allow = st.allow != null ? ` Budget du jour actuel : <b>${st.allow}</b> requêtes.` : "";
  $("#budget").innerHTML = `Coût estimé : ~${perDay.toFixed(0)} match(s)/jour × ${n} relevé(s) = <b>jusqu'à ${Math.ceil(perDay * n)} requêtes/jour</b> ` +
    `(moins quand plusieurs matchs démarrent ensemble : l'app regroupe alors par championnat, 2 requêtes pour 5 championnats) + ${sched.toFixed(1)} pour le calendrier.` +
    ` Offre gratuite : 250 requêtes/mois ≈ 8/jour.${allow} Au-delà du budget du jour, les relevés sont reportés.`;
}

$("#btn-save").onclick = async () => {
  const body = {
    markets: [...document.querySelectorAll("input[name=mk]:checked")].map((i) => i.value),
    snapshots_minutes: parseSnaps(),
    value_threshold_pct: Number($("#vt").value),
    low_threshold_pct: Number($("#lt").value),
    move_threshold_pct: Number($("#mt").value),
    max_alert_odds: Number($("#mx").value),
    schedule_refresh_hours: Number($("#sched").value),
    budget_reserve: Number($("#reserve").value),
  };
  if (tourList) body.tournaments = [...document.querySelectorAll("#leagues input:checked")].map((i) => Number(i.value));
  await api("/api/config", body);
  $("#settings").hidden = true;
  toast("Réglages enregistrés.");
  load();
};

// ---- temps réel (Server-Sent Events)
function connect() {
  const es = new EventSource("/api/stream");
  es.addEventListener("status", (e) => { if (state) { state.status = JSON.parse(e.data); renderStatus(state.status); } });
  es.addEventListener("update", () => load());
  es.addEventListener("alert", (e) => {
    const a = JSON.parse(e.data);
    if (a.kind !== "value" && a.kind !== "low") return;
    toast(alertItem(a));
    if ("Notification" in window && Notification.permission === "granted")
      new Notification(a.title, { body: a.text });
  });
  es.onerror = () => { es.close(); setTimeout(connect, 3000); };
}
if ("Notification" in window && Notification.permission === "default")
  document.addEventListener("click", () => Notification.requestPermission(), { once: true });

setInterval(() => state && renderBoard(), 30000);  // comptes à rebours
load().then(connect);
