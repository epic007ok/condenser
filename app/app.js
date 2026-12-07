"use strict";
/* Condenser front end. Talks to Python through window.pywebview.api;
   Python pushes events through window.condenser.onEvent.
   Layout: settings strip on top, then Waiting -> Press -> Done on a belt. */

const $ = (id) => document.getElementById(id);
const MiB = 1048576;
const S = {
  jobs: [], prog: {}, sel: new Set(), focus: null,
  running: false, runTarget: 0, runIndex: 0, runTotal: 0,
  level: "Balanced", speed: "instant", drawer: false, maxmb: 5000, gpu: null,
  disp: {}, est: {}, thumbs: {}, doneAt: {}, seen: new Set(),
};
let api = null;

const SPEED_HINT = {
  instant: "One fast pass{gpu}. Seconds, not minutes.",
  best: "Two slow passes on the CPU. Sharpest result, takes longer.",
};
const KIND_ICON = { Video: "i-video", Audio: "i-audio", Image: "i-image", File: "i-file" };
const FINAL = ["done", "skipped", "error", "cancelled"];

/* ---------------------------------------------------------------- utils */

function parts(n) {
  n = Number(n) || 0;
  const u = ["B", "KB", "MB", "GB"];
  let i = 0;
  while (n >= 1024 && i < 3) { n /= 1024; i++; }
  if (!i) return [String(Math.round(n)), "B"];
  return [n >= 100 ? n.toFixed(0) : n.toFixed(1), u[i]];
}
const fmt = (n) => parts(n).join(" ");
const pct = (a, b) => { const v = (1 - b / a) * 100; return v > 99 && v < 100 ? v.toFixed(1) : String(Math.max(0, Math.round(v))); };

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}
function icon(id, cls = "i") {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("class", cls);
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(ns, "use");
  use.setAttribute("href", "#" + id);
  svg.append(use);
  return svg;
}

let toastT;
const completeSound = new Audio("sounds/complete.wav");
completeSound.preload = "auto";
let soundUnlocked = false;
function unlockSound() {
  // Safari/WebKit only lets a sound play later if it was started inside a click once
  if (soundUnlocked) return;
  soundUnlocked = true;
  try {
    completeSound.muted = true;
    const p = completeSound.play();
    const reset = () => { if (completeSound.muted) { completeSound.pause(); completeSound.currentTime = 0; completeSound.muted = false; } };
    if (p && p.then) p.then(reset, () => { completeSound.muted = false; soundUnlocked = false; }); else reset();
  } catch (_) { completeSound.muted = false; }
}
function playComplete() {
  try {
    completeSound.muted = false;
    completeSound.currentTime = 0;
    const p = completeSound.play();
    if (p && p.catch) p.catch(() => {});
  } catch (_) {}
}

function toast(msg, bad = false, ms = 4200) {
  const t = $("toast");
  t.textContent = msg;
  t.classList.toggle("bad", bad);
  t.classList.add("on");
  clearTimeout(toastT);
  toastT = setTimeout(() => t.classList.remove("on"), ms);
}

/* ------------------------------------------------------------- settings */

function targetRaw() { return $("target").value.trim(); }
function targetValid() { const r = targetRaw(); return r === "" || /^\d+(\.\d+)?\s*(mb)?$/i.test(r) && parseFloat(r) > 0; }
function targetBytes() { return targetValid() && targetRaw() ? parseFloat(targetRaw()) * MiB : 0; }

function readSettings() {
  const res = $("res").value;
  return {
    target_mb: targetRaw(),
    level: S.level,
    speed: S.speed,
    codec: $("codec").value,
    max_res: res === "auto" ? "auto" : res ? Number(res) : null,
    img_format: $("imgfmt").value,
    fps_cap: $("fps").checked,
  };
}
let saveT;
function saveSoon() {
  clearTimeout(saveT);
  saveT = setTimeout(() => api && api.save_settings(readSettings()), 300);
}

function syncTarget() {
  const ok = targetValid();
  $("targetBox").toggleAttribute("data-bad", !ok);
  const v = ok && targetRaw() ? String(parseFloat(targetRaw())) : "";
  document.querySelectorAll(".chip").forEach((c) => c.setAttribute("aria-pressed", String(c.dataset.mb === v)));
  return ok;
}

function setLevel(v) {
  S.level = v;
  document.querySelectorAll("#level button").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.v === v)));
}
function setSpeed(v) {
  S.speed = v;
  document.querySelectorAll("#speed button").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.v === v)));
  $("speed").title = SPEED_HINT[v].replace("{gpu}", S.gpu ? ` on your ${S.gpu} graphics chip` : "");
}
function setOutDir(path) {
  $("outdir").firstElementChild.textContent = path || "Next to originals";
  $("outdir").title = path || "Choose where condensed files go";
  $("outreset").hidden = !path;
}

/* -------------------------------------------------------------- thumbs */

let thumbBusy = false;
async function pumpThumbs() {
  if (thumbBusy || !api) return;
  thumbBusy = true;
  try {
    for (;;) {
      const j = S.jobs.find((x) => !(x.id in S.thumbs) && x.kind !== "File");
      if (!j) break;
      S.thumbs[j.id] = null;
      S.thumbs[j.id] = await api.thumb(j.id);
      if (S.thumbs[j.id]) { paintThumb(j.id); if (stageJob() === j) renderStage(); }
    }
  } finally { thumbBusy = false; }
}
function paintThumb(id) {
  const url = S.thumbs[id];
  document.querySelectorAll(`.item[data-id="${id}"] .thumb`).forEach((t) => {
    t.style.backgroundImage = url ? `url("${url}")` : "";
    t.classList.toggle("has-img", !!url);
  });
}

/* ----------------------------------------------------------------- belt */

function upsert(job) {
  const i = S.jobs.findIndex((j) => j.id === job.id);
  if (i >= 0) S.jobs[i] = job; else S.jobs.push(job);
}

function doneLine(j) {
  const t = j.kind === "Video" || j.kind === "Image" ? (S.running ? S.runTarget : targetBytes()) : 0;
  switch (j.state) {
    case "done": return t && j.new_size > t ? ["Done, over target", true] : [`was ${fmt(j.size)}`, false];
    case "skipped": return [j.message || "Kept original", false];
    case "error": return ["Failed: " + (j.message || "unknown error"), true];
    case "cancelled": return ["Cancelled", false];
    default: return ["", false];
  }
}

function makeItem(j) {
  const li = el("li", "item");
  li.dataset.id = j.id;
  li.tabIndex = 0;
  const th = el("div", "thumb");
  th.append(icon(KIND_ICON[j.kind] || "i-file"));
  const nm = el("div", "nm");
  nm.append(el("b", null, j.name), el("span"));
  const sz = el("div", "sz");
  const btn = el("button", "iconbtn");
  li.append(th, nm, sz, btn);
  return li;
}

function fillItem(li, j, where) {
  li.setAttribute("aria-selected", String(S.sel.has(j.id)));
  const [th, nm, sz, btn] = li.children;
  const sub = nm.children[1];
  if (where === "wait") {
    const dir = j.path.replace(/[\\/][^\\/]*$/, "");
    sub.textContent = `${j.kind} · ${dir.split(/[\\/]/).pop() || dir}`;
    sub.title = dir;
    sub.className = "";
    sz.className = "sz";
    sz.textContent = fmt(j.size);
    btn.title = "Take off the belt";
    btn.setAttribute("aria-label", "Remove " + j.name);
    btn.replaceChildren(icon("i-x"));
    btn.onclick = (e) => { e.stopPropagation(); removeJobs([j.id]); };
    btn.disabled = S.running;
  } else {
    const [line, bad] = doneLine(j);
    sub.textContent = line;
    sub.className = bad ? "bad" : "";
    sub.title = j.state === "error" ? j.message : "";
    li.classList.toggle("muted", j.state !== "done");
    sz.className = "sz" + (j.state === "done" ? " after" : "");
    sz.replaceChildren();
    if (j.state === "done") {
      sz.append(document.createTextNode(fmt(j.new_size)), el("small", null, `−${pct(j.size, j.new_size)}%`));
    } else sz.textContent = fmt(j.size);
    btn.title = "Show in folder";
    btn.setAttribute("aria-label", "Show " + j.name + " in folder");
    btn.replaceChildren(icon("i-open"));
    btn.onclick = (e) => { e.stopPropagation(); api.reveal(j.id); };
    btn.disabled = false;
  }
  if (S.thumbs[j.id]) { th.style.backgroundImage = `url("${S.thumbs[j.id]}")`; th.classList.add("has-img"); }
}

function syncList(ul, jobs, where) {
  const have = new Map([...ul.children].map((li) => [li.dataset.id, li]));
  const want = new Set(jobs.map((j) => j.id));
  for (const [id, li] of have) if (!want.has(id)) li.remove();
  jobs.forEach((j, i) => {
    let li = have.get(j.id);
    if (!li) {
      li = makeItem(j);
      if (S.seen.has(where + j.id) || where === "done") li.classList.add("enter");
      S.seen.add(where + j.id);
    }
    fillItem(li, j, where);
    if (ul.children[i] !== li) ul.insertBefore(li, ul.children[i] || null);
  });
}

function renderLists() {
  const waiting = S.jobs.filter((j) => j.state === "queued");
  const done = S.jobs.filter((j) => FINAL.includes(j.state))
    .sort((a, b) => (S.doneAt[b.id] || 0) - (S.doneAt[a.id] || 0));
  syncList($("waitList"), waiting, "wait");
  syncList($("doneList"), done, "done");
  $("waitEmpty").hidden = S.jobs.length > 0;
  $("doneEmpty").hidden = done.length > 0 || !S.jobs.length;
  $("waitSum").textContent = waiting.length ? `${waiting.length} · ${fmt(waiting.reduce((a, j) => a + j.size, 0))}` : "";
  const ok = done.filter((j) => j.state === "done");
  const saved = ok.reduce((a, j) => a + j.size - j.new_size, 0);
  $("doneSum").innerHTML = ok.length ? `saved <b>${fmt(saved)}</b>` : "";
}

function renderSummary() {
  const s = $("summary");
  if (S.running) {
    s.innerHTML = `Pressing <b>${S.runIndex + 1}</b> of <b>${S.runTotal}</b>`;
  } else if (S.jobs.length) {
    const total = S.jobs.reduce((a, j) => a + j.size, 0);
    s.innerHTML = `<b>${S.jobs.length}</b> file${S.jobs.length > 1 ? "s" : ""} · <b>${fmt(total)}</b>`;
  } else {
    s.textContent = "No files loaded";
  }
}

function setBusy() {
  const go = $("go");
  go.classList.toggle("stop", S.running);
  go.querySelector("span").textContent = S.running ? "STOP" : "PRESS";
  go.querySelector("use").setAttribute("href", S.running ? "#i-stop" : "#i-press");
  go.disabled = false;
  for (const id of ["add", "addFolder", "clear", "emptyAdd"]) $(id).disabled = S.running;
  document.querySelectorAll(".strip button, .strip input, .strip select").forEach((c) => { c.disabled = S.running; });
  $("belt").classList.toggle("run", S.running);
}

async function removeJobs(ids) {
  if (S.running || !ids.length) return;
  await api.remove(ids);
  S.jobs = S.jobs.filter((j) => !ids.includes(j.id));
  ids.forEach((i) => S.sel.delete(i));
  if (ids.includes(S.focus)) S.focus = null;
  renderAll();
}

function handleAdded(res) {
  if (!res) return;
  if (res.error) toast(res.error, true);
  (res.added || []).forEach((j) => { upsert(j); S.seen.add("wait" + j.id); });
  if (res.too_big && res.too_big.length) {
    toast(`Over the ${S.maxmb.toLocaleString()} MB limit, skipped: ${res.too_big.slice(0, 3).join(", ")}${res.too_big.length > 3 ? "…" : ""}`, true, 7000);
  } else if (res.none_found) {
    toast("No video, photo or audio files in there.");
  }
  if (res.added && res.added.length) S.focus = res.added[0].id;
  renderAll();
  pumpThumbs();
}

/* ---------------------------------------------------------------- press */

const PLATE = 16;
const HEAD = 26;

function stageJob() {
  if (S.running) {
    const w = S.jobs.find((j) => j.state === "working");
    if (w) return w;
  }
  return S.jobs.find((j) => j.id === S.focus) ||
    S.jobs.find((j) => j.state === "queued") ||
    S.jobs[S.jobs.length - 1] || null;
}

function renderStage() {
  const ch = $("chamber").clientHeight;
  const maxH = Math.max(40, ch - PLATE * 2 - HEAD);
  const slab = $("slab"), top = $("plateTop"), rod = $("rod"), line = $("targetLine"), tag = $("rideTag");
  const j = stageJob();

  const place = (slabH, closed) => {
    slab.style.height = slabH + "px";
    const b = closed ? PLATE + slabH : ch - PLATE - 4;
    top.style.bottom = b + "px";
    rod.style.height = Math.max(4, ch - b - PLATE) + "px";
    tag.style.bottom = b + PLATE + 8 + "px";
  };

  if (!j) {
    slab.style.opacity = "0";
    tag.hidden = true;
    place(0, false);
    line.hidden = true;
    $("readout").className = "readout";
    $("readout").textContent = "—";
    $("capName").textContent = "The press is ready";
    $("capSub").textContent = S.gpu ? `Instant mode uses your ${S.gpu} graphics chip` : "Load the belt to start";
    return;
  }

  const orig = j.size || 1;
  const targeted = j.kind === "Video" || j.kind === "Image";
  const t = targeted ? (S.running && j.state === "working" ? S.runTarget : targetBytes()) : 0;
  const p = S.prog[j.id];
  let v = orig, approx = false, cls = "", sub = "", word = null;

  switch (j.state) {
    case "done":
      v = j.new_size;
      cls = t && v > t ? "bad" : "ok";
      sub = `−${pct(orig, v)}% · was ${fmt(orig)}`;
      break;
    case "working": {
      // Estimate the finished size (smoothed), then shrink toward it with progress.
      // The shown size only ever goes down, so the press never bounces back up.
      const guess = t && t < orig ? t * 0.97 : orig * 0.35;
      let est = S.est[j.id] ?? guess;
      if (p && p.projected) est = est === guess ? p.projected : est * 0.7 + p.projected * 0.3;
      est = Math.min(orig, Math.max(1, est));
      S.est[j.id] = est;
      const fr = p ? p.frac : 0;
      const want = orig - (orig - est) * (1 - Math.pow(1 - fr, 1.6));
      v = Math.min(S.disp[j.id] ?? orig, want);
      S.disp[j.id] = v;
      approx = true;
      sub = p ? `Pressing · ${Math.round(fr * 100)}% · from ${fmt(orig)}` : `Loading · ${fmt(orig)}`;
      break;
    }
    case "skipped": word = "KEPT"; sub = j.message || "Original kept"; break;
    case "error": word = "FAILED"; cls = "bad"; sub = j.message; break;
    case "cancelled": word = "STOPPED"; sub = "Cancelled before it finished"; break;
    default:
      sub = t ? (t < orig ? `Next up · target ${fmt(t)}` : `Already under ${fmt(t)}`) : `Next up · ${S.level === "Maximum" ? "Max" : S.level} pressure`;
  }

  const ratio = Math.max(v / orig, 0.012);
  const slabH = Math.max(5, Math.round(ratio * maxH));
  slab.style.opacity = "1";
  slab.style.setProperty("--gap", (3 + 13 * ratio).toFixed(1) + "px");
  const img = S.thumbs[j.id];
  slab.classList.toggle("has-img", !!img);
  if (img) slab.style.setProperty("--img", `url("${img}")`); else slab.style.removeProperty("--img");
  const thin = slabH < 46;
  slab.classList.toggle("thin", thin);
  const kindIcon = "#" + (KIND_ICON[j.kind] || "i-file");
  $("slabIcon").setAttribute("href", kindIcon);
  $("slabText").textContent = fmt(v);
  tag.hidden = !thin;
  if (thin) {
    $("rideIcon").setAttribute("href", kindIcon);
    $("rideText").innerHTML = (approx ? `<span class="approx">≈ </span>` : "") + fmt(v);
  }
  $("chamber").classList.toggle("live", j.state === "working" && !!p);
  place(slabH, ["working", "done"].includes(j.state));

  line.hidden = !(t && t < orig);
  if (!line.hidden) {
    line.style.bottom = PLATE + (t / orig) * maxH + "px";
    $("targetLabel").textContent = `${fmt(t)} LIMIT`;
  }

  const r = $("readout");
  r.className = "readout " + cls;
  if (word) r.textContent = word;
  else {
    const [num, unit] = parts(v);
    r.innerHTML = (approx ? `<span class="approx">≈</span>` : "") + num + `<small>${unit}</small>`;
  }
  $("capName").textContent = j.name;
  $("capSub").textContent = sub;
}

function settle() {
  for (const id of ["plateTop", "rod"]) {
    const e = $(id);
    e.classList.remove("settle");
    void e.offsetWidth;
    e.classList.add("settle");
  }
}

function renderAll() {
  renderLists();
  renderSummary();
  renderStage();
  setBusy();
}

async function press() {
  if (S.running) {
    $("go").disabled = true;
    await api.cancel();
    return;
  }
  if (!syncTarget()) { toast("Type a number of MB for the target, like 25.", true); $("target").focus(); return; }
  unlockSound();
  const r = await api.start(readSettings());
  if (!r || r.error) { toast((r && r.error) || "Couldn't start.", true); return; }
  S.prog = {}; S.disp = {}; S.est = {};
  r.jobs.forEach((j) => { upsert(j); delete S.doneAt[j.id]; });
  S.running = true;
  S.runTotal = r.jobs.length;
  S.runIndex = 0;
  S.focus = null;
  $("overall").classList.add("on");
  $("overall").firstElementChild.style.width = "0";
  renderAll();
}

/* ---------------------------------------------------------------- share */

function renderQR(rows) {
  const q = $("qr");
  if (!rows) {
    q.className = "qr off";
    q.textContent = S.shareOn ? "QR code unavailable, use the link" : "Start sharing to get a QR code";
    return;
  }
  const n = rows.length;
  let d = "";
  rows.forEach((row, y) => { for (let x = 0; x < n; x++) if (row[x] === "1") d += `M${x} ${y}h1v1h-1z`; });
  q.className = "qr";
  q.innerHTML = `<svg viewBox="0 0 ${n} ${n}" shape-rendering="crispEdges" role="img" aria-label="QR code for the share link"><path d="${d}" fill="#17191b"/></svg>`;
}

function renderShare(st) {
  if (!st) return;
  if (st.error) toast(st.error, true);
  S.shareOn = st.on;
  const list = $("sendList");
  list.replaceChildren();
  if (!st.files.length) list.append(el("div", "none", "No files yet. Add some, or drop them here."));
  for (const f of st.files) {
    const row = el("div", "row");
    const rm = el("button", "iconbtn");
    rm.setAttribute("aria-label", "Stop sending " + f.name);
    rm.append(icon("i-x"));
    rm.onclick = async () => renderShare(await api.share_remove(f.path));
    row.append(el("b", null, f.name), el("span", null, fmt(f.size)), rm);
    list.append(row);
  }
  $("wifiToggle").lastElementChild.textContent = st.on ? "Stop Wi-Fi sharing" : "Start Wi-Fi sharing";
  $("wifiToggle").classList.toggle("yellow", !st.on);
  $("wifiDot").classList.toggle("on", st.on);
  $("wifiState").textContent = st.on ? "On · anyone with the link on this network can connect" : "Off";
  $("link").value = st.url || "";
  $("copyLink").disabled = !st.on;
  renderQR(st.on ? st.qr : null);
  $("recvDir").textContent = st.receive_dir;
  $("recvDir").title = st.receive_dir;
  $("autoAdd").checked = st.auto_add;
  $("gdrive").lastElementChild.textContent = st.gdrive ? "Copy to Google Drive" : "Upload to Google Drive";
}

async function openDrawer() {
  S.drawer = true;
  $("drawer").classList.add("on");
  $("drawer").setAttribute("aria-hidden", "false");
  $("scrim").classList.add("on");
  $("drawer").focus({ preventScroll: true });
  renderShare(await api.share_open([...S.sel]));
}
function closeDrawer() {
  S.drawer = false;
  $("drawer").classList.remove("on");
  $("drawer").setAttribute("aria-hidden", "true");
  $("scrim").classList.remove("on");
  $("share").focus();
}

function logLine(msg) {
  const log = $("log");
  const none = log.querySelector(".none");
  if (none) none.remove();
  const t = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  log.prepend(el("div", null, `${t}  ${msg}`));
  while (log.children.length > 150) log.lastChild.remove();
}

/* --------------------------------------------------------------- events */

const H = {
  job(e) {
    const j = e.job;
    const before = S.jobs.find((x) => x.id === j.id);
    upsert(j);
    if (j.state === "working") {
      S.runIndex = e.index ?? S.runIndex;
      S.runTotal = e.total ?? S.runTotal;
      S.runTarget = e.target || 0;
      S.prog[j.id] = null;
      S.focus = j.id;
    }
    if (FINAL.includes(j.state)) S.doneAt[j.id] = performance.now();
    renderLists();
    renderSummary();
    renderStage();
    if (j.state === "done" && before && before.state === "working") settle();
  },
  progress(e) {
    S.prog[e.id] = { frac: e.frac, projected: e.projected };
    $("overall").firstElementChild.style.width = (e.overall * 100).toFixed(1) + "%";
    renderStage();
  },
  finished(e) {
    S.running = false;
    renderAll();
    $("overall").firstElementChild.style.width = e.cancelled ? $("overall").firstElementChild.style.width : "100%";
    setTimeout(() => $("overall").classList.remove("on"), 1400);
    let msg = e.cancelled ? "Stopped." : "Done.";
    if (e.done) msg += ` ${e.done} file${e.done > 1 ? "s" : ""} pressed, ${fmt(e.before - e.after)} saved (${pct(e.before, e.after)}%).`;
    if (e.failed) msg += ` ${e.failed} failed, see the Done column.`;
    toast(msg, !!e.failed && !e.done, 6000);
    if (!e.cancelled && e.done) playComplete();
  },
  dropped(e) {
    if (S.drawer) api.share_add_paths(e.paths).then(renderShare);
    else api.add_paths(e.paths).then(handleAdded);
  },
  "jobs-added"(e) { e.jobs.forEach(upsert); renderAll(); pumpThumbs(); },
  "share-log"(e) { logLine(e.msg); },
  "share-hint"(e) { $("otherHint").textContent = e.msg; },
};
window.condenser = { onEvent: (e) => (H[e.type] || (() => {}))(e) };

/* ----------------------------------------------------------------- wire */

function wire() {
  $("target").addEventListener("input", () => { syncTarget(); renderStage(); saveSoon(); });
  document.querySelectorAll(".chip").forEach((c) => c.addEventListener("click", () => {
    $("target").value = c.dataset.mb;
    syncTarget(); renderStage(); saveSoon();
  }));
  document.querySelectorAll("#level button").forEach((b) => b.addEventListener("click", () => { setLevel(b.dataset.v); renderStage(); saveSoon(); }));
  document.querySelectorAll("#speed button").forEach((b) => b.addEventListener("click", () => { setSpeed(b.dataset.v); saveSoon(); }));
  const arrows = (id, order, set) => $(id).addEventListener("keydown", (e) => {
    const cur = id === "level" ? S.level : S.speed;
    const i = order.indexOf(cur);
    const n = e.key === "ArrowRight" ? i + 1 : e.key === "ArrowLeft" ? i - 1 : -9;
    if (n >= 0 && n < order.length) { set(order[n]); document.querySelector(`#${id} [data-v="${order[n]}"]`).focus(); saveSoon(); renderStage(); }
  });
  arrows("level", ["Light", "Balanced", "Maximum"], setLevel);
  arrows("speed", ["instant", "best"], setSpeed);
  for (const id of ["codec", "res", "imgfmt", "fps"]) $(id).addEventListener("change", saveSoon);
  $("outdir").onclick = async () => setOutDir(await api.choose_out_dir());
  $("outreset").onclick = async () => setOutDir(await api.reset_out_dir());

  const add = async () => handleAdded(await api.pick_files());
  $("add").onclick = add;
  $("emptyAdd").onclick = add;
  $("addFolder").onclick = async () => handleAdded(await api.pick_folder());
  $("clear").onclick = async () => {
    if (S.running || !S.jobs.length) return;
    await api.clear();
    S.jobs = []; S.sel.clear(); S.focus = null; S.prog = {}; S.doneAt = {};
    renderAll();
  };
  $("go").onclick = press;
  $("share").onclick = openDrawer;

  for (const id of ["waitList", "doneList"]) {
    const ul = $(id);
    ul.addEventListener("click", (e) => {
      const li = e.target.closest(".item");
      if (!li) return;
      const jid = li.dataset.id;
      if (e.ctrlKey || e.metaKey) S.sel.has(jid) ? S.sel.delete(jid) : S.sel.add(jid);
      else { S.sel.clear(); S.sel.add(jid); }
      if (!S.running) S.focus = jid;
      renderLists();
      renderStage();
    });
    ul.addEventListener("dblclick", (e) => { const li = e.target.closest(".item"); if (li) api.reveal(li.dataset.id); });
    ul.addEventListener("keydown", (e) => {
      const li = e.target.closest(".item");
      if (!li) return;
      if (e.key === "Enter") api.reveal(li.dataset.id);
      if (e.key === "Delete" && id === "waitList") removeJobs(S.sel.size ? [...S.sel].filter((x) => S.jobs.find((j) => j.id === x && j.state === "queued")) : [li.dataset.id]);
    });
  }

  $("drawerClose").onclick = closeDrawer;
  $("scrim").onclick = closeDrawer;
  $("sendAdd").onclick = async () => renderShare(await api.share_pick());
  $("wifiToggle").onclick = async () => {
    $("wifiToggle").disabled = true;
    renderShare(await api.share_toggle());
    $("wifiToggle").disabled = false;
  };
  $("copyLink").onclick = async () => toast((await api.copy($("link").value)) ? "Link copied." : "Couldn't copy the link.");
  $("recvOpen").onclick = () => api.open_received();
  $("recvChange").onclick = async () => renderShare(await api.change_received());
  $("autoAdd").onchange = () => api.save_settings({ auto_add: $("autoAdd").checked });
  $("bt").onclick = async () => { const r = await api.bluetooth(); r.error ? toast(r.error, true) : ($("otherHint").textContent = r.msg); };
  $("gdrive").onclick = async () => { const r = await api.google_drive(); r.error ? toast(r.error, true) : ($("otherHint").textContent = r.msg); };

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && S.drawer) closeDrawer();
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "o" && !S.running) { e.preventDefault(); add(); }
  });

  let depth = 0;
  const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
  const veil = (on) => {
    $("dropText").textContent = S.drawer ? "Drop to send" : S.running ? "Wait for the press to finish" : "Drop to load the belt";
    $("dropveil").classList.toggle("on", on);
    const load = on && !S.drawer && !S.running;
    $("machine").classList.toggle("hot", load);
    document.querySelector(".col.waiting").classList.toggle("hot", load);
  };
  window.addEventListener("dragenter", (e) => { if (!hasFiles(e)) return; e.preventDefault(); depth++; veil(true); });
  window.addEventListener("dragover", (e) => { if (hasFiles(e)) e.preventDefault(); });
  window.addEventListener("dragleave", () => { depth = Math.max(0, depth - 1); if (!depth) veil(false); });
  window.addEventListener("drop", (e) => { e.preventDefault(); depth = 0; veil(false); });

  const strip = document.querySelector(".strip");
  new ResizeObserver(() => {
    document.documentElement.style.setProperty("--strip-h", strip.offsetHeight + "px");
    renderStage();
  }).observe(strip);
  new ResizeObserver(() => renderStage()).observe($("chamber"));
}

async function init() {
  api = window.pywebview.api;
  const st = await api.get_state();
  S.maxmb = st.max_mb;
  S.gpu = st.gpu;
  if (st.platform === "mac") {
    document.body.classList.add("mac");
    $("add").title = "Add files (⌘O)";
    $("bt").innerHTML = '<svg class="i"><use href="#i-share"/></svg>AirDrop';
    $("netHint").textContent = "If your Mac asks to allow incoming connections, click Allow.";
  }
  $("maxmb").textContent = st.max_mb.toLocaleString();
  const s = st.settings;
  $("target").value = s.target_mb || "";
  setLevel(s.level || "Balanced");
  setSpeed(s.speed || "instant");
  $("codec").value = s.codec || "libx264";
  $("res").value = s.max_res === "auto" ? "auto" : s.max_res ? String(s.max_res) : "";
  $("imgfmt").value = s.img_format || "auto";
  $("fps").checked = !!s.fps_cap;
  setOutDir(s.out_dir);
  syncTarget();
  S.jobs = st.jobs;
  S.running = st.running;
  S.jobs.forEach((j) => S.seen.add("wait" + j.id));
  renderAll();
  pumpThumbs();
  if (!st.ffmpeg) toast("ffmpeg is missing, so videos and audio can't be pressed. Photos and other files still work.", true, 10000);
}

wire();
setLevel("Balanced");
setSpeed("instant");
renderStage();
if (window.pywebview && window.pywebview.api) init();
else window.addEventListener("pywebviewready", init);
