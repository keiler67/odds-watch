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

// Deux modes : serveur local (server.py) ou page GitHub Pages (fichiers JSON régénérés par GitHub Actions).
const STATIC = !["127.0.0.1", "localhost", "[::1]"].includes(location.hostname);
const GH = { owner: location.hostname.split(".")[0], repo: location.pathname.split("/").filter(Boolean)[0] || "odds-watch" };
const LATER = STATIC ? " Résultat sur la page dans 1 à 2 min (GitHub Actions)." : "";

async function api(path, body) {
  if (STATIC) return staticApi(path, body);
  const r = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {});
  return r.json();
}

async function staticApi(path, body) {
  const u = new URL(path, location.href);
  const get = async (f) => {
    const r = await fetch(`${f}?t=${Date.now()}`);
    if (!r.ok) throw new Error(`${f} : HTTP ${r.status}`);
    return r.json();
  };
  try {
    if (!body) {
      if (u.pathname.endsWith("/api/state")) return await get("data/state.json");
      if (u.pathname.endsWith("/api/tournaments")) return await get("data/tournaments.json");
      if (u.pathname.endsWith("/api/snapall")) return state.plan || { matches: 0 };
      if (u.pathname.endsWith("/api/detail")) {
        try { return await get(`data/detail/${u.searchParams.get("fixture")}.json`); } catch { return { lines: [], snaps: [], books: [] }; }
      }
    }
    if (u.pathname.endsWith("/api/config")) return await saveConfigGitHub(body);
    const act = { snap: "snap", snapall: "snapall", refresh: "refresh", "tournaments/refresh": "tournaments" }[u.pathname.split("/api/")[1]];
    if (act) {
      await dispatch(act, (body && body.fixture) || "");
      return act === "tournaments" ? { error: "Liste en cours de rechargement sur GitHub : rouvre les réglages dans 2 min." } : { ok: true };
    }
    return { error: "Action indisponible sur la page GitHub." };
  } catch (e) {
    return { error: String(e.message || e) };
  }
}

// Actions depuis la page : API GitHub avec un jeton personnel, gardé dans ce navigateur seulement.
function ghToken() {
  let t = localStorage.getItem("gh_token");
  if (!t) {
    t = prompt("Jeton GitHub pour le dépôt odds-watch (fine-grained, droits Contents et Actions en écriture).\n" +
      "Il reste enregistré dans ce navigateur uniquement.");
    if (t && t.trim()) localStorage.setItem("gh_token", t.trim());
  }
  if (!t || !t.trim()) throw new Error("Action annulée : jeton GitHub requis.");
  return t.trim();
}
async function gh(path, opts = {}) {
  const r = await fetch(`https://api.github.com/repos/${GH.owner}/${GH.repo}${path}`, {
    ...opts,
    cache: "no-store",  // sinon le navigateur ressert une ancienne version de config.json (erreur 409 à l'écriture)
    headers: { Authorization: `Bearer ${ghToken()}`, Accept: "application/vnd.github+json",
      ...(opts.body ? { "Content-Type": "application/json" } : {}) },
  });
  if (r.status === 401 || r.status === 403) {
    localStorage.removeItem("gh_token");  // jeton refusé : il sera redemandé au prochain clic
    throw new Error(`GitHub ${r.status} : jeton refusé. Il faut un jeton limité au dépôt odds-watch avec les droits ` +
      `Contents ET Actions en lecture/écriture. Corrige-le sur GitHub puis recolle-le au prochain clic.`);
  }
  if (!r.ok) throw new Error(`GitHub ${r.status} : ${(await r.text()).slice(0, 160)}`);
  return r.status === 204 ? {} : r.json();
}
const dispatch = (action, fixture) => gh("/actions/workflows/watch.yml/dispatches",
  { method: "POST", body: JSON.stringify({ ref: "main", inputs: { action, fixture } }) });
async function saveConfigGitHub(body, retry = true) {
  try {
    await writeConfig(body);
  } catch (e) {
    if (!retry || !String(e.message).startsWith("GitHub 409")) throw e;
    await writeConfig(body);  // config.json modifié entre-temps : on relit et on réécrit une fois
  }
  await dispatch("auto", "");  // régénère la page avec les nouveaux réglages
  return { ok: true };
}
async function writeConfig(body) {
  const f = await gh(`/contents/config.json?ref=main&t=${Date.now()}`);
  const bytes = Uint8Array.from(atob(f.content.replace(/\s/g, "")), (c) => c.charCodeAt(0));
  const next = JSON.stringify({ ...JSON.parse(new TextDecoder().decode(bytes)), ...body }, null, 2) + "\n";
  const b64 = btoa(Array.from(new TextEncoder().encode(next), (b) => String.fromCharCode(b)).join(""));
  await gh("/contents/config.json", { method: "PUT",
    body: JSON.stringify({ message: "Réglages modifiés depuis la page", content: b64, sha: f.sha, branch: "main" }) });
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
  if (STATIC && state && state.now) p.push(`<span title="La page est régénérée par GitHub Actions environ toutes les 15 min">Page : <b>${dayhm(state.now)}</b></span>`);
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
    banner.innerHTML = `Aucun championnat suivi : choisis-en dans ⚙ Réglages (la liste indique ceux qui ont des matchs 1xBet dans les ${c.schedule_hours_ahead} h).`;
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
  const shown = new Set(state.fixtures.map((f) => f.id)), old = $("#af-old").checked;
  const list = state.alerts.filter((a) => kinds.has(a.kind) && (old || shown.has(a.fixture_id)));
  const hidden = state.alerts.filter((a) => kinds.has(a.kind) && !shown.has(a.fixture_id)).length;
  $("#alert-count").textContent = list.length;
  $("#alerts").innerHTML = list.length ? list.map((a) => alertItem(a)).join("")
    : `<li class="muted">Aucune alerte sur les matchs du tableau. Value dès +${state.config.value_threshold_pct} %, ` +
      `anomalie dès −${state.config.low_threshold_pct} %.${!old && hidden ? ` (${hidden} sur d'anciens matchs : case « anciens matchs ».)` : ""}</li>`;
}
function alertItem(a, fresh) {
  const cls = { value: "val", low: "low", move: a.pct > 0 ? "pos" : "neg", line: "line" }[a.kind];
  return `<li class="${fresh ? "fresh" : ""}"><b class="atitle ${cls}">${esc(a.title)}</b><br>${esc(a.text)}
    <div class="muted" style="font-size:11px">${dayhm(a.ts)}${a.start ? " · coup d'envoi " + dayhm(a.start) : ""}</div></li>`;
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
    toast(r.ok ? "Relevé demandé (1 requête)." + LATER : esc(r.error || "Relevé impossible."));
    return;
  }
  const tr = ev.target.closest("tr.ev");
  if (!tr) return;
  const id = tr.dataset.id;
  open.has(id) ? open.delete(id) : open.add(id);
  renderBoard();
});
document.querySelectorAll("input[name=af], #af-old").forEach((i) => i.addEventListener("change", renderAlerts));
$("#btn-snapall").onclick = async () => {
  const p = await api("/api/snapall");
  if (p.error) return toast(esc(p.error));
  if (!p.matches) return toast("Aucun match à venir dans les championnats suivis.");
  const how = p.mode === "tournaments" ? `regroupés par championnat (${p.leagues} championnat(s))` : "un par match";
  if (!confirm(`Relever maintenant ${p.matches} match(s), ${how} : ${p.cost} requête(s) OddsPapi. Continuer ?`)) return;
  const r = await api("/api/snapall", {});
  toast(r.error ? esc(r.error) : `Relevé lancé : ${p.matches} match(s), ${p.cost} requête(s).${LATER}`);
};
$("#btn-refresh").onclick = async () => {
  const r = await api("/api/refresh", {});
  toast(r.error ? esc(r.error) : "Calendrier en cours de rechargement (1 requête)." + LATER);
};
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
  $("#lg-h").textContent = c.schedule_hours_ahead;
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
  const perDay = checked.reduce((s, i) => s + Number(i.parentElement.dataset.up || 0), 0) / (state.config.schedule_hours_ahead / 24);  // matchs du calendrier → par jour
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
  const r = await api("/api/config", body);
  if (r.error) return toast(esc(r.error));
  $("#settings").hidden = true;
  toast("Réglages enregistrés." + LATER);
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

// ---- Oddsmath (gratuit) : drops 1xBet vs autres, matchs < N h — data/oddsmath.json écrit par oddsmath.py
let om = null;
async function loadOM() {
  try {
    const r = await fetch((STATIC ? "data/oddsmath.json" : "/data/oddsmath.json") + "?t=" + Date.now(), { cache: "no-store" });
    if (!r.ok) return;
    om = await r.json();
  } catch { return; }
  $("#om").hidden = false;
  renderOM();
}
const pct = (v) => v == null ? "—" : `${v > 0 ? "+" : ""}${Number(v).toFixed(1)} %`;
function omSignal(o, p) {
  if (o.edge >= (o.x_now > (p.om_high_odds ?? 1e9) ? p.om_value_pct_high : p.om_value_pct)) return "val";
  if (Math.abs(o.gap) >= p.om_gap_pct) return "gap";
  return "";
}
function omCell(o, p) {
  if (!o) return `<td class="muted">—</td>`;
  const s = omSignal(o, p);
  const tip = `1xBet ${f2(o.x_open)} → ${f2(o.x_now)} (${pct(o.x_drop)}) · autres (médiane) ${pct(o.ref_drop)} · ` +
    `écart ${pct(o.gap)} · cote juste des autres ${f2(o.fair)} · meilleure autre ${f2(o.ref_best)}`;
  return `<td title="${esc(tip)}"><span class="odd">${f2(o.x_now)}</span>` +
    `<span class="edge ${s === "val" ? "val" : o.edge > 0 ? "pos" : "neg"}">${pct(o.edge)}</span>` +
    `<span class="om-drop ${s === "gap" ? "gap" : ""}">1xB ${pct(o.x_drop)} · autres ${pct(o.ref_drop)}</span></td>`;
}
function renderOM() {
  if (!om) return;
  const p = om.params, all = $("#om-all").checked;
  const rows = om.matches.filter((m) => m.time > nowS() - 900 &&
    (all || Object.values(m.out).some((o) => omSignal(o, p) && o.x_now <= p.om_max_odds && m.n >= p.om_min_books)));
  $("#om-sub").textContent = `· matchs sous ${om.hours_ahead} h · ${om.analysed} analysés sur ${om.candidates} candidats · ` +
    `mis à jour ${dayhm(om.generatedAt)}${om.errors.length ? " · ⚠ " + om.errors.length + " erreur(s)" : ""}`;
  $("#om-board").innerHTML = rows.length ? `<div class="league"><table>
    <tr><th>Coup d'envoi</th><th style="text-align:left">Match</th><th>1</th><th>X</th><th>2</th><th>Réf.</th></tr>
    ${rows.map((m) => `<tr><td class="when">${countdown(m.time)}</td>
      <td class="match"><a href="${esc(m.url)}" target="_blank" rel="noopener">${esc(m.home)} – ${esc(m.away)}</a>
        <div class="league-tag">${esc(m.league)}</div></td>
      ${["1", "X", "2"].map((k) => omCell(m.out[k], p)).join("")}
      <td class="muted" title="${esc(m.books.join(", "))}">${m.n}</td></tr>`).join("")}
  </table></div>` : `<p class="muted">Aucun signal pour l'instant (value ≥ ${p.om_value_pct} %, ≥ ${p.om_value_pct_high ?? p.om_value_pct} % au-dessus d'une cote de ${p.om_high_odds ?? "—"}, ou écart de drop ≥ ${p.om_gap_pct} %). Coche « tous les matchs analysés » pour tout voir.</p>`;
  const al = om.alerts.filter((a) => a.ts > nowS() - 86400);
  $("#om-acount").textContent = al.length;
  $("#om-alerts").innerHTML = al.slice(0, 30).map((a) => `<li class="${a.kind}">
    <a class="atitle ${a.kind === "value" ? "pos" : "neg"}" href="${esc(a.url)}" target="_blank" rel="noopener">${esc(a.title)}</a>
    <div style="white-space:pre-line">${esc(a.text)}</div>
    <div class="muted" style="font-size:11px">${dayhm(a.ts)} · coup d'envoi ${dayhm(a.start)}${a.kind === "value" ? (a.sent ? " · 📱 envoyée" : "") : " · info (pas de notification)"}</div></li>`).join("")
    || `<li class="muted">Aucune alerte sur 24 h.</li>`;
}
$("#om-all").addEventListener("change", renderOM);

// ---- En direct (API-Football) : data/live.json écrit par live.py
let lv = null;
async function loadLV() {
  try {
    const r = await fetch((STATIC ? "data/live.json" : "/data/live.json") + "?t=" + Date.now(), { cache: "no-store" });
    if (!r.ok) return;
    lv = await r.json();
  } catch { return; }
  $("#lv").hidden = false;
  renderLV();
}
const ln = (l) => l == null ? "—" : String(l).replace(/\.0$/, "");
function renderLV() {
  if (!lv) return;
  const p = lv.params, all = $("#lv-all").checked;
  const rows = lv.matches.filter((m) => all || m.signal);
  $("#lv-sub").textContent = `· relevé ${lv.lastCall ? dayhm(lv.lastCall) : "—"} (toutes les ~15 min, offre gratuite)` +
    ` · ${lv.matches.length} match(s) en cours · ${lv.remaining ?? "?"} appels restants aujourd'hui` +
    (lv.skipped ? ` · ${lv.skipped}` : "") + (lv.error ? ` · ⚠ ${lv.error}` : "");
  $("#lv-board").innerHTML = rows.length ? `<div class="league"><table>
    <tr><th>Min.</th><th>Score</th><th style="text-align:left">Match</th><th>Ligne</th><th>Over</th><th>Under</th><th>Relevé précédent</th></tr>
    ${rows.map((m) => {
      const s = m.signal, pv = m.prev;
      const chg = pv && pv.over ? (m.over / pv.over - 1) * 100 : null;
      return `<tr class="${s ? "lv-hit" : ""}"><td>${m.elapsed}'</td><td><b>${esc(m.score)}</b></td>
        <td class="match">${esc(m.home ?? "?")} – ${esc(m.away ?? "?")}<div class="league-tag">${esc(m.league ?? "")}</div></td>
        <td>${ln(m.line)}</td><td>${f2(m.over)}${m.susp ? ' <span class="muted">(susp.)</span>' : ""}
          ${chg != null ? `<span class="edge ${chg <= -p.live_drop_pct ? "val" : chg < 0 ? "pos" : "neg"}">${pct(chg)}</span>` : ""}</td>
        <td>${f2(m.under)}</td>
        <td class="muted">${pv ? `${pv.elapsed}' · ${esc(pv.score)} · Over ${f2(pv.over)}` : "—"}</td></tr>`;
    }).join("")}
  </table></div>` : `<p class="muted">Aucun signal (Over en baisse de ${p.live_drop_pct} % ou plus à score constant, ou ligne qui monte sans but). Coche « tous les matchs en cours » pour tout voir.</p>`;
  const al = lv.alerts.filter((a) => a.ts > nowS() - 86400);
  $("#lv-acount").textContent = al.length;
  $("#lv-alerts").innerHTML = al.slice(0, 30).map((a) => `<li><span class="atitle pos">${esc(a.title)}</span>
    <div style="white-space:pre-line">${esc(a.text)}</div>
    <div class="muted" style="font-size:11px">${dayhm(a.ts)}${a.sent ? " · 📱 envoyée" : ""}</div></li>`).join("")
    || `<li class="muted">Aucune alerte sur 24 h.</li>`;
}
$("#lv-all").addEventListener("change", renderLV);
loadLV();
setInterval(loadLV, 60000);
loadOM();
setInterval(loadOM, 60000);

setInterval(() => { if (state) renderBoard(); renderOM(); }, 30000);  // comptes à rebours
if (STATIC) {
  load();
  setInterval(load, 60000);  // la page JSON change environ toutes les 15 min
} else load().then(connect);
