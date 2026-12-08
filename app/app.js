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
  instant: "One fast pass{gpu}. Small targets get two careful passes on the CPU instead, so they still look good.",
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
function playComplete(force) {
  if (!force && S.prefs && !S.prefs.sound) return;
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
function targetValid() { const r = targetRaw(); return r === "" || /^\d+(\.\d+)?\s*(kb|mb|gb)?$/i.test(r) && parseFloat(r) > 0; }
function targetUnit() { const m = targetRaw().match(/(kb|mb|gb)$/i); return m ? m[1].toUpperCase() : $("unit").value; }
function targetBytes() { return targetValid() && targetRaw() ? parseFloat(targetRaw()) * UNIT_BYTES[targetUnit()] : 0; }

function readSettings() {
  const res = $("res").value;
  return {
    target_mb: targetRaw(),
    target_unit: $("unit").value,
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
  const mb = $("unit").value === "MB" || v === "";
  document.querySelectorAll(".chip").forEach((c) => c.setAttribute("aria-pressed", String(mb && c.dataset.mb === v)));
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
  if (thumbBusy || !api || !S.prefs.thumbs) return;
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
  const url = S.prefs.thumbs ? S.thumbs[id] : null;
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
  const tu = S.prefs.thumbs ? S.thumbs[j.id] : null;
  th.style.backgroundImage = tu ? `url("${tu}")` : "";
  th.classList.toggle("has-img", !!tu);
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
  const img = S.prefs.thumbs ? S.thumbs[j.id] : null;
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
  if (!syncTarget()) { toast("Type a number for the target, like 25.", true); $("target").focus(); return; }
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
    q.textContent = S.shareOn ? "QR code unavailable, use the link" : "";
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
  $("wifiToggle").lastElementChild.textContent = st.on ? "Stop sharing" : "Get a share code";
  $("wifiToggle").classList.toggle("yellow", !st.on);
  $("codeCard").hidden = !st.on;
  $("linkRow").hidden = !st.on;
  $("bigCode").textContent = st.code || "";
  $("baseAddr").textContent = (st.base || "").replace(/^http:\/\//, "");
  $("link").value = st.url || "";
  renderQR(st.on ? st.qr : null);
  for (const id of ["recvDir", "recvDir2"]) { $(id).textContent = st.receive_dir; $(id).title = st.receive_dir; }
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

/* -------------------------------------------------------------- receive */

function setTab(which) {
  const send = which === "send";
  $("tabSend").setAttribute("aria-selected", String(send));
  $("tabRecv").setAttribute("aria-selected", String(!send));
  $("paneSend").hidden = !send;
  $("paneRecv").hidden = send;
  if (!send) setTimeout(() => $("recvCode").focus(), 50);
}

function tidyCode(input) {
  const d = input.value.replace(/\D/g, "").slice(0, 6);
  input.value = d.length > 3 ? d.slice(0, 3) + " " + d.slice(3) : d;
  return d;
}

async function findCode() {
  const code = tidyCode($("recvCode"));
  $("recvCode").classList.remove("bad");
  if (code.length !== 6) { $("recvStatus").textContent = "The code has 6 digits."; $("recvCode").classList.add("bad"); return; }
  $("recvFind").disabled = true;
  $("recvStatus").textContent = "Looking for that code on this Wi-Fi…";
  const r = await api.receive_find(code);
  $("recvFind").disabled = false;
  if (r.error) {
    $("recvStatus").textContent = r.error;
    $("recvCode").classList.add("bad");
    return;
  }
  $("recvStatus").textContent = `Connected to ${r.host}.`;
  renderRecv(r);
}

function renderRecv(r) {
  S.recv = r;
  $("recvResult").hidden = false;
  $("recvFrom").textContent = `From ${r.host} · ${r.files.length} file${r.files.length === 1 ? "" : "s"}`;
  $("recvAll").hidden = r.files.length < 2;
  const grid = $("recvGrid");
  grid.replaceChildren();
  if (!r.files.length) grid.append(el("p", "hint", "Nothing is shared yet. Ask them to add files, then press Find again."));
  for (const f of r.files) {
    const card = el("div", "rcard");
    card.dataset.id = f.id;
    const pic = el("div", "pic");
    if (f.thumb) pic.style.backgroundImage = `url("${f.thumb}")`;
    else pic.append(icon(KIND_ICON[f.kind] || "i-file"));
    if (f.kind === "Video") pic.append(el("span", "tag", "VIDEO"));
    const meta = el("div", "meta");
    const b = el("b", null, f.name);
    b.title = f.name;
    const btn = el("button", "btn small");
    btn.append(icon("i-press"), document.createTextNode("Download"));
    btn.onclick = () => (card.dataset.path ? api.receive_reveal(card.dataset.path) : downloadIds([f.id]));
    meta.append(b, el("span", "sz", fmt(f.size)), btn);
    card.append(pic, meta);
    grid.append(card);
  }
}

function downloadIds(ids) {
  ids = ids.filter((id) => { const c = recvCard(id); return c && !c.dataset.path && !c.classList.contains("working"); });
  if (!ids.length) return;
  ids.forEach((id) => setRecvCard(id, { state: "working", frac: 0 }));
  api.receive_download(ids);
}

function recvCard(id) { return $("recvGrid").querySelector(`.rcard[data-id="${id}"]`); }

function setRecvCard(id, e) {
  const card = recvCard(id);
  if (!card) return;
  const meta = card.querySelector(".meta");
  meta.querySelector(".err")?.remove();
  let bar = meta.querySelector(".bar");
  const btn = meta.querySelector(".btn");
  card.classList.toggle("working", e.state === "working");
  if (e.state === "working") {
    if (!bar) { bar = el("div", "bar"); bar.append(el("i")); meta.append(bar); }
    btn.hidden = true;
    bar.firstChild.style.width = `${Math.round((e.frac || 0) * 100)}%`;
    return;
  }
  bar?.remove();
  btn.hidden = false;
  if (e.state === "done") {
    card.classList.add("done");
    card.dataset.path = e.path;
    btn.replaceChildren(icon("i-open"), document.createTextNode("Show"));
  } else {
    meta.append(el("span", "err", "Failed: " + (e.message || "try again")));
  }
}

/* --------------------------------------------------------------- update */

async function checkUpdate() {
  try {
    const u = await api.check_update();
    if (u.available) showUpdate(u);
  } catch (_) {}
}
function showUpdate(u) {
  {
    S.update = u;
    $("updateText").textContent = `Update to ${u.latest}`;
    $("updateBtn").title = `You have ${u.current}. Click to install ${u.latest}; Condenser restarts by itself.`;
    $("updateBtn").hidden = false;
  }
}

async function installUpdate() {
  $("updateBtn").disabled = true;
  $("updateText").textContent = "Updating…";
  const r = await api.install_update();
  if (r.error) {
    toast(r.error, true, 7000);
    $("updateBtn").disabled = false;
    $("updateText").textContent = `Update to ${S.update.latest}`;
  }
}

/* ---------------------------------------------------------------- prefs */

const PREF_DEFAULTS = {
  sound: true, volume: 70, accent: "yellow", ui_scale: 100, motion: "full",
  tips: true, tip_delay: 600, suffix: "_condensed", open_when_done: false,
  thumbs: true, confirm_clear: true, auto_update: true, guide_done: false,
};
const ACCENTS = {
  yellow: ["#ffc400", "#ffd23f", "#2b2a22", "#343225", "rgba(255,196,0,.2)"],
  orange: ["#ff7a1a", "#ff9447", "#2d2620", "#382d24", "rgba(255,122,26,.22)"],
  lime: ["#a3e635", "#bbf05f", "#262a20", "#2e3424", "rgba(163,230,53,.2)"],
  cyan: ["#22d3ee", "#5fe0f3", "#1f292b", "#243336", "rgba(34,211,238,.2)"],
  pink: ["#ff5fa2", "#ff85b8", "#2c2227", "#372a30", "rgba(255,95,162,.22)"],
};
S.prefs = { ...PREF_DEFAULTS };

function applyPrefs() {
  const p = S.prefs, root = document.documentElement.style;
  const a = ACCENTS[p.accent] || ACCENTS.yellow;
  root.setProperty("--yellow", a[0]); root.setProperty("--yellow-hi", a[1]);
  root.setProperty("--yellow-tint", a[2]); root.setProperty("--yellow-tint-hi", a[3]); root.setProperty("--yellow-glow", a[4]);
  document.documentElement.style.zoom = p.ui_scale === 100 ? "" : String(p.ui_scale / 100);
  document.body.classList.toggle("calm", p.motion === "calm");
  completeSound.volume = Math.max(0, Math.min(1, p.volume / 100));
}
let prefT;
function setPref(k, v) {
  S.prefs[k] = v;
  applyPrefs();
  clearTimeout(prefT);
  prefT = setTimeout(() => api && api.save_settings({ prefs: S.prefs }), 250);
}

/* ------------------------------------------------------- control panel */

const KNOB_SWEEP = 270;
function knobFmt(k, v) { return k.dataset.fmt === "sec" ? (v / 1000).toFixed(1) + " s" : v + "%"; }
function paintKnob(k) {
  const min = +k.dataset.min, max = +k.dataset.max, v = S.prefs[k.dataset.pref];
  const f = (v - min) / (max - min);
  const cap = k.querySelector(".knob-cap");
  cap.style.setProperty("--a", (-135 + f * KNOB_SWEEP).toFixed(1) + "deg");
  cap.style.setProperty("--sweep", (f * KNOB_SWEEP).toFixed(1) + "deg");
  k.querySelector("output").textContent = knobFmt(k, v);
  k.setAttribute("aria-valuemin", min); k.setAttribute("aria-valuemax", max);
  k.setAttribute("aria-valuenow", v); k.setAttribute("aria-valuetext", knobFmt(k, v));
}
function turnKnob(k, v) {
  const min = +k.dataset.min, max = +k.dataset.max, step = +k.dataset.step;
  v = Math.max(min, Math.min(max, Math.round(v / step) * step));
  if (v === S.prefs[k.dataset.pref]) return;
  setPref(k.dataset.pref, v);
  paintKnob(k);
}
function wireKnob(k) {
  const step = () => +k.dataset.step;
  let startY = 0, startV = 0;
  k.addEventListener("pointerdown", (e) => {
    k.setPointerCapture(e.pointerId); k.focus();
    startY = e.clientY; startV = S.prefs[k.dataset.pref];
  });
  k.addEventListener("pointermove", (e) => {
    if (!k.hasPointerCapture(e.pointerId)) return;
    const range = +k.dataset.max - +k.dataset.min;
    turnKnob(k, startV + ((startY - e.clientY) / 160) * range);   // 160 px of drag = full turn
  });
  k.addEventListener("wheel", (e) => { e.preventDefault(); turnKnob(k, S.prefs[k.dataset.pref] + (e.deltaY < 0 ? step() : -step())); }, { passive: false });
  k.addEventListener("keydown", (e) => {
    const v = S.prefs[k.dataset.pref];
    const map = { ArrowUp: v + step(), ArrowRight: v + step(), ArrowDown: v - step(), ArrowLeft: v - step(),
      PageUp: v + step() * 3, PageDown: v - step() * 3, Home: +k.dataset.min, End: +k.dataset.max };
    if (e.key in map) { e.preventDefault(); turnKnob(k, map[e.key]); }
  });
}
function paintRocker(r) {
  const v = S.prefs[r.dataset.pref];
  const on = r.dataset.on ? v === r.dataset.on : !!v;
  r.setAttribute("aria-checked", String(on));
}
function suffixExample() {
  const sfx = $("cpSuffix").value.replace(/[<>:"/\\|?*\x00-\x1f]/g, "").trim() || PREF_DEFAULTS.suffix;
  $("cpSuffixEg").replaceChildren(document.createTextNode("Like "), el("b", null, `holiday${sfx}.mp4`));
  return sfx;
}
function paintPanel() {
  document.querySelectorAll(".cpanel .rocker").forEach(paintRocker);
  document.querySelectorAll(".cpanel .knob").forEach(paintKnob);
  document.querySelectorAll(".lamps button").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.v === S.prefs.accent)));
  $("cpSuffix").value = S.prefs.suffix;
  suffixExample();
}
let cpReturn = null;
function openPanel() {
  cpReturn = document.activeElement;
  paintPanel();
  $("cpVeil").hidden = false;
  requestAnimationFrame(() => $("cpVeil").classList.add("on"));
  $("cpanel").focus({ preventScroll: true });
}
function closePanel() {
  $("cpVeil").classList.remove("on");
  setTimeout(() => { $("cpVeil").hidden = true; }, S.prefs.motion === "calm" ? 0 : 200);
  (cpReturn || $("settingsBtn")).focus?.();
}
function wirePanel() {
  $("settingsBtn").onclick = openPanel;
  $("cpClose").onclick = closePanel;
  $("cpVeil").addEventListener("mousedown", (e) => { if (e.target === $("cpVeil")) closePanel(); });
  document.querySelectorAll(".cpanel .rocker").forEach((r) => {
    r.onclick = () => {
      const on = r.getAttribute("aria-checked") !== "true";
      setPref(r.dataset.pref, r.dataset.on ? (on ? r.dataset.on : r.dataset.off) : on);
      paintRocker(r);
      if (r.dataset.pref === "thumbs") { renderAll(); renderStage(); if (on) pumpThumbs(); }
      if (r.dataset.pref === "auto_update" && on) checkUpdate();
    };
  });
  document.querySelectorAll(".cpanel .knob").forEach(wireKnob);
  const lamps = [...document.querySelectorAll(".lamps button")];
  lamps.forEach((b, i) => {
    b.onclick = () => { setPref("accent", b.dataset.v); paintPanel(); };
    b.onkeydown = (e) => {
      const d = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : e.key === "ArrowLeft" || e.key === "ArrowUp" ? -1 : 0;
      if (d) { e.preventDefault(); const n = lamps[(i + d + lamps.length) % lamps.length]; n.click(); n.focus(); }
    };
  });
  $("cpSuffix").oninput = () => { setPref("suffix", suffixExample()); };
  $("cpTestSound").onclick = () => { if (!S.prefs.sound) toast("The finish sound is switched off."); else playComplete(true); };
  $("cpReplay").onclick = () => { closePanel(); setTimeout(() => startTour(), 220); };
  $("cpCheck").onclick = async () => {
    $("cpCheckMsg").textContent = "Checking…";
    const u = await api.check_update();
    if (u.available) { showUpdate(u); $("cpCheckMsg").textContent = `Version ${u.latest} is ready. Use the Update button at the bottom.`; }
    else if (u.offline) $("cpCheckMsg").textContent = "Couldn't reach GitHub. Check your internet connection.";
    else if (u.current === "dev") $("cpCheckMsg").textContent = "This copy runs from source, so it doesn't update itself.";
    else $("cpCheckMsg").textContent = `You're up to date (${u.current}).`;
  };
  $("cpanel").addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.stopPropagation(); closePanel(); }
    if (e.key === "Tab") {   // keep focus inside the panel
      const f = [...$("cpanel").querySelectorAll("button, [tabindex='0'], input")].filter((x) => !x.disabled && x.offsetParent);
      if (!f.length) return;
      if (e.shiftKey && document.activeElement === f[0]) { e.preventDefault(); f[f.length - 1].focus(); }
      else if (!e.shiftKey && document.activeElement === f[f.length - 1]) { e.preventDefault(); f[0].focus(); }
    }
  });
}

/* -------------------------------------------------------------- tutorial */

const TOUR = [
  { t: "Welcome to Condenser", x: "It shrinks videos, photos and music so they fit anywhere you need to send them. This tour takes about 30 seconds." },
  { sel: [".grp.target"], t: "Pick a size limit", x: "Type a size, or tap a common one like 25. Switch between KB, MB and GB with the unit button. Off just makes files smaller." },
  { sel: ["#level", "#speed"], t: "Pressure and speed", x: "Pressure trades size for quality. Instant uses your graphics chip and finishes in seconds; small targets get two careful passes so they stay sharp. Best quality takes longer." },
  { sel: [".col.waiting"], t: "Load the belt", x: "Drop files anywhere on the window, or use Add files. Videos, photos, audio and anything else, up to 5,000 MB each." },
  { sel: ["#go"], t: "Press", x: "Finished files land in Done, saved next to the originals with a name ending. Your originals are never touched." },
  { sel: ["#share"], t: "Share by code", x: "Get a 6-digit code. Phones scan the QR code; another computer types the code in Share › Receive." },
  { sel: ["#settingsBtn"], t: "Make it yours", x: "Sounds, colours, these explainers and this tutorial live in Settings. Hover over any button for a moment to see what it does." },
];
const T = { i: 0, on: false, ret: null };

function tourRect(step) {
  if (!step.sel) return null;
  const rs = step.sel.map((s) => document.querySelector(s)?.getBoundingClientRect()).filter((r) => r && r.width);
  if (!rs.length) return null;
  const l = Math.min(...rs.map((r) => r.left)), t = Math.min(...rs.map((r) => r.top));
  const r = Math.max(...rs.map((r) => r.right)), b = Math.max(...rs.map((r) => r.bottom));
  return { left: l, top: t, width: r - l, height: b - t };
}
function placeTour() {
  const step = TOUR[T.i], hole = $("tourHole"), card = $("tourCard");
  const vw = window.innerWidth, vh = window.innerHeight, pad = 8;
  const r = tourRect(step);
  if (r) {
    Object.assign(hole.style, { left: r.left - pad + "px", top: r.top - pad + "px", width: r.width + pad * 2 + "px", height: r.height + pad * 2 + "px", borderRadius: "10px" });
  } else {
    Object.assign(hole.style, { left: vw / 2 + "px", top: vh / 2 + "px", width: "0px", height: "0px", borderRadius: "50%" });
  }
  const cw = card.offsetWidth, ch = card.offsetHeight, gap = 18;
  let x, y;
  if (!r) { x = (vw - cw) / 2; y = (vh - ch) / 2; }
  else if (r.top + r.height + pad + gap + ch < vh - 12) { x = r.left + r.width / 2 - cw / 2; y = r.top + r.height + pad + gap; }
  else if (r.top - pad - gap - ch > 12) { x = r.left + r.width / 2 - cw / 2; y = r.top - pad - gap - ch; }
  else if (r.left + r.width + pad + gap + cw < vw - 12) { x = r.left + r.width + pad + gap; y = r.top + r.height / 2 - ch / 2; }
  else { x = r.left - pad - gap - cw; y = r.top + r.height / 2 - ch / 2; }
  card.style.left = Math.max(12, Math.min(vw - cw - 12, x)) + "px";
  card.style.top = Math.max(12, Math.min(vh - ch - 12, y)) + "px";
}
function showTourStep(i) {
  T.i = Math.max(0, Math.min(TOUR.length - 1, i));
  const step = TOUR[T.i];
  $("tourStep").textContent = `${T.i + 1} / ${TOUR.length}`;
  $("tourTitle").textContent = step.t;
  $("tourText").textContent = step.x;
  $("tourBack").hidden = T.i === 0;
  $("tourNext").textContent = T.i === TOUR.length - 1 ? "Done" : T.i === 0 ? "Show me" : "Next";
  $("tourDots").replaceChildren(...TOUR.map((_, n) => el("i", n === T.i ? "on" : null)));
  placeTour();
  $("tourNext").focus({ preventScroll: true });
}
function startTour() {
  if (S.drawer) closeDrawer();
  hideTip();
  T.on = true; T.ret = document.activeElement;
  $("tour").hidden = false;
  showTourStep(0);
}
function endTour() {
  T.on = false;
  $("tour").hidden = true;
  if (!S.prefs.guide_done) setPref("guide_done", true);
  T.ret?.focus?.();
}
function wireTour() {
  $("tourNext").onclick = () => (T.i === TOUR.length - 1 ? endTour() : showTourStep(T.i + 1));
  $("tourBack").onclick = () => showTourStep(T.i - 1);
  $("tourSkip").onclick = endTour;
  $("tour").addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.stopPropagation(); endTour(); }
    else if (e.key === "ArrowRight") $("tourNext").click();
    else if (e.key === "ArrowLeft" && T.i > 0) showTourStep(T.i - 1);
    else if (e.key === "Tab") {
      const f = ["tourSkip", "tourBack", "tourNext"].map($).filter((b) => !b.hidden);
      const i = f.indexOf(document.activeElement);
      e.preventDefault(); f[(i + (e.shiftKey ? -1 : 1) + f.length) % f.length].focus();
    }
  });
  window.addEventListener("resize", () => T.on && placeTour());
}

/* ------------------------------------------------------- hover explainers */

const TIPS = {
  "#targetBox": "Videos and photos are pressed to land just under this size. Leave it Off to just make them smaller.",
  "#unit": "Switch the target between KB, MB and GB.",
  '.chip[data-mb="10"]': "10 MB: Discord without Nitro",
  '.chip[data-mb="25"]': "25 MB: most email attachments",
  '.chip[data-mb="50"]': "50 MB: Discord Nitro Basic",
  '.chip[data-mb="100"]': "100 MB: big uploads that still send quickly",
  '.chip[data-mb="500"]': "500 MB: Discord Nitro",
  '.chip[data-mb=""]': "No limit. Files just get smaller, using Pressure.",
  '#level [data-v="Light"]': "Best quality, smaller savings",
  '#level [data-v="Balanced"]': "Good quality, big savings",
  '#level [data-v="Maximum"]': "Smallest files, some visible quality loss",
  '#speed [data-v="instant"]': "One fast pass on your graphics chip. When the target is small, the CPU takes two careful passes so it still looks good.",
  '#speed [data-v="best"]': "Two careful passes on the processor. A bit sharper, much slower.",
  "#codec": "Auto uses H.264, which plays on everything, and switches to H.265 when the target is tight: it looks far better at small sizes. A few older Windows PCs need a free add-on for H.265.",
  "#res": "Auto lowers the resolution only when that's needed to hit the target.",
  "#imgfmt": "Auto keeps photos as JPEG and screenshots as PNG. WebP and AVIF are smaller, but not every app opens them.",
  ".switch:has(#fps)": "60 fps video takes a lot of space. Capping at 30 saves plenty and still looks smooth.",
  "#outdir": "Where pressed files go. Normally right next to the originals.",
  "#add": "Add files to the belt (Ctrl+O)",
  "#addFolder": "Add every video, photo and song in a folder",
  "#share": "Send files to phones and computers on your Wi-Fi, by code",
  "#clear": "Empty the belt. Your files stay where they are.",
  "#go": "Press everything waiting on the belt",
  "#settingsBtn": "Settings: sounds, colours, explainers, the tutorial and updates",
  "#wifiToggle": "Make a 6-digit code that lets devices on this Wi-Fi see these files",
  "#recvAll": "Download every file into your Received folder",
  "#gdrive": "Copy the files into Google Drive, or open Drive in your browser",
};
const TIP = { el: null, timer: 0, x: 0, y: 0, cx: 0, cy: 0, raf: 0, on: false };

function tipTarget(node) {
  const t = node?.closest?.("[data-tip], [title]");
  return t && !t.disabled && (t.dataset.tip || t.title) ? t : null;
}
function hideTip() {
  clearTimeout(TIP.timer);
  TIP.on = false; TIP.el = null;
  $("tip").classList.remove("on");
  cancelAnimationFrame(TIP.raf); TIP.raf = 0;
}
function tipFrame() {
  const tip = $("tip");
  const w = tip.offsetWidth, h = tip.offsetHeight, vw = window.innerWidth, vh = window.innerHeight;
  let tx = TIP.x + 16, ty = TIP.y + 20;
  if (tx + w > vw - 8) tx = TIP.x - w - 12;
  if (ty + h > vh - 8) ty = TIP.y - h - 12;
  const calm = S.prefs.motion === "calm" || matchMedia("(prefers-reduced-motion: reduce)").matches;
  const k = calm ? 1 : 0.2;   // ease toward the cursor: it trails, then settles
  TIP.cx += (tx - TIP.cx) * k; TIP.cy += (ty - TIP.cy) * k;
  tip.style.transform = `translate3d(${TIP.cx.toFixed(1)}px, ${TIP.cy.toFixed(1)}px, 0)`;
  TIP.raf = TIP.on && (Math.abs(tx - TIP.cx) > 0.3 || Math.abs(ty - TIP.cy) > 0.3) ? requestAnimationFrame(tipFrame) : 0;
}
function kickTip() { if (TIP.on && !TIP.raf) TIP.raf = requestAnimationFrame(tipFrame); }
function wireTips() {
  for (const [sel, text] of Object.entries(TIPS)) document.querySelectorAll(sel).forEach((n) => { n.dataset.tip = text; });
  document.addEventListener("mouseover", (e) => {
    if (!S.prefs.tips || T.on) return;
    const t = tipTarget(e.target);
    if (t === TIP.el) return;
    hideTip();
    if (!t) return;
    if (t.title) { t.dataset.tip = t.title; t.removeAttribute("title"); }   // ours instead of the browser's
    TIP.el = t;
    TIP.timer = setTimeout(() => {
      if (TIP.el !== t) return;
      $("tip").textContent = t.dataset.tip;
      TIP.on = true;
      const w = $("tip").offsetWidth;
      TIP.cx = Math.min(TIP.x + 16, window.innerWidth - w - 8); TIP.cy = TIP.y + 20;
      tipFrame();
      $("tip").classList.add("on");
    }, S.prefs.tip_delay);
  });
  document.addEventListener("mousemove", (e) => { TIP.x = e.clientX; TIP.y = e.clientY; kickTip(); }, { passive: true });
  for (const ev of ["mousedown", "wheel", "keydown", "blur"]) window.addEventListener(ev, hideTip, { passive: true });
  document.addEventListener("mouseleave", hideTip);
}

/* ------------------------------------------------------------- target unit */

const UNIT_BYTES = { KB: 1024, MB: MiB, GB: 1024 * MiB };
function setUnit(u) { if (UNIT_BYTES[u]) $("unit").value = u; }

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
    if (!e.cancelled && e.done && S.prefs.open_when_done) api.reveal_outputs();
  },
  dropped(e) {
    if (S.drawer) api.share_add_paths(e.paths).then(renderShare);
    else api.add_paths(e.paths).then(handleAdded);
  },
  "jobs-added"(e) { e.jobs.forEach(upsert); renderAll(); pumpThumbs(); },
  "share-log"(e) { logLine(e.msg); },
  "share-hint"(e) { $("otherHint").textContent = e.msg; },
  recv(e) { setRecvCard(e.id, e); },
  update(e) {
    if (e.stage === "download") $("updateText").textContent = `Downloading ${Math.round(e.frac * 100)}%`;
    else if (e.stage === "unpack") $("updateText").textContent = "Installing…";
    else if (e.stage === "restart") $("updateText").textContent = "Restarting…";
    else if (e.stage === "error") {
      toast(`Couldn't update: ${e.message}`, true, 8000);
      $("updateBtn").disabled = false;
      $("updateText").textContent = `Update to ${S.update ? S.update.latest : ""}`;
    }
  },
};
window.condenser = { onEvent: (e) => (H[e.type] || (() => {}))(e) };

/* ----------------------------------------------------------------- wire */

function wire() {
  $("target").addEventListener("input", () => {
    const m = $("target").value.match(/^\s*(\d+(?:\.\d+)?)\s*(kb|mb|gb)\s*$/i);   // typed "2gb": move the unit over
    if (m) { $("target").value = m[1]; setUnit(m[2].toUpperCase()); }
    syncTarget(); renderStage(); saveSoon();
  });
  $("unit").addEventListener("change", () => { syncTarget(); renderStage(); saveSoon(); });
  document.querySelectorAll(".chip").forEach((c) => c.addEventListener("click", () => {
    $("target").value = c.dataset.mb;
    if (c.dataset.mb) setUnit("MB");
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
    const b = $("clear");
    clearTimeout(b._t);
    if (S.prefs.confirm_clear && !b.classList.contains("sure")) {
      b.classList.add("sure"); b.textContent = "Sure?";
      b._t = setTimeout(() => { b.classList.remove("sure"); b.textContent = "Clear"; }, 3000);
      return;
    }
    b.classList.remove("sure"); b.textContent = "Clear";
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
  $("tabSend").onclick = () => setTab("send");
  $("tabRecv").onclick = () => setTab("recv");
  for (const t of ["tabSend", "tabRecv"]) $(t).onkeydown = (e) => {
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") { const o = t === "tabSend" ? "recv" : "send"; setTab(o); $(o === "send" ? "tabSend" : "tabRecv").focus(); }
  };
  $("recvCode").oninput = () => { $("recvCode").classList.remove("bad"); if (tidyCode($("recvCode")).length === 6) findCode(); };
  $("recvForm").onsubmit = (e) => { e.preventDefault(); findCode(); };
  $("recvAll").onclick = () => downloadIds((S.recv?.files || []).map((f) => f.id));
  $("recvOpen2").onclick = () => api.open_received();
  $("updateBtn").onclick = installUpdate;
  $("copyLink").onclick = async () => toast((await api.copy($("link").value)) ? "Link copied." : "Couldn't copy the link.");
  $("recvOpen").onclick = () => api.open_received();
  $("recvChange").onclick = async () => renderShare(await api.change_received());
  $("autoAdd").onchange = () => api.save_settings({ auto_add: $("autoAdd").checked });
  $("bt").onclick = async () => { const r = await api.bluetooth(); r.error ? toast(r.error, true) : ($("otherHint").textContent = r.msg); };
  $("gdrive").onclick = async () => { const r = await api.google_drive(); r.error ? toast(r.error, true) : ($("otherHint").textContent = r.msg); };

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && S.drawer) closeDrawer();
    if ((e.ctrlKey || e.metaKey) && e.key === "," && !T.on) { e.preventDefault(); openPanel(); }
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
  $("codec").value = s.codec || "auto";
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
  setUnit(s.target_unit || "MB");
  syncTarget();
  S.prefs = { ...PREF_DEFAULTS, ...(s.prefs || {}) };
  applyPrefs();
  $("cpVersion").textContent = `CONDENSER ${st.version || "dev"}`;
  $("cpInstalled").textContent = st.version || "dev";
  renderAll(); renderStage();
  pumpThumbs();
  if (!S.prefs.guide_done) setTimeout(startTour, 600);
  setTimeout(() => S.prefs.auto_update && checkUpdate(), 4000);
  setInterval(() => S.prefs.auto_update && checkUpdate(), 6 * 3600 * 1000);
  if (!st.ffmpeg) toast("ffmpeg is missing, so videos and audio can't be pressed. Photos and other files still work.", true, 10000);
}

wire();
wirePanel();
wireTour();
wireTips();
setLevel("Balanced");
setSpeed("instant");
renderStage();
if (window.pywebview && window.pywebview.api) init();
else window.addEventListener("pywebviewready", init);
