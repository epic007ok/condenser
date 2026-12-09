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
  disp: {}, est: {}, thumbs: {}, anims: {}, doneAt: {}, seen: new Set(),
  mode: "compress", runMode: "compress",
  conv: { video: "mp4", photo: "jpg", audio: "mp3" }, fix: { rotate: 0, flip: false, crop: "" }, clean: "all",
};
/* the tabs: what the big button does */
const MODE = {
  compress: { btn: "PRESS", ing: "Pressing", done: "pressed" },
  convert: { btn: "CONVERT", ing: "Converting", done: "converted" },
  fix: { btn: "FIX", ing: "Fixing", done: "fixed" },
  clean: { btn: "CLEAN", ing: "Cleaning", done: "cleaned" },
};
const runMode = () => (S.running ? S.runMode : S.mode);
let api = null;

const SPEED_HINT = {
  instant: "One fast pass{gpu}. Small targets get two careful passes on the CPU instead, so they still look good.",
  best: "Two slow passes on the CPU. Sharpest result, takes longer.",
};
const KIND_ICON = { Video: "i-video", Audio: "i-audio", Image: "i-image", PDF: "i-pdf", File: "i-file" };
const MOD = () => (document.body.classList.contains("mac") ? "⌘" : "Ctrl");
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
function fmtT(sec, tenths = true) {
  sec = Math.max(0, sec || 0);
  const h = Math.floor(sec / 3600), m = Math.floor(sec / 60) % 60, x = sec % 60;
  const ss = tenths ? x.toFixed(1).padStart(4, "0") : String(Math.floor(x)).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}
function parseT(txt) {
  const p = String(txt).trim().split(":").map((x) => x.trim());
  if (!p.length || p.length > 3 || p.some((x) => !/^\d+(\.\d+)?$/.test(x))) return NaN;
  return p.reduce((a, x) => a * 60 + parseFloat(x), 0);
}
function aboutTime(sec) {
  if (sec < 50) return `about ${Math.max(5, Math.round(sec / 5) * 5)} s`;
  if (sec < 3600) return `about ${Math.max(1, Math.round(sec / 60))} min`;
  return `about ${Math.floor(sec / 3600)} h ${Math.round((sec % 3600) / 60)} min`;
}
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
    mode: S.mode,
    conv_video: S.conv.video, conv_photo: S.conv.photo, conv_audio: S.conv.audio,
    fix_rotate: S.fix.rotate, fix_flip: S.fix.flip, fix_crop: S.fix.crop,
    clean_what: S.clean,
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
  document.querySelectorAll("#sizeChips .chip").forEach((c) => c.setAttribute("aria-pressed", String(mb && c.dataset.mb === v)));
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
function radio(id, v) {
  document.querySelectorAll(`#${id} [role="radio"]`).forEach((b) => {
    const on = (b.dataset.v ?? b.dataset.crop) === String(v);
    b.setAttribute("aria-checked", String(on));
    b.tabIndex = on ? 0 : -1;
  });
}
function setMode(m, focus) {
  if (!MODE[m]) m = "compress";
  S.mode = m;
  document.querySelectorAll("#modes [role=tab]").forEach((t) => {
    const on = t.dataset.m === m;
    t.setAttribute("aria-selected", String(on));
    t.tabIndex = on ? 0 : -1;
    if (on && focus) t.focus();
  });
  document.querySelectorAll(".pane").forEach((p) => p.classList.toggle("on", p.id === "pane-" + m));
  document.body.dataset.mode = m;
  paintNotes();
  setBusy();
  renderLists();
  renderStage();
}
function paintModes() {
  $("convVideo").value = S.conv.video;
  radio("convPhoto", S.conv.photo);
  radio("convAudio", S.conv.audio);
  radio("fixTurn", S.fix.rotate);
  $("fixFlip").checked = S.fix.flip;
  radio("cropChips", S.fix.crop);
  radio("cleanWhat", S.clean);
  paintNotes();
}
function fixWords() {
  const f = S.fix;
  return [f.rotate === 90 ? "turn right" : f.rotate === 270 ? "turn left" : f.rotate === 180 ? "turn upside down" : "",
    f.flip ? "mirror" : "", f.crop ? `crop to ${f.crop}` : ""].filter(Boolean);
}
function modePlan(kind) {   // a few words on what will happen, for the press caption
  const m = runMode();
  if (m === "convert") {
    if (kind === "Video") return ["mp3", "m4a", "wav"].includes(S.conv.video) ? `sound to ${S.conv.video.toUpperCase()}` : `to ${S.conv.video === "webm" ? "WebM" : S.conv.video.toUpperCase()}`;
    if (kind === "Image") return `to ${S.conv.photo === "webp" ? "WebP" : S.conv.photo.toUpperCase()}`;
    if (kind === "Audio") return `to ${S.conv.audio.toUpperCase()}`;
    return "not converted: videos, photos and songs only";
  }
  if (m === "fix") {
    if (kind !== "Video" && kind !== "Image") return "not fixed: videos and photos only";
    const w = fixWords();
    return w.length ? w.join(", ") : "pick a turn, mirror or crop";
  }
  if (m === "clean") return kind === "File" ? "not cleaned: photos, videos, songs and PDFs only" : S.clean === "location" ? "remove the location" : "remove hidden info";
  return "";
}
function paintNotes() {
  const v = S.conv.video;
  $("convNote").innerHTML = ["mp3", "m4a", "wav"].includes(v)
    ? `Videos keep <b>just their sound</b>. Photos and songs get the new format at the same quality.`
    : `Same quality, new format. Most videos take seconds, since the picture often doesn't need redoing.`;
  const w = fixWords();
  $("fixNote").innerHTML = w.length
    ? `Will <b>${w.join(", ")}</b> every video and photo. Videos are saved as MP4.`
    : `Pick a turn, a mirror or a crop. Works on videos and photos.`;
  $("cleanNote").innerHTML = S.clean === "location"
    ? `Takes out only <b>where it was taken</b>. Camera and date info stay.`
    : `Takes out <b>GPS location</b>, camera model, dates, names and edit history. The picture and sound stay exactly as they are.`;
}
function setOutDir(path) {
  $("outdir").firstElementChild.textContent = path || "Next to originals";
  $("outdir").title = path || "Choose where new files go";
  $("outreset").hidden = !path;
}

/* -------------------------------------------------------------- thumbs */

let thumbBusy = false;
const moves = (j) => j.kind === "Video" || /\.gif$/i.test(j.name);
async function pumpThumbs() {
  if (thumbBusy || !api || !S.prefs.thumbs) return;
  thumbBusy = true;
  try {
    for (;;) {   // stills first, so every row gets a picture quickly
      const j = S.jobs.find((x) => !(x.id in S.thumbs) && x.kind !== "File");
      if (!j) break;
      S.thumbs[j.id] = null;
      S.thumbs[j.id] = await api.thumb(j.id);
      if (S.thumbs[j.id]) { paintThumb(j.id); if (stageJob() === j) renderStage(); }
    }
    for (;;) {   // then short moving clips for videos and GIFs
      if (!S.prefs.motion_previews) break;
      const j = S.jobs.find((x) => !(x.id in S.anims) && moves(x));
      if (!j) break;
      S.anims[j.id] = null;
      S.anims[j.id] = await api.motion(j.id);
      if (S.anims[j.id]) { paintThumb(j.id); if (stageJob() === j) renderStage(); }
    }
  } finally { thumbBusy = false; }
}
/* the picture for a file: its moving clip, its still, or nothing */
function picFor(id) {
  if (!S.prefs.thumbs) return null;
  return (S.prefs.motion_previews && S.anims[id]) || S.thumbs[id] || null;
}
function paintThumb(id) {
  const url = picFor(id);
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
  const t = !j.action && (j.kind === "Video" || j.kind === "Image") ? (S.running ? S.runTarget : targetBytes()) : 0;
  switch (j.state) {
    case "done":
      if (j.action) return [j.action, false];
      return t && j.new_size > t ? ["Done, over target", true] : [`was ${fmt(j.size)}`, false];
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
  const acts = el("div", "acts");
  acts.append(el("button", "iconbtn"), el("button", "iconbtn"));
  li.append(th, nm, sz, acts);
  return li;
}

function fillItem(li, j, where) {
  li.setAttribute("aria-selected", String(S.sel.has(j.id)));
  const [th, nm, sz, acts] = li.children;
  const [cp, btn] = acts.children;
  const sub = nm.children[1];
  if (where === "wait") {
    const dir = j.path.replace(/[\\/][^\\/]*$/, "");
    sub.textContent = `${j.kind} · ${dir.split(/[\\/]/).pop() || dir}` + (j.trim ? ` · cut to ${fmtT(j.trim[0], false)}–${fmtT(j.trim[1], false)}` : "");
    sub.title = dir;
    sub.className = "";
    sz.className = "sz";
    sz.textContent = fmt(j.size);
    btn.title = "Take off the belt";
    btn.setAttribute("aria-label", "Remove " + j.name);
    btn.replaceChildren(icon("i-x"));
    btn.onclick = (e) => { e.stopPropagation(); removeJobs([j.id]); };
    btn.disabled = false;
    cp.hidden = true;
    li.draggable = false;
    delete li.dataset.tip;
  } else {
    const [line, bad] = doneLine(j);
    sub.textContent = line;
    sub.className = bad ? "bad" : "";
    sub.title = j.state === "error" ? j.message : "";
    li.classList.toggle("muted", j.state !== "done");
    sz.className = "sz" + (j.state === "done" ? " after" : "");
    sz.replaceChildren();
    if (j.state === "done") {
      const ext = (j.out_path.match(/\.(\w+)$/) || [])[1] || "";
      sz.append(document.createTextNode(fmt(j.new_size)), el("small", null, j.action ? ext.toUpperCase() : `−${pct(j.size, j.new_size)}%`));
    } else sz.textContent = fmt(j.size);
    btn.title = "Show in folder";
    btn.setAttribute("aria-label", "Show " + j.name + " in folder");
    btn.replaceChildren(icon("i-open"));
    btn.onclick = (e) => { e.stopPropagation(); api.reveal(j.id); };
    btn.disabled = false;
    cp.hidden = j.state !== "done";
    if (!cp.firstChild) cp.append(icon("i-copy"));
    cp.title = "Copy the file, then paste it into a chat or email";
    cp.setAttribute("aria-label", "Copy " + j.name);
    cp.onclick = (e) => { e.stopPropagation(); copyJobs([j.id]); };
    li.draggable = j.state === "done";
    if (li.draggable) li.dataset.tip = "Drag it into Discord, an email or a folder. Double-click to open its folder.";
    else delete li.dataset.tip;
  }
  const tu = picFor(j.id);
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
  const ok = done.filter((j) => j.state === "done" && !j.action);
  const saved = ok.reduce((a, j) => a + j.size - j.new_size, 0);
  $("doneSum").innerHTML = ok.length ? `saved <b>${fmt(saved)}</b>` : "";
}

function renderSummary() {
  const s = $("summary");
  if (S.running) {
    s.innerHTML = `${MODE[S.runMode].ing} <b>${S.runIndex + 1}</b> of <b>${S.runTotal}</b>`;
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
  go.querySelector("span").textContent = S.running ? "STOP" : MODE[S.mode].btn;
  go.querySelector("use").setAttribute("href", S.running ? "#i-stop" : "#i-press");
  go.disabled = false;
  $("clear").disabled = S.running;   // adding stays open: new files join the queue
  document.querySelectorAll(".strip button, .strip input, .strip select").forEach((c) => { c.disabled = S.running; });
  $("belt").classList.toggle("run", S.running);
}

async function removeJobs(ids) {
  ids = ids.filter((i) => { const j = S.jobs.find((x) => x.id === i); return j && (!S.running || j.state === "queued"); });
  if (!ids.length) return;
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

/* ------------------------------------------------------ clipboard & stats */

async function copyJobs(ids) {
  const r = await api.copy_files(ids);
  if (r.error) { toast(r.error, true); return; }
  toast(`${r.count > 1 ? r.count + " files" : "File"} copied. Paste with ${MOD()}+V into Discord, WhatsApp, an email or a folder.`);
}

/* drag pressed files out of the window as real files. The page's own drag is cancelled and
   Python starts the operating system's file drag while the mouse button is still down. */
function dragOut(call) {
  S.dragOut = true;
  document.body.classList.add("dragging-out");
  hideTip();
  const done = () => { S.dragOut = false; document.body.classList.remove("dragging-out"); };
  const idle = (e) => { if (!e.buttons) { window.removeEventListener("pointermove", idle); setTimeout(done, 200); } };
  window.addEventListener("pointermove", idle);   // a Mac drag runs on after the call returns
  call().then((r) => {
    if (r && r.released) { done(); return; }   // let go before the drag started: nothing to do
    if (r && r.error) { toast(`Couldn't drag it out (${r.error}). Use Copy instead.`, true, 6000); done(); }
    else if (!document.body.classList.contains("mac")) done();
  }, done);
}
function doneIds(id) {
  const sel = [...S.sel].filter((x) => S.jobs.find((j) => j.id === x && j.state === "done"));
  return S.sel.has(id) && sel.length ? sel : [id];
}

async function pasteIn() {
  const r = await api.paste();
  if (r.error) { toast(r.error, true); return; }
  if (r.empty) { toast(`Nothing to paste. Copy a file or take a screenshot first, then press ${MOD()}+V here.`); return; }
  handleAdded(r);
  const n = (r.added || []).length;
  if (!n) return;
  if (r.pasted === "picture") toast("Picture pasted. Its pressed copy goes to your Downloads folder.");
  else toast(`${n} file${n > 1 ? "s" : ""} pasted${S.running ? " into the queue" : ""}.`);
}

const SV = { shown: 0, raf: 0 };
function paintSaved(st, bump) {
  S.stats = st || { saved: 0, files: 0 };
  const { saved, files } = S.stats;
  $("saved").hidden = !files;
  $("cpSaved").textContent = files ? `${fmt(saved)} · ${files.toLocaleString()} file${files > 1 ? "s" : ""}` : "Nothing yet";
  if (!files) { SV.shown = 0; return; }
  $("savedTxt").textContent = `saved · ${files.toLocaleString()} file${files > 1 ? "s" : ""}`;
  // the needle sweeps on a log scale: 1 MB a little way round, 1 TB pinned
  const turn = Math.min(1, Math.log10(1 + saved / MiB) / 6);
  $("savedNeedle").style.transform = `rotate(${-120 + 240 * turn}deg)`;
  cancelAnimationFrame(SV.raf);
  const from = SV.shown, to = saved;
  if (!bump || S.prefs.motion === "calm" || from >= to) { SV.shown = to; $("savedNum").textContent = fmt(to); return; }
  const t0 = performance.now(), dur = 1100;
  const step = (now) => {
    const k = Math.min(1, (now - t0) / dur), e = 1 - Math.pow(1 - k, 3);
    SV.shown = from + (to - from) * e;
    $("savedNum").textContent = fmt(SV.shown);
    if (k < 1) SV.raf = requestAnimationFrame(step);
  };
  SV.raf = requestAnimationFrame(step);
  const box = $("saved");
  box.classList.remove("bump"); void box.offsetWidth; box.classList.add("bump");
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
  paintTools(j);

  const place = (slabH, closed) => {
    slab.style.height = slabH + "px";
    const b = closed ? PLATE + slabH : ch - PLATE - 4;
    top.style.bottom = b + "px";
    rod.style.height = Math.max(4, ch - b - PLATE) + "px";
    tag.style.bottom = b + PLATE + 8 + "px";
  };

  const gauge = (g) => { $("gaugeNeedle").style.transform = `rotate(${-125 + 250 * g}deg)`; };
  if (!j) {
    gauge(0);
    slab.draggable = false;
    delete slab.dataset.tip;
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
  const m = j.state === "done" ? (j.action ? "other" : "compress") : runMode();
  if (m !== "compress") return renderStageOther(j, place, gauge, maxH);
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
  slab.style.setProperty("--sq", (0.42 * (1 - ratio)).toFixed(3));   // squeezed pictures darken at the edges
  gauge(j.state === "working" ? 0.32 + 0.6 * (p ? p.frac : 0) : j.state === "queued" ? 0.05 : 0);
  const img = picFor(j.id);
  slab.classList.toggle("has-img", !!img);
  slab.draggable = j.state === "done";
  slab.dataset.id = j.id;
  if (slab.draggable) slab.dataset.tip = "Drag the pressed file into Discord, an email or a folder";
  else delete slab.dataset.tip;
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

function paintTools(j) {
  const idle = !!j && j.state !== "working";
  const done = idle && j.state === "done";
  const cuttable = idle && !done && (j.kind === "Video" || j.kind === "Audio") && S.mode !== "clean";
  const gif = idle && j.kind === "Video";
  $("tools").hidden = !(cuttable || gif || done);
  if ($("tools").hidden) return;
  $("trimBtn").hidden = !cuttable;
  $("previewBtn").hidden = !cuttable || j.kind !== "Video" || S.mode !== "compress";
  $("gifBtn").hidden = !gif;
  $("copyBtn").hidden = $("revealBtn").hidden = !done;
  for (const b of ["gifBtn", "copyBtn", "revealBtn"]) $(b).dataset.id = j.id;
  $("previewBtn").disabled = S.running;
  $("trimBtn").classList.toggle("on", !!j.trim);
  $("trimTag").hidden = !j.trim;
  if (j.trim) $("trimTag").textContent = `${fmtT(j.trim[0], false)}–${fmtT(j.trim[1], false)}`;
  $("trimBtn").dataset.id = j.id;
  $("previewBtn").dataset.id = j.id;
}

/* Convert, Fix and Clean: the block is stamped but keeps its size */
function renderStageOther(j, place, gauge, maxH) {
  const slab = $("slab"), tag = $("rideTag"), p = S.prog[j.id];
  const orig = j.size || 1;
  let v = orig, word = null, cls = "", sub;
  switch (j.state) {
    case "done": v = j.new_size; cls = "ok"; sub = `${j.action} · was ${fmt(orig)}`; break;
    case "working": sub = p ? `${MODE[S.runMode].ing} · ${Math.round(p.frac * 100)}%` : `Loading · ${fmt(orig)}`; break;
    case "skipped": word = "KEPT"; sub = j.message || "Original kept"; break;
    case "error": word = "FAILED"; cls = "bad"; sub = j.message; break;
    case "cancelled": word = "STOPPED"; sub = "Cancelled before it finished"; break;
    default: sub = "Next up · " + modePlan(j.kind);
  }
  const ratio = Math.min(1, Math.max(v / orig, 0.4)) * 0.62;
  const slabH = Math.max(5, Math.round(ratio * maxH));
  slab.style.opacity = "1";
  slab.style.setProperty("--gap", (3 + 13 * ratio).toFixed(1) + "px");
  slab.style.setProperty("--sq", "0");
  gauge(j.state === "working" ? 0.32 + 0.6 * (p ? p.frac : 0) : j.state === "queued" ? 0.05 : 0);
  const img = picFor(j.id);
  slab.classList.toggle("has-img", !!img);
  slab.draggable = j.state === "done";
  slab.dataset.id = j.id;
  if (slab.draggable) slab.dataset.tip = "Drag the new file into Discord, an email or a folder";
  else delete slab.dataset.tip;
  if (img) slab.style.setProperty("--img", `url("${img}")`); else slab.style.removeProperty("--img");
  slab.classList.remove("thin");
  const kindIcon = "#" + (KIND_ICON[j.kind] || "i-file");
  $("slabIcon").setAttribute("href", kindIcon);
  $("slabText").textContent = fmt(v);
  tag.hidden = true;
  $("chamber").classList.toggle("live", j.state === "working" && !!p);
  place(slabH, ["working", "done"].includes(j.state));
  $("targetLine").hidden = true;
  const r = $("readout");
  r.className = "readout " + cls;
  if (word) r.textContent = word;
  else {
    const [num, unit] = parts(v);
    r.innerHTML = num + `<small>${unit}</small>`;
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
  if (S.mode === "compress" && !syncTarget()) { toast("Type a number for the target, like 25.", true); $("target").focus(); return; }
  unlockSound();
  const r = await api.start(readSettings());
  if (!r || r.error) { toast((r && r.error) || "Couldn't start.", true); return; }
  S.prog = {}; S.disp = {}; S.est = {};
  S.runMode = S.mode;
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
  sound: true, volume: 70, accent: "theme", ui_scale: 100, motion: "full",
  tips: true, tip_delay: 600, suffix: "_condensed", open_when_done: false,
  thumbs: true, confirm_clear: true, auto_update: true, guide_done: false,
  theme: "foundry", context_menu: true, motion_previews: true,
};
const ACCENTS = {   // an accent lamp other than "theme" paints over the theme's own colour
  yellow: ["#ffc400", "#ffd23f"], orange: ["#ff7a1a", "#ff9447"], lime: ["#a3e635", "#bbf05f"],
  cyan: ["#22d3ee", "#5fe0f3"], pink: ["#ff5fa2", "#ff85b8"],
};
const THEMES = [
  { id: "foundry", name: "Foundry", tag: "Hazard yellow on gunmetal" },
  { id: "midnight", name: "Midnight", tag: "Ice blue, after hours" },
  { id: "synthwave", name: "Synthwave", tag: "Neon sunset, 1986" },
  { id: "blueprint", name: "Blueprint", tag: "Chalk lines on drafting blue" },
  { id: "toxic", name: "Toxic", tag: "Acid green. Handle with care" },
  { id: "copper", name: "Copper", tag: "Warm metal, old workshop" },
  { id: "carbon", name: "Carbon", tag: "Pure black, pure white" },
  { id: "daylight", name: "Daylight", tag: "Paper white, safety orange", light: true },
  { id: "arctic", name: "Arctic", tag: "Cold light, cobalt blue", light: true },
  { id: "sakura", name: "Sakura", tag: "Cherry blossom, plum ink", light: true },
];
const themeOf = (id) => THEMES.find((t) => t.id === id) || THEMES[0];
S.prefs = { ...PREF_DEFAULTS };
let chromeFor = "";

function applyPrefs() {
  const p = S.prefs, root = document.documentElement.style;
  const theme = themeOf(p.theme);
  document.documentElement.dataset.theme = theme.id;
  const a = ACCENTS[p.accent];
  if (a) { root.setProperty("--accent-over", a[0]); root.setProperty("--accent-over-hi", a[1]); root.setProperty("--ink-over", "#17191b"); }
  else for (const k of ["--accent-over", "--accent-over-hi", "--ink-over"]) root.removeProperty(k);
  if (api && chromeFor !== theme.id) {   // the window's title bar follows the theme
    chromeFor = theme.id;
    const cs = getComputedStyle(document.documentElement);
    api.set_chrome(cs.getPropertyValue("--rail").trim(), cs.getPropertyValue("--text").trim(), !theme.light);
  }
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
  paintThemes();
  $("cpSuffix").value = S.prefs.suffix;
  suffixExample();
}
/* ---------------------------------------------------------------- themes */

function buildThemes() {
  const grid = $("themeGrid");
  for (const t of THEMES) {
    const b = el("button", "theme-card");
    b.setAttribute("role", "radio");
    b.dataset.v = t.id;
    b.setAttribute("aria-label", `${t.name}: ${t.tag}`);
    b.innerHTML = `<span class="mini" data-theme="${t.id}" aria-hidden="true">
        <span class="mn-strip"><i></i><i></i><i class="on"></i><i></i></span>
        <span class="mn-floor"><span class="mn-col"><i></i><i></i><i></i></span>
          <span class="mn-press"><i class="mn-cross"></i><i class="mn-post l"></i><i class="mn-post r"></i><i class="mn-rod"></i><i class="mn-plate"></i><i class="mn-slab"></i><i class="mn-base"></i></span>
          <span class="mn-col done"><i></i><i></i></span></span>
        <span class="mn-belt"><i></i></span><span class="mn-foot"><i></i></span></span>
      <span class="theme-name"><span><b></b><small></small></span><span class="theme-lamp"></span></span>`;
    b.querySelector(".theme-name b").textContent = t.name;
    b.querySelector(".theme-name small").textContent = t.tag;
    b.onclick = (e) => {
      const r = b.getBoundingClientRect();
      const kb = !e.clientX && !e.clientY;
      switchTheme(t.id, kb ? r.left + r.width / 2 : e.clientX, kb ? r.top + r.height / 2 : e.clientY);
    };
    b.onkeydown = (e) => {
      const cards = [...grid.children], i = cards.indexOf(b);
      const cols = Math.max(1, Math.round(grid.clientWidth / b.offsetWidth));
      const d = { ArrowRight: 1, ArrowLeft: -1, ArrowDown: cols, ArrowUp: -cols }[e.key];
      if (!d) return;
      e.preventDefault();
      const n = cards[(i + d + cards.length) % cards.length];
      n.focus(); n.click();
    };
    grid.append(b);
  }
  $("themeShuffle").onclick = (e) => {
    const others = THEMES.filter((t) => t.id !== S.prefs.theme);
    const t = others[Math.floor(Math.random() * others.length)];
    switchTheme(t.id, e.clientX || innerWidth / 2, e.clientY || innerHeight / 2);
  };
}
function paintThemes() {
  const cur = themeOf(S.prefs.theme).id;
  document.querySelectorAll(".theme-card").forEach((c) => {
    const on = c.dataset.v === cur;
    c.setAttribute("aria-checked", String(on));
    c.tabIndex = on ? 0 : -1;
  });
  $("themeNow").replaceChildren(document.createTextNode("In use: "), el("b", null, themeOf(cur).name));
}
function switchTheme(id, x, y) {
  if (id === S.prefs.theme) return;
  const go = () => { setPref("theme", id); paintThemes(); renderStage(); };
  const calm = S.prefs.motion === "calm" || matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (!document.startViewTransition || calm) { go(); return; }
  const z = (S.prefs.ui_scale || 100) / 100;   // the page is zoomed; the reveal works in real pixels
  x *= z; y *= z;
  const t = document.startViewTransition(go);
  t.ready.then(() => {
    const r = Math.hypot(Math.max(x, innerWidth * z - x), Math.max(y, innerHeight * z - y));
    document.documentElement.animate(
      { clipPath: [`circle(0px at ${x}px ${y}px)`, `circle(${r}px at ${x}px ${y}px)`] },
      { duration: 760, easing: "cubic-bezier(.7, 0, .3, 1)", pseudoElement: "::view-transition-new(root)" });
  }).catch(() => {});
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
      if (r.dataset.pref === "thumbs" || r.dataset.pref === "motion_previews") { renderAll(); renderStage(); if (on) pumpThumbs(); }
      if (r.dataset.pref === "auto_update" && on) checkUpdate();
      if (r.dataset.pref === "context_menu") {
        $("cmMsg").textContent = on ? "Adding…" : "Removing…";
        api.set_context_menu(on).then((res) => { $("cmMsg").textContent = res.msg; });
      }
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

/* ------------------------------------------------------------- modals */

function openModal(veil) {
  veil.hidden = false;
  requestAnimationFrame(() => veil.classList.add("on"));
  hideTip();
  veil.querySelector(".modal").focus({ preventScroll: true });
}
function closeModal(veil) {
  veil.classList.remove("on");
  setTimeout(() => { if (!veil.classList.contains("on")) veil.hidden = true; }, S.prefs.motion === "calm" ? 0 : 200);
}
function trapFocus(box, e) {
  if (e.key !== "Tab") return;
  const f = [...box.querySelectorAll("button, input, [tabindex='0']")].filter((x) => !x.disabled && x.offsetParent);
  if (!f.length) return;
  if (e.shiftKey && document.activeElement === f[0]) { e.preventDefault(); f[f.length - 1].focus(); }
  else if (!e.shiftKey && document.activeElement === f[f.length - 1]) { e.preventDefault(); f[0].focus(); }
}

/* ------------------------------------------------------------------ trim */

const TR = { id: null, dur: 0, a: 0, b: 0, head: 0, video: false, busy: false, want: null, ret: null };
const MIN_KEEP = 0.5;

async function openTrim(id) {
  const j = S.jobs.find((x) => x.id === id);
  if (!j) return;
  Object.assign(TR, { id, dur: 0, video: j.kind === "Video", ret: document.activeElement, want: null });
  $("trimName").textContent = j.name;
  $("trimFrame").src = "";
  $("trimStrip").style.backgroundImage = "";
  $("trimLoad").hidden = false;
  $("trimLoad").textContent = j.kind === "Video" ? "Reading the video…" : "Reading the song…";
  $("trimAudio").hidden = j.kind === "Video";
  $("trimSave").disabled = true;
  openModal($("trimVeil"));
  const info = await api.media_info(id);
  if (TR.id !== id) return;
  if (!info || info.error) { closeTrim(); toast((info && info.error) || "Couldn't read that file.", true); return; }
  TR.dur = info.duration;
  [TR.a, TR.b] = info.trim || [0, info.duration];
  TR.head = TR.a;
  if (info.strip) $("trimStrip").style.backgroundImage = `url("${info.strip}")`;
  if (!TR.video) $("trimLoad").hidden = true;
  $("trimSave").disabled = false;
  paintTrim();
  showFrame(TR.a, true);
}
function closeTrim() {
  TR.id = null;
  closeModal($("trimVeil"));
  TR.ret?.focus?.();
}
function paintTrim() {
  if (!TR.dur) return;
  const P = (t) => (t / TR.dur * 100).toFixed(3) + "%";
  $("hStart").style.left = P(TR.a); $("hEnd").style.left = P(TR.b);
  $("shadeL").style.width = P(TR.a); $("shadeR").style.width = P(TR.dur - TR.b);
  $("trimWin").style.left = P(TR.a); $("trimWin").style.width = P(TR.b - TR.a);
  $("trimHead").style.left = P(TR.head);
  $("trimStamp").textContent = fmtT(TR.head);
  for (const [id, v] of [["tStart", TR.a], ["tEnd", TR.b]]) {
    if (document.activeElement !== $(id)) { $(id).value = fmtT(v); $(id).classList.remove("bad"); }
  }
  for (const [id, v] of [["hStart", TR.a], ["hEnd", TR.b]]) {
    $(id).setAttribute("aria-valuemin", "0"); $(id).setAttribute("aria-valuemax", TR.dur.toFixed(1));
    $(id).setAttribute("aria-valuenow", v.toFixed(1)); $(id).setAttribute("aria-valuetext", fmtT(v));
  }
  const len = TR.b - TR.a;
  $("tLen").textContent = fmtT(len);
  const t = targetBytes();
  const gain = $("tGain");
  gain.replaceChildren();
  if (TR.video && t && len < TR.dur * 0.97) {
    gain.append(document.createTextNode("At " + fmt(t) + " that's "), el("b", null, `${(TR.dur / len).toFixed(1)}×`), document.createTextNode(" the data per second"));
  } else gain.textContent = len < TR.dur * 0.999 ? `of ${fmtT(TR.dur)}` : "The whole thing";
}
function showFrame(t, exact) {
  TR.head = t;
  paintTrim();
  if (!TR.video) return;
  TR.want = [t, exact];
  pumpFrame();
}
async function pumpFrame() {
  if (TR.busy) return;
  while (TR.want && TR.id) {
    const [t, exact] = TR.want;
    TR.want = null;
    TR.busy = true;
    const id = TR.id;
    let url = null;
    try { url = await api.frame_at(id, t, exact); } catch (_) {}
    TR.busy = false;
    if (url && TR.id === id) { $("trimFrame").src = url; $("trimLoad").hidden = true; }
  }
}
function setEdge(which, t, exact) {
  t = t >= TR.dur - 0.05 ? TR.dur : Math.round(t * 10) / 10;   // tenths of a second, so the numbers add up
  if (which === "a") TR.a = Math.max(0, Math.min(t, TR.b - MIN_KEEP));
  else TR.b = Math.min(TR.dur, Math.max(t, TR.a + MIN_KEEP));
  showFrame(which === "a" ? TR.a : TR.b, exact);
}
function wireTrim() {
  const track = $("trimTrack");
  const tAt = (x) => { const r = track.getBoundingClientRect(); return Math.max(0, Math.min(1, (x - r.left) / r.width)) * TR.dur; };
  let drag = null;
  track.addEventListener("pointerdown", (e) => {
    if (!TR.dur) return;
    const t = tAt(e.clientX);
    drag = e.target.closest("#hStart") ? "a" : e.target.closest("#hEnd") ? "b" : Math.abs(t - TR.a) < Math.abs(t - TR.b) ? "a" : "b";
    track.setPointerCapture(e.pointerId);
    $(drag === "a" ? "hStart" : "hEnd").focus({ preventScroll: true });
    setEdge(drag, t, false);
  });
  track.addEventListener("pointermove", (e) => { if (drag && track.hasPointerCapture(e.pointerId)) setEdge(drag, tAt(e.clientX), false); });
  const end = () => { if (drag) { showFrame(drag === "a" ? TR.a : TR.b, true); drag = null; } };
  track.addEventListener("pointerup", end);
  track.addEventListener("pointercancel", end);
  for (const [id, which] of [["hStart", "a"], ["hEnd", "b"]]) {
    $(id).addEventListener("keydown", (e) => {
      const v = which === "a" ? TR.a : TR.b, big = e.shiftKey ? 1 : 0.1;
      const map = { ArrowRight: v + big, ArrowUp: v + big, ArrowLeft: v - big, ArrowDown: v - big,
        PageUp: v + 5, PageDown: v - 5, Home: 0, End: TR.dur };
      if (e.key in map) { e.preventDefault(); setEdge(which, map[e.key], true); }
    });
  }
  for (const [id, which] of [["tStart", "a"], ["tEnd", "b"]]) {
    const inp = $(id);
    inp.addEventListener("change", () => {
      const t = parseT(inp.value);
      if (isNaN(t) || t < 0 || t > TR.dur + 0.05) { inp.classList.add("bad"); return; }
      inp.classList.remove("bad");
      setEdge(which, t, true);
      inp.value = fmtT(which === "a" ? TR.a : TR.b);
    });
    inp.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); inp.dispatchEvent(new Event("change")); } });
  }
  $("trimClose").onclick = closeTrim;
  $("trimCancel").onclick = closeTrim;
  $("trimReset").onclick = async () => {
    const id = TR.id;
    if (!id) return;
    const r = await api.set_trim(id, null, null);
    if (r.job) { upsert(r.job); renderAll(); }
    closeTrim();
    toast("Keeping the whole thing.");
  };
  $("trimSave").onclick = async () => {
    const id = TR.id;
    if (!id || !TR.dur) return;
    const r = await api.set_trim(id, TR.a, TR.b);
    if (r.error) { toast(r.error, true); return; }
    upsert(r.job); S.focus = id; renderAll();
    closeTrim();
    toast(r.job.trim ? `Trimmed to ${fmtT(TR.b - TR.a)}: ${fmtT(TR.a, false)} to ${fmtT(TR.b, false)}.` : "Keeping the whole thing.");
  };
  $("trimVeil").addEventListener("mousedown", (e) => { if (e.target === $("trimVeil")) closeTrim(); });
  $("trimBox").addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.stopPropagation(); closeTrim(); }
    else if (e.key === "Enter" && e.target.tagName !== "BUTTON") { e.preventDefault(); $("trimSave").click(); }
    trapFocus($("trimBox"), e);
  });
  $("trimBtn").onclick = () => openTrim($("trimBtn").dataset.id);
}

/* --------------------------------------------------------------- preview */

const PV = { id: null, ret: null };

async function openPreview(id) {
  if (!syncTarget()) { toast("Type a number for the target, like 25.", true); return; }
  const j = S.jobs.find((x) => x.id === id);
  if (!j) return;
  if (!PV.id) PV.ret = document.activeElement;
  PV.id = id;
  $("pvName").textContent = j.name;
  $("pvWait").hidden = false;
  $("pvCompare").hidden = true;
  $("pvStats").hidden = true;
  for (const b of ["pvPlay", "pvZoom", "pvAgain", "pvPress"]) $(b).hidden = true;
  $("pvStop").hidden = false;
  $("pvBar").style.width = "0";
  $("pvMsg").textContent = "Pressing a 5-second sample…";
  const t = targetBytes();
  $("pvSub").textContent = (t ? `Aiming for ${fmt(t)}` : `${S.level === "Maximum" ? "Max" : S.level} pressure`) + " · the same settings the whole video would get";
  $("pvZoomBox").classList.remove("on");
  $("pvZoom").setAttribute("aria-pressed", "false");
  if ($("pvVeil").hidden) openModal($("pvVeil"));
  const r = await api.preview(id, readSettings());
  if (r.error) previewFailed(r.error);
}
function previewFailed(msg) {
  $("pvMsg").textContent = "Couldn't make a preview";
  $("pvSub").textContent = msg;
  $("pvStop").hidden = true;
  $("pvAgain").hidden = false;
}
function closePreview() {
  if (!PV.id) return;
  PV.id = null;
  api.preview_cancel();
  closeModal($("pvVeil"));
  PV.ret?.focus?.();
}
async function showPreview() {
  const r = await api.preview_result();
  if (!r || !PV.id) return;
  const p = r.plan, t = targetBytes();
  $("pvBefore").src = r.before || "";
  $("pvAfter").src = r.after || "";
  setSplit(50);
  $("pvWait").hidden = true;
  $("pvCompare").hidden = false;
  $("pvStats").hidden = false;
  $("pvSize").textContent = "≈ " + fmt(r.est_size);
  $("pvSizeSub").textContent = t ? `limit ${fmt(t)} · was ${fmt(r.src_size)}` : `−${pct(r.src_size, r.est_size)}% · was ${fmt(r.src_size)}`;
  $("pvPic").textContent = `${p.width}×${p.height}`;
  $("pvPicSub").textContent = `${Math.round(p.fps)} fps · ${p.codec}` + (p.passes === 2 ? " · two careful passes" : p.gpu ? " · graphics chip" : "");
  $("pvTime").textContent = aboutTime(r.est_seconds);
  $("pvTimeSub").textContent = `The 5-second sample took ${r.sample_seconds} s`;
  for (const b of ["pvPlay", "pvZoom", "pvAgain", "pvPress"]) $(b).hidden = false;
  $("pvDivider").focus({ preventScroll: true });
}
function setSplit(v) {
  v = Math.max(0, Math.min(100, v));
  $("pvCompare").style.setProperty("--split", v + "%");
  $("pvDivider").setAttribute("aria-valuenow", String(Math.round(v)));
  $("pvDivider").setAttribute("aria-valuetext", `${Math.round(v)}% original, ${100 - Math.round(v)}% pressed`);
}
function wirePreview() {
  const cmp = $("pvCompare");
  const at = (e) => { const r = cmp.getBoundingClientRect(); return [(e.clientX - r.left) / r.width * 100, (e.clientY - r.top) / r.height * 100]; };
  let dragging = false;
  cmp.addEventListener("pointerdown", (e) => { dragging = true; cmp.setPointerCapture(e.pointerId); setSplit(at(e)[0]); });
  cmp.addEventListener("pointermove", (e) => {
    const [x, y] = at(e);
    if (!$("pvZoomBox").classList.contains("on")) { $("pvZoomBox").style.setProperty("--zx", x + "%"); $("pvZoomBox").style.setProperty("--zy", y + "%"); }
    if (dragging && cmp.hasPointerCapture(e.pointerId)) setSplit(x);
  });
  cmp.addEventListener("pointerup", () => { dragging = false; });
  $("pvDivider").addEventListener("keydown", (e) => {
    const v = parseFloat(cmp.style.getPropertyValue("--split")) || 50;
    const d = { ArrowLeft: -2, ArrowRight: 2, PageDown: -10, PageUp: 10 }[e.key];
    if (d) { e.preventDefault(); setSplit(v + d); }
    if (e.key === "Home") setSplit(0);
    if (e.key === "End") setSplit(100);
  });
  $("pvZoom").onclick = () => {
    const on = !$("pvZoomBox").classList.contains("on");
    $("pvZoomBox").classList.toggle("on", on);
    $("pvZoom").setAttribute("aria-pressed", String(on));
    $("pvZoom").textContent = on ? "Zoom out" : "Zoom 2×";
  };
  $("pvPlay").onclick = async () => { if (!(await api.preview_open())) toast("The sample is gone. Preview again.", true); };
  $("pvAgain").onclick = () => PV.id && openPreview(PV.id);
  $("pvPress").onclick = () => { closePreview(); press(); };
  $("pvStop").onclick = closePreview;
  $("pvClose").onclick = closePreview;
  $("pvVeil").addEventListener("mousedown", (e) => { if (e.target === $("pvVeil")) closePreview(); });
  $("pvBox").addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.stopPropagation(); closePreview(); }
    trapFocus($("pvBox"), e);
  });
  $("previewBtn").onclick = () => openPreview($("previewBtn").dataset.id);
}

/* ------------------------------------------------------------- GIF maker */

const GF = { id: null, ret: null, dur: 0, fmt: "gif", width: 480, fps: 15, busy: false, limit: "10", unit: "MB" };
const GIF_MAX = { gif: 30, sticker: 10 };

function gifRange() {
  const a = parseT($("gifStart").value), b = parseT($("gifEnd").value);
  const max = GIF_MAX[GF.fmt];
  let err = "";
  if (Number.isNaN(a) || Number.isNaN(b)) err = "Type times like 0:05.0";
  else if (GF.dur && b > GF.dur + 0.05) err = `The video ends at ${fmtT(GF.dur)}`;
  else if (b - a < 0.5) err = "Pick at least half a second";
  else if (b - a > max + 0.05) err = `${GF.fmt === "sticker" ? "Stickers" : "GIFs"} can be up to ${max} seconds`;
  return { a, b, err };
}

function paintGif() {
  const sticker = GF.fmt === "sticker";
  document.querySelectorAll("#gifFmt button").forEach((x) => x.setAttribute("aria-checked", String(x.dataset.v === GF.fmt)));
  document.querySelectorAll("#gifWidth button").forEach((x) => x.setAttribute("aria-checked", String(+x.dataset.v === GF.width)));
  document.querySelectorAll("#gifFps button").forEach((x) => x.setAttribute("aria-checked", String(+x.dataset.v === GF.fps)));
  $("gifTitle").textContent = sticker ? "STICKER MAKER" : "GIF MAKER";
  $("gifFmtHint").textContent = sticker
    ? "Animated WebP, 512 × 512, under 500 KB: ready for WhatsApp"
    : "Plays anywhere: Discord, chats, websites";
  $("gifSizeField").hidden = sticker;
  $("gifLimit").disabled = $("gifUnit").disabled = sticker || GF.busy;
  if (sticker) { $("gifLimit").value = "500"; $("gifUnit").value = "KB"; }
  else { $("gifLimit").value = GF.limit; $("gifUnit").value = GF.unit; }
  $("gifLimitHint").textContent = sticker ? "WhatsApp's sticker limit" : "10 MB fits Discord without Nitro";
  const { a, b, err } = gifRange();
  $("gifLen").textContent = err && Number.isNaN(b - a) ? "" : `${Math.max(0, b - a).toFixed(1)} s`;
  $("gifRangeHint").textContent = err || (GF.dur ? `Up to ${GIF_MAX[GF.fmt]} s. Short clips look best.` : "");
  $("gifRangeHint").classList.toggle("bad", !!err);
  for (const id of ["gifStart", "gifEnd"]) $(id).disabled = GF.busy;
  document.querySelectorAll(".gif-side .seg button").forEach((x) => { x.disabled = GF.busy; });
  $("gifGo").disabled = GF.busy || !!err || !GF.dur;
}

async function openGif(id) {
  const j = S.jobs.find((x) => x.id === id);
  if (!j || j.kind !== "Video") return;
  Object.assign(GF, { id, ret: document.activeElement, dur: 0, busy: false });
  $("gifName").textContent = j.name;
  const still = picFor(id);
  $("gifStill").hidden = !still;
  if (still) $("gifStill").src = still;
  $("gifImg").hidden = true;
  $("gifWait").hidden = true;
  $("gifBadge").hidden = true;
  $("gifResult").textContent = "";
  $("gifCopy").hidden = $("gifReveal").hidden = true;
  $("gifGo").querySelector("span").textContent = "Make it";
  $("gifStart").value = $("gifEnd").value = "";
  paintGif();
  openModal($("gifVeil"));
  const info = await api.media_info(id);
  if (GF.id !== id) return;
  if (!info || info.error) { closeGif(); toast((info && info.error) || "Couldn't read that video.", true); return; }
  GF.dur = info.duration;
  const [a, b] = info.trim || [0, info.duration];
  $("gifStart").value = fmtT(a);
  $("gifEnd").value = fmtT(Math.min(b, a + Math.min(5, GIF_MAX[GF.fmt])));
  paintGif();
}

function closeGif() {
  if (!GF.id) return;
  if (GF.busy) api.clip_cancel();
  GF.id = null; GF.busy = false;
  closeModal($("gifVeil"));
  GF.ret?.focus?.();
}

async function makeGif() {
  const { a, b, err } = gifRange();
  if (err || !GF.id) return;
  if (GF.fmt === "gif") { GF.limit = $("gifLimit").value.trim(); GF.unit = $("gifUnit").value; }
  const kb = GF.fmt === "sticker" ? 500 : (parseFloat(GF.limit) || 0) * (GF.unit === "MB" ? 1024 : 1);
  GF.busy = true;
  $("gifWait").hidden = false;
  $("gifImg").hidden = true;
  $("gifBadge").hidden = true;
  $("gifStop").hidden = false;
  $("gifBar").style.width = "0";
  $("gifMsg").textContent = GF.fmt === "sticker" ? "Making your sticker…" : "Making your GIF…";
  $("gifSub").textContent = `${fmtT(a)} to ${fmtT(b)}` + (kb ? ` · under ${fmt(kb * 1024)}` : "");
  $("gifResult").textContent = "";
  $("gifCopy").hidden = $("gifReveal").hidden = true;
  paintGif();
  const r = await api.clip_make(GF.id, { format: GF.fmt, start: a, end: b, width: GF.width, fps: GF.fps, limit_kb: kb });
  if (r.error) gifFailed(r.error);
}

function gifFailed(msg) {
  GF.busy = false;
  $("gifWait").hidden = false;
  $("gifMsg").textContent = "Couldn't make it";
  $("gifSub").textContent = msg;
  $("gifStop").hidden = true;
  paintGif();
}

async function showGif(e) {
  const url = await api.clip_result();
  if (!GF.id) return;
  GF.busy = false;
  $("gifWait").hidden = true;
  if (url) { $("gifImg").src = url; $("gifImg").hidden = false; $("gifStill").hidden = true; }
  $("gifBadge").textContent = `${fmt(e.size)} · ${e.format === "sticker" ? "512 × 512" : e.width + " px wide"} · ${e.fps} fps`;
  $("gifBadge").hidden = false;
  $("gifResult").textContent = `Saved as ${e.name}` + (url ? " · drag the picture into a chat" : ". It's big, so it isn't shown here.");
  $("gifCopy").hidden = $("gifReveal").hidden = false;
  $("gifGo").querySelector("span").textContent = "Make again";
  paintGif();
  $("gifCopy").focus({ preventScroll: true });
}

function wireGif() {
  const pick = (seg, key, num) => document.querySelectorAll(`#${seg} button`).forEach((x) => x.addEventListener("click", () => {
    if (GF.busy) return;
    GF[key] = num ? +x.dataset.v : x.dataset.v;
    if (key === "fmt") {   // stickers are short: pull the end in if the part is too long
      const { a, b } = gifRange();
      if (!Number.isNaN(a) && b - a > GIF_MAX[GF.fmt]) $("gifEnd").value = fmtT(a + GIF_MAX[GF.fmt]);
    }
    paintGif();
  }));
  pick("gifFmt", "fmt", false);
  pick("gifWidth", "width", true);
  pick("gifFps", "fps", true);
  for (const id of ["gifStart", "gifEnd"]) $(id).addEventListener("input", paintGif);
  for (const id of ["gifStart", "gifEnd"]) $(id).addEventListener("change", () => {
    const v = parseT($(id).value);
    if (!Number.isNaN(v)) $(id).value = fmtT(Math.min(GF.dur || v, v));
    paintGif();
  });
  $("gifLimit").addEventListener("input", () => { GF.limit = $("gifLimit").value.trim(); });
  $("gifUnit").addEventListener("change", () => { GF.unit = $("gifUnit").value; });
  $("gifGo").onclick = makeGif;
  $("gifStop").onclick = () => { api.clip_cancel(); };
  $("gifCopy").onclick = async () => {
    const r = await api.clip_copy();
    r.error ? toast(r.error, true) : toast(`Copied. Paste with ${MOD()}+V into a chat.`);
  };
  $("gifReveal").onclick = () => api.clip_reveal();
  $("gifImg").draggable = true;
  $("gifImg").addEventListener("dragstart", (e) => { e.preventDefault(); dragOut(() => api.drag_clip()); });
  $("gifClose").onclick = closeGif;
  $("gifVeil").addEventListener("mousedown", (e) => { if (e.target === $("gifVeil")) closeGif(); });
  $("gifBox").addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.stopPropagation(); closeGif(); }
    if (e.key === "Enter" && e.target.tagName === "INPUT" && !$("gifGo").disabled) makeGif();
    trapFocus($("gifBox"), e);
  });
  $("gifBtn").onclick = () => openGif($("gifBtn").dataset.id);
}

/* -------------------------------------------------------------- tutorial */

const TOUR = [
  { t: "Welcome to Condenser", x: "It shrinks videos, photos and music so they fit anywhere you need to send them. This tour takes about 30 seconds." },
  { sel: ["#modes"], t: "Four jobs in one", x: "Compress shrinks files. Convert changes the format, like a video to MP3. Fix turns, mirrors and crops. Clean takes out hidden info like GPS location. The big button does whatever tab is picked." },
  { sel: [".grp.target"], t: "Pick a size limit", x: "Type a size, or tap a preset like Discord or Email. Switch between KB, MB and GB with the unit button. Off just makes files smaller." },
  { sel: ["#level", "#speed"], t: "Pressure and speed", x: "Pressure trades size for quality. Instant uses your graphics chip and finishes in seconds; small targets get two careful passes so they stay sharp. Best quality takes longer." },
  { sel: [".col.waiting"], t: "Load the belt", x: "Drop files or whole folders on the window, even while it's pressing: they join the queue. Click a video to trim it or preview the quality first." },
  { sel: ["#go"], t: "Press", x: "Finished files land in Done, saved next to the originals with a name ending. Your originals are never touched." },
  { sel: ["#share"], t: "Share by code", x: "Get a 6-digit code. Phones scan the QR code; another computer types the code in Share › Receive." },
  { sel: ["#settingsBtn"], t: "Make it yours", x: "Nine themes, sounds, these explainers and this tutorial live in Settings. Hover over any button for a moment to see what it does." },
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
  if (S.mode !== "compress") setMode("compress");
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
  '.chip[data-mb="25"]': "25 MB: Gmail and most email attachments",
  '.chip[data-mb="50"]': "50 MB: Discord Nitro Basic",
  '.chip[data-mb="100"]': "100 MB: WhatsApp videos",
  '.chip[data-mb="500"]': "500 MB: Discord Nitro",
  "#trimBtn": "Keep only part of this video or song. A shorter clip gets more data per second, so it looks better at the same size.",
  "#previewBtn": "Press a 5-second piece with these settings and compare it with the original before pressing the whole video.",
  "#gifBtn": "Turn a few seconds of this video into a looping GIF, or an animated sticker for WhatsApp",
  "#copyBtn": "Copy the pressed file, then paste it straight into Discord, WhatsApp, an email or a folder",
  "#revealBtn": "Open the folder with the pressed file",
  "#saved": "Space Condenser has saved you so far, across every press",
  "#emptyPaste": "Paste a screenshot or copied files onto the belt",
  "#themeShuffle": "Jump to a random theme",
  "#pvPlay": "Open the 5-second sample in your video player to see it moving",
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
  "#outdir": "Where new files go. Normally right next to the originals.",
  "#tab-compress": "Shrink videos, photos, songs and PDFs to a size limit",
  "#tab-convert": "Change the format: MOV to MP4, a video to MP3, HEIC to JPG, WAV to MP3",
  "#tab-fix": "Turn sideways videos and photos, mirror them, or crop them for TikTok, Instagram or YouTube",
  "#tab-clean": "Take out hidden info like GPS location and camera details before you post",
  "#convVideo": "MP4 plays everywhere. The last three keep only the sound.",
  '[data-crop="9:16"]': "Tall, for TikTok, Shorts, Reels and stories",
  '[data-crop="4:5"]': "Portrait, the tallest Instagram feed post",
  '[data-crop="1:1"]': "Square",
  '[data-crop="16:9"]': "Wide, for YouTube and TVs",
  "#add": "Add files to the belt (Ctrl+O). Works while pressing too: they join the queue.",
  "#addFolder": "Add every video, photo and song in a folder. You can also drop folders on the window.",
  "#share": "Send files to phones and computers on your Wi-Fi, by code",
  "#clear": "Empty the belt. Your files stay where they are.",
  "#go": "Run everything waiting on the belt through the picked tab",
  "#settingsBtn": "Settings: themes, sounds, explainers, the right-click menu and updates",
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
    const mm = MODE[e.mode] || MODE.compress;
    if (e.done && e.mode && e.mode !== "compress") msg += ` ${e.done} file${e.done > 1 ? "s" : ""} ${mm.done}.`;
    else if (e.done) msg += ` ${e.done} file${e.done > 1 ? "s" : ""} pressed, ${fmt(e.before - e.after)} saved (${pct(e.before, e.after)}%).`;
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
  incoming(e) {   // files sent over from Explorer/Finder's right-click menu
    handleAdded(e.res);
    const n = (e.res.added || []).length;
    if (n) toast(`${n} file${n > 1 ? "s" : ""} added${S.running ? " to the queue" : ""}.`);
  },
  preview(e) {
    if (!PV.id) return;
    if (e.stage === "progress") $("pvBar").style.width = (e.frac * 100).toFixed(1) + "%";
    else if (e.stage === "frames") { $("pvBar").style.width = "100%"; $("pvMsg").textContent = "Lining up the same frame from both…"; }
    else if (e.stage === "error") previewFailed(e.message);
    else if (e.stage === "done") showPreview();
  },
  clip(e) {
    if (!GF.id) return;
    if (e.stage === "progress") {
      $("gifBar").style.width = (e.frac * 100).toFixed(1) + "%";
      if (e.attempt) $("gifMsg").textContent = `Squeezing it under the limit · try ${e.attempt + 1}`;
    } else if (e.stage === "error") gifFailed(e.message);
    else if (e.stage === "cancelled") { GF.busy = false; $("gifWait").hidden = true; if ($("gifStill").src) $("gifStill").hidden = false; paintGif(); }
    else if (e.stage === "done") showGif(e);
  },
  stats(e) { paintSaved(e.stats, true); },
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
  document.querySelectorAll("#sizeChips .chip").forEach((c) => c.addEventListener("click", () => {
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

  // tabs, and the settings of Convert, Fix and Clean
  const order = ["compress", "convert", "fix", "clean"];
  document.querySelectorAll("#modes [role=tab]").forEach((t) => t.addEventListener("click", () => { setMode(t.dataset.m); saveSoon(); }));
  $("modes").addEventListener("keydown", (e) => {
    const i = order.indexOf(S.mode);
    const n = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: order.length - 1 }[e.key];
    if (n === undefined) return;
    e.preventDefault();
    setMode(order[(n + order.length) % order.length], true);
    saveSoon();
  });
  const pick = (id, apply) => {
    const btns = [...document.querySelectorAll(`#${id} [role="radio"]`)];
    const val = (b) => b.dataset.v ?? b.dataset.crop;
    const choose = (b) => { apply(val(b)); paintModes(); renderStage(); saveSoon(); };
    btns.forEach((b) => b.addEventListener("click", () => choose(b)));
    $(id).addEventListener("keydown", (e) => {
      const i = btns.findIndex((b) => b.getAttribute("aria-checked") === "true");
      const n = e.key === "ArrowRight" ? i + 1 : e.key === "ArrowLeft" ? i - 1 : -9;
      if (n >= 0 && n < btns.length) { e.preventDefault(); choose(btns[n]); btns[n].focus(); }
    });
  };
  pick("convPhoto", (v) => { S.conv.photo = v; });
  pick("convAudio", (v) => { S.conv.audio = v; });
  pick("fixTurn", (v) => { S.fix.rotate = Number(v); });
  pick("cropChips", (v) => { S.fix.crop = v; });
  pick("cleanWhat", (v) => { S.clean = v; });
  $("convVideo").addEventListener("change", () => { S.conv.video = $("convVideo").value; paintNotes(); renderStage(); saveSoon(); });
  $("fixFlip").addEventListener("change", () => { S.fix.flip = $("fixFlip").checked; paintNotes(); renderStage(); saveSoon(); });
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
  $("emptyPaste").onclick = pasteIn;
  $("slab").addEventListener("dragstart", (e) => {
    e.preventDefault();
    if ($("slab").draggable) dragOut(() => api.drag_out([$("slab").dataset.id]));
  });
  $("copyBtn").onclick = () => copyJobs([$("copyBtn").dataset.id]);
  $("revealBtn").onclick = () => api.reveal($("revealBtn").dataset.id);
  $("cpSavedReset").onclick = async () => {
    const b = $("cpSavedReset");
    clearTimeout(b._t);
    if (!b.classList.contains("sure")) {
      b.classList.add("sure"); b.textContent = "Sure? Click again";
      b._t = setTimeout(() => { b.classList.remove("sure"); b.textContent = "Reset the counter"; }, 3000);
      return;
    }
    b.classList.remove("sure"); b.textContent = "Reset the counter";
    paintSaved(await api.reset_stats());
  };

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
    ul.addEventListener("dragstart", (e) => {
      const li = e.target.closest(".item");
      e.preventDefault();
      if (li && li.draggable) dragOut(() => api.drag_out(doneIds(li.dataset.id)));
    });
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
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "o") { e.preventDefault(); add(); }
    const typing = e.target.closest?.("input, textarea, select, [contenteditable]");
    const modal = S.drawer || T.on || !$("cpVeil").hidden || [...document.querySelectorAll(".mveil")].some((v) => !v.hidden);
    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && !typing && !modal) {
      const k = e.key.toLowerCase();
      if (k === "v") { e.preventDefault(); pasteIn(); }
      if (k === "c" && !String(window.getSelection())) {
        const sel = [...S.sel].filter((id) => S.jobs.find((j) => j.id === id && j.state === "done"));
        const st = stageJob();
        const ids = sel.length ? sel : st && st.state === "done" ? [st.id] : [];
        if (ids.length) { e.preventDefault(); copyJobs(ids); }
      }
    }
  });

  let depth = 0;
  const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
  const veil = (on) => {
    $("dropText").textContent = S.drawer ? "Drop to send" : S.running ? "Drop to join the queue" : "Drop to load the belt";
    $("dropveil").classList.toggle("on", on);
    const load = on && !S.drawer;
    $("machine").classList.toggle("hot", load);
    document.querySelector(".col.waiting").classList.toggle("hot", load);
  };
  window.addEventListener("dragenter", (e) => { if (!hasFiles(e) || S.dragOut) return; e.preventDefault(); depth++; veil(true); });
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
    $("cmText").textContent = '"Compress with Condenser" in Finder\'s Quick Actions';
  }
  $("maxmb").textContent = st.max_mb.toLocaleString();
  document.querySelectorAll("kbd[data-mod]").forEach((k) => { k.textContent = MOD(); });
  if (st.platform === "mac") TIPS["#add"] = TIPS["#add"].replace("Ctrl+O", "⌘O");
  const s = st.settings;
  $("target").value = s.target_mb || "";
  setLevel(s.level || "Balanced");
  setSpeed(s.speed || "instant");
  $("codec").value = s.codec || "auto";
  $("res").value = s.max_res === "auto" ? "auto" : s.max_res ? String(s.max_res) : "";
  $("imgfmt").value = s.img_format || "auto";
  $("fps").checked = !!s.fps_cap;
  S.conv = { video: s.conv_video || "mp4", photo: s.conv_photo || "jpg", audio: s.conv_audio || "mp3" };
  S.fix = { rotate: Number(s.fix_rotate) || 0, flip: !!s.fix_flip, crop: s.fix_crop || "" };
  S.clean = s.clean_what || "all";
  paintModes();
  setMode(s.mode || "compress");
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
  paintSaved(st.stats);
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
buildThemes();
wirePanel();
wireTrim();
wirePreview();
wireGif();
wireTour();
wireTips();
setLevel("Balanced");
setSpeed("instant");
paintModes();
setMode("compress");
renderStage();
if (window.pywebview && window.pywebview.api) init();
else window.addEventListener("pywebviewready", init);
