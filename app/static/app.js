/* خودنویس — vanilla JS single-page app (no build step). */
const $app = document.getElementById("app");
let CONFIG = {};
let pollTimer = null;

const STATUS_LABEL = {
  queued: "در صف",
  transcribing: "تبدیل گفتار به متن",
  diarizing: "تفکیک گویندگان",
  correcting: "بازخوانی و اصلاح متن",
  summarizing: "تنظیم صورت‌جلسه",
  done: "انجام‌شده",
  failed: "ناموفق",
};

// ---------- helpers ----------
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function fmtTime(sec) {
  sec = Math.floor(sec || 0);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  const mm = String(m).padStart(2, "0"), ss = String(s).padStart(2, "0");
  return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}
function parseTime(t) {
  if (t == null) return null;
  const parts = String(t).split(":").map(Number);
  if (parts.some(isNaN)) return null;
  return parts.reduce((a, p) => a * 60 + p, 0);
}
function pct(x) { return x == null ? "—" : Math.round(x * 100) + "%"; }
async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  if (res.status === 401 && path !== "/api/auth/login" && path !== "/api/me") {
    ME = null;
    renderLogin("نشست شما تمام شده. دوباره وارد شوید.");
    throw new Error("ابتدا وارد شوید.");
  }
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch {}
    throw new Error(msg);
  }
  return res.json();
}
const MAX_MB = () => CONFIG.max_upload_mb || 300;
const MAX_SEC = () => CONFIG.max_audio_seconds || 5400;
function probeDuration(file) {
  return new Promise(resolve => {
    const el = document.createElement("audio");
    const url = URL.createObjectURL(file);
    const done = v => { URL.revokeObjectURL(url); resolve(v); };
    el.preload = "metadata";
    el.onloadedmetadata = () => done(Number.isFinite(el.duration) ? el.duration : null);
    el.onerror = () => done(null);
    setTimeout(() => done(null), 8000);
    el.src = url;
  });
}
async function checkFile(file) {
  if (file.size > MAX_MB() * 1024 * 1024)
    return `حجم این فایل ${Math.round(file.size / 1048576)} مگابایت است. سقف مجاز ${MAX_MB()} مگابایت است.`;
  const d = await probeDuration(file);
  if (d && d > MAX_SEC()) return `مدت این فایل ${fmtTime(d)} است. سقف مجاز ${fmtTime(MAX_SEC())} است.`;
  return "";
}
function stopPolling() { if (pollTimer) clearTimeout(pollTimer); pollTimer = null; }

// ---------- router ----------
async function route() {
  if (recorder?.state === "recording" && location.hash !== "#/new") {
    history.replaceState(null, "", "#/new");
    document.getElementById("recState").textContent = "ابتدا ضبط را متوقف کنید.";
    return;
  }
  stopPolling();
  if (!ME) return renderLogin();
  const hash = location.hash || "#/";
  const m = hash.match(/^#\/meeting\/(\d+)/);
  document.querySelectorAll("[data-nav]").forEach((a) =>
    a.classList.toggle("active", a.dataset.nav === (hash.startsWith("#/actions") ? "actions" : hash.startsWith("#/search") ? "search"
      : hash.startsWith("#/settings") ? "settings" : hash === "#/" ? "meetings" : "")));
  try {
    if (hash === "#/new") await renderNew();
    else if (hash.startsWith("#/actions")) await renderActions();
    else if (hash.startsWith("#/search")) await renderSearch();
    else if (hash.startsWith("#/settings")) await renderSettingsPage();
    else if (hash.startsWith("#/join/")) await joinSeries(hash.slice(7));
    else if (m) await renderMeeting(Number(m[1]));
    else await renderList();
  } catch (e) {
    $app.innerHTML = `<div class="card error">${esc(e.message)}</div>`;
  }
}
window.addEventListener("hashchange", route);

// ---------- list ----------
async function renderList() {
  const meetings = await api("/api/meetings");
  if (location.hash && location.hash !== "#/") return; // user navigated away meanwhile
  const query = document.getElementById("meetingSearch")?.value || "";
  const hadSearchFocus = document.activeElement?.id === "meetingSearch";
  $app.innerHTML = `
    <section class="workspace-hero glass">
      <div>
        <p class="eyebrow">خودنویس</p>
        <h1>متن جلسه، بدون دوباره‌گوش‌دادن</h1>
        <p>صدای جلسه را ضبط کنید یا فایلش را بدهید. متن زمان‌دار و خلاصه همین‌جا آماده می‌شود.</p>
        <div class="hero-actions">
          <a href="#/new" class="btn primary">جلسهٔ جدید</a>
          <span class="limit-note">تا ${fmtTime(MAX_SEC())} و ${MAX_MB()} مگابایت</span>
        </div>
      </div>
      <div class="hero-wave" aria-hidden="true">${[10,18,28,44,62,38,86,118,74,40,58,98,132,88,52,32,50,72,48,32,18,10].map(height => `<i style="--height:${height}px"></i>`).join("")}</div>
    </section>
    <section class="card glass archive-card">
      <div class="result-meta">
        <h2>آرشیو جلسه‌ها</h2>
        ${meetings.length ? '<input id="meetingSearch" type="search" aria-label="جست‌وجو در عنوان جلسه‌ها" placeholder="جست‌وجوی عنوان جلسه">' : ""}
      </div>
      ${meetings.length ? `<ul class="list">${meetings.map(m => `
        <li data-title="${esc(m.title)}"><a href="#/meeting/${m.id}">
          <span><strong dir="auto">${esc(m.title)}</strong> <span class="chip">${KIND_LABEL[m.kind] || "جلسه"}</span>${m.series ? ` <span class="chip" dir="auto">${esc(m.series)}</span>` : ""}<small class="meeting-date">${new Date(m.created_at).toLocaleString("fa-IR", { dateStyle: "medium", timeStyle: "short" })}${m.duration ? " · " + fmtTime(m.duration) : ""}</small></span>
          <span class="badge ${esc(m.status)}">${STATUS_LABEL[m.status] || esc(m.status)}</span>
        </a></li>`).join("")}</ul><p id="noMatches" class="muted hidden">جلسه‌ای با این عنوان پیدا نشد.</p>`
        : '<p class="muted">هنوز ضبطی ثبت نشده.</p>'}
    </section>`;
  const search = document.getElementById("meetingSearch");
  if (search) {
    const normalize = value => value.trim().toLocaleLowerCase("fa").replace(/ي/g, "ی").replace(/ك/g, "ک").replace(/‌/g, " ");
    search.value = query;
    search.oninput = () => {
      const term = normalize(search.value);
      let count = 0;
      $app.querySelectorAll("[data-title]").forEach(row => {
        const match = normalize(row.dataset.title).includes(term);
        row.hidden = !match;
        if (match) count++;
      });
      document.getElementById("noMatches").classList.toggle("hidden", count !== 0);
    };
    search.oninput();
    if (hadSearchFocus) search.focus();
  }
  stopPolling();
  if (meetings.some((m) => !["done", "failed"].includes(m.status))) pollTimer = setTimeout(route, 4000);
}

// ---------- new meeting ----------
let recorder = null, recChunks = [], recBlob = null, recStart = 0, recTick = null;

const STATUS_ICON = { done: "✅", in_progress: "⏳", not_discussed: "⚠️", dropped: "✖️" };
const STATUS_TEXT = { done: "انجام‌شده", in_progress: "در جریان", not_discussed: "مطرح نشد", dropped: "لغوشده" };

async function renderNew() {
  $app.innerHTML = `
  <form class="card glass capture-card" id="newForm">
    <h1>جلسه جدید</h1>
    <p class="capture-intro">فایل جلسه رو بارگذاری کنید یا همین‌جا صدا رو ضبط کنید.</p>
    <div class="source-tabs">
      <button type="button" class="btn active" data-src="upload" aria-pressed="true">بارگذاری فایل</button>
      <button type="button" class="btn" data-src="record" aria-pressed="false">ضبط با میکروفون</button>
    </div>
    <div id="src-upload" class="file-zone">
      <strong id="fileName">یک فایل انتخاب کنید یا اینجا رها کنید</strong>
      <input type="file" aria-label="انتخاب فایل جلسه" name="file" accept="audio/*,video/*">
      <div class="muted small">MP3، M4A، WAV، OGG، WebM، MP4 یا MKV</div>
      <div class="limit-chips"><span>حداکثر ${MAX_MB()} مگابایت</span><span>حداکثر ${fmtTime(MAX_SEC())}</span></div>
    </div>
    <div id="src-record" class="hidden">
      <label><input id="recordConsent" type="checkbox" style="width:auto"> همهٔ شرکت‌کنندگان با ضبط جلسه موافق‌اند.</label>
      <div class="recorder">
        <button type="button" class="btn" id="recBtn">● شروع ضبط</button>
        <span id="recState" class="muted">ضبط در ${fmtTime(MAX_SEC())} خودکار متوقف می‌شود.</span>
        <div id="recSignal" class="hidden">
          <label for="recLevel">سطح ورودی میکروفون</label>
          <meter id="recLevel" min="-60" max="0" low="-45" high="-3" optimum="-18" value="-60"></meter>
          <output id="recDb" dir="ltr"></output>
          <div id="recWarning" role="status"></div>
        </div>
      </div>
      <audio id="recPreview" controls class="hidden"></audio>
    </div>

    <input type="hidden" name="quality_mode" value="standard">
    <fieldset class="kind-picker"><legend>نوع ضبط</legend>
      ${Object.entries(KIND_LABEL).map(([k, l], i) => `<label><input type="radio" name="kind" value="${k}" ${i ? "" : "checked"}><span>${l}</span></label>`).join("")}
    </fieldset>
    <label for="meetingTitle">عنوان (اختیاری)</label>
    <input id="meetingTitle" name="title" dir="auto" placeholder="نام این ضبط">
    <div class="form-grid">
      <div><label for="lang">زبان گفت‌وگو</label><select id="lang" name="language">
        <option value="fa">فارسی</option><option value="en">انگلیسی</option><option value="auto">فارسی و انگلیسی (تشخیص خودکار)</option></select></div>
      <div><label for="outLang">زبان خروجی</label><select id="outLang" name="output_language"><option value="fa">فارسی</option><option value="en">انگلیسی</option></select></div>
    </div>
    <details class="more-fields"><summary>جزئیات بیشتر (اختیاری)</summary>
      ${ME.teams.length ? `<label for="teamPick">ثبت برای</label><select id="teamPick" name="team_id"><option value="">خودم (شخصی)</option>${ME.teams.map(t => `<option value="${t.id}">تیم ${esc(t.name)}</option>`).join("")}</select>` : ""}
      <label for="series">سری</label>
      <input id="series" name="series" dir="auto" list="seriesList" placeholder="مثلاً «جلسهٔ هفتگی تیم» یا «درس شبکه»">
      <datalist id="seriesList"></datalist>
      <p class="muted small">ضبط‌های یک سری کنار هم می‌مانند، اقدام‌های باز جلسهٔ قبل پیگیری می‌شوند و می‌شود از کل سری پرسید.</p>
      <div id="agendaWrap"><label for="agenda">دستور جلسه</label><textarea id="agenda" name="agenda" dir="auto" rows="3" placeholder="هر مورد در یک خط"></textarea></div>
      <div id="criteriaWrap" class="hidden"><label for="criteria">معیارهای ارزیابی مصاحبه</label>
        <textarea id="criteria" name="criteria" dir="auto" rows="3" placeholder="هر معیار در یک خط؛ مثلاً «حل مسئله»"></textarea></div>
      <label for="attach">پیوست (اسلاید، رزومه یا سند جلسه؛ TXT، MD، CSV یا DOCX تا ۵ مگابایت)</label>
      <input id="attach" type="file" name="attachment" accept=".txt,.md,.csv,.docx">
    </details>
    <div id="formError" class="error" role="alert"></div>
    <div class="progress hidden" id="upProg"><div style="width:0"></div></div>
    <p><button class="btn primary" type="submit" id="submitBtn">تبدیل به متن</button></p>
  </form>`;

  const syncKind = () => {
    const kind = $app.querySelector("[name=kind]:checked").value;
    document.getElementById("criteriaWrap").classList.toggle("hidden", kind !== "interview");
    document.getElementById("agendaWrap").classList.toggle("hidden", !["meeting", "class"].includes(kind));
  };
  $app.querySelectorAll("[name=kind]").forEach(r => r.onchange = syncKind);
  api("/api/series").then(list => {
    document.getElementById("seriesList").innerHTML = list.map(s => `<option value="${esc(s.name)}">`).join("");
  }).catch(() => {});
  const picker = $app.querySelector('[name=file]');
  const showPicked = async file => {
    const err = document.getElementById("formError");
    document.getElementById("fileName").textContent = file?.name || "یک فایل انتخاب کنید یا اینجا رها کنید";
    err.textContent = file ? await checkFile(file) : "";
    return !err.textContent;
  };
  picker.onchange = async () => {
    if (!(await showPicked(picker.files[0]))) picker.value = "";
  };
  const dropZone = document.getElementById("src-upload");
  let droppedFile = null;
  picker.addEventListener("change", () => { droppedFile = null; });
  dropZone.addEventListener("dragover", event => {
    event.preventDefault();
    dropZone.classList.add("dragging");
  });
  dropZone.addEventListener("dragleave", event => {
    if (!dropZone.contains(event.relatedTarget)) dropZone.classList.remove("dragging");
  });
  dropZone.addEventListener("drop", event => {
    event.preventDefault();
    dropZone.classList.remove("dragging");
    if (document.getElementById("submitBtn").disabled) return;
    const file = event.dataTransfer?.files[0];
    if (!file) return;
    showPicked(file).then(ok => { droppedFile = ok ? file : null; });
  });
  recBlob = null;
  let source = "upload";
  const setSourceLock = locked => {
    $app.querySelectorAll("[data-src], #submitBtn").forEach(el => el.disabled = locked);
  };
  $app.querySelectorAll("[data-src]").forEach((b) => b.onclick = () => {
    source = b.dataset.src;
    $app.querySelectorAll("[data-src]").forEach(x => {
      x.classList.toggle("active", x === b);
      x.setAttribute("aria-pressed", String(x === b));
    });
    document.getElementById("src-upload").classList.toggle("hidden", source !== "upload");
    document.getElementById("src-record").classList.toggle("hidden", source !== "record");
  });
  document.getElementById("recBtn").onclick = () => toggleRecording(setSourceLock);
  document.getElementById("newForm").onsubmit = async (ev) => {
    ev.preventDefault();
    const form = ev.target;
    const err = document.getElementById("formError");
    err.textContent = "";
    const fd = new FormData(form);
    if (fd.get("team_id") === "") fd.delete("team_id");
    const att = fd.get("attachment");
    if (att instanceof File && !att.name) fd.delete("attachment");
    else if (att instanceof File && att.size > 5 * 1024 * 1024) { err.textContent = "حجم پیوست بیشتر از ۵ مگابایت است."; return; }
    if (source === "record") {
      if (!recBlob) { err.textContent = "اول صدا را ضبط و سپس متوقف کنید."; return; }
      const ext = recBlob.type.includes("mp4") ? "m4a" : recBlob.type.includes("ogg") ? "ogg" : "webm";
      fd.set("file", recBlob, `recording-${new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-")}.${ext}`);
    } else if (droppedFile) {
      fd.set("file", droppedFile);
    } else if (!picker.files.length) {
      err.textContent = "یک فایل انتخاب کنید."; return;
    }
    const chosen = fd.get("file");
    if (chosen instanceof File && chosen.size) {
      const problem = await checkFile(chosen);
      if (problem) { err.textContent = problem; return; }
    }
    // XHR so we can show upload progress for large files
    const xhr = new XMLHttpRequest();
    const prog = document.getElementById("upProg");
    prog.classList.remove("hidden");
    document.getElementById("submitBtn").disabled = true;
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) prog.firstElementChild.style.width = (e.loaded / e.total) * 100 + "%"; };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        recBlob = null;
        location.hash = `#/meeting/${JSON.parse(xhr.responseText).id}`;
      } else {
        let msg = xhr.statusText;
        try { msg = JSON.parse(xhr.responseText).detail; } catch {}
        err.textContent = xhr.status === 413 ? `حجم فایل بیشتر از ${MAX_MB()} مگابایت است.` : "ارسال ناموفق بود: " + msg;
        document.getElementById("submitBtn").disabled = false;
      }
    };
    xhr.onerror = () => { err.textContent = "ارسال ناموفق بود. اتصال شبکه را بررسی کنید."; document.getElementById("submitBtn").disabled = false; };
    xhr.open("POST", "/api/meetings");
    xhr.send(fd);
  };
}

function monitorRecordingLevel(stream) {
  const panel = document.getElementById("recSignal");
  const level = document.getElementById("recLevel");
  const readout = document.getElementById("recDb");
  const warning = document.getElementById("recWarning");
  let context;
  try {
    context = new AudioContext();
    const source = context.createMediaStreamSource(stream);
    const analyser = context.createAnalyser();
    analyser.fftSize = 4096;
    source.connect(analyser);
    const samples = new Float32Array(analyser.fftSize);
    let quietFrames = 0;
    let peakFrames = 0;
    let message = "";
    panel.classList.remove("hidden");
    warning.textContent = "";
    context.resume().catch(() => {
      warning.textContent = "اندازه‌گیری سطح صدا در این مرورگر در دسترس نیست.";
    });
    const timer = setInterval(() => {
      if (context.state !== "running") return;
      analyser.getFloatTimeDomainData(samples);
      let energy = 0;
      let peak = 0;
      for (const sample of samples) {
        energy += sample * sample;
        peak = Math.max(peak, Math.abs(sample));
      }
      const db = Math.max(-60, 10 * Math.log10(energy / samples.length));
      level.value = db;
      readout.textContent = db.toFixed(0) + " dBFS";
      quietFrames = db < -45 ? quietFrames + 1 : 0;
      peakFrames = peak >= 0.99 ? peakFrames + 1 : 0;
      const next = peakFrames >= 3 ? "صدا به سقف ورودی می‌رسد. کمی از میکروفون فاصله بگیرید."
        : quietFrames >= 12 ? "صدای ورودی کم است یا کسی صحبت نمی‌کند. اگر کسی در حال صحبت است، میکروفون را نزدیک‌تر کنید." : "";
      if (next !== message) {
        warning.textContent = next;
        message = next;
      }
    }, 250);
    return () => {
      clearInterval(timer);
      source.disconnect();
      void context.close().catch(() => {});
      panel.classList.add("hidden");
    };
  } catch {
    if (context) void context.close().catch(() => {});
    return () => {};
  }
}

async function toggleRecording(lock) {
  const btn = document.getElementById("recBtn");
  const state = document.getElementById("recState");
  const preview = document.getElementById("recPreview");
  if (recorder && recorder.state === "recording") {
    btn.disabled = true;
    recorder.stop();
    return;
  }
  if (!document.getElementById("recordConsent").checked) {
    state.textContent = "برای شروع ضبط، رضایت شرکت‌کنندگان را تأیید کنید.";
    return;
  }
  if (!navigator.mediaDevices?.getUserMedia) {
    state.textContent = "ضبط با مرورگر فقط روی HTTPS یا localhost کار می‌کند. فعلاً فایل را بارگذاری کنید.";
    return;
  }
  let stream;
  btn.disabled = true;
  lock(true);
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: false, noiseSuppression: true, autoGainControl: true } });
    if (!btn.isConnected) {
      stream.getTracks().forEach(t => t.stop());
      return;
    }
    recBlob = null;
    recChunks = [];
    recorder = new MediaRecorder(stream);
    recorder.ondataavailable = (e) => e.data.size && recChunks.push(e.data);
    let stopMeter = () => {};
    recorder.onstop = () => {
      stopMeter();
      stream.getTracks().forEach((t) => t.stop());
      clearInterval(recTick);
      recBlob = new Blob(recChunks, { type: recorder.mimeType });
      btn.disabled = false;
      lock(false);
      if (preview.src) URL.revokeObjectURL(preview.src);
      preview.src = URL.createObjectURL(recBlob);
      preview.classList.remove("hidden");
      btn.textContent = "● ضبط مجدد";
      const capped = (Date.now() - recStart) / 1000 >= MAX_SEC();
      state.innerHTML = `${capped ? "به سقف زمان رسیدید. " : ""}ضبط شد ${fmtTime(Math.min((Date.now() - recStart) / 1000, MAX_SEC()))} • برای ادامه بزنید روی <b>تبدیل به متن</b>.`;
      window.onbeforeunload = null;
    };
    recorder.start(10000);
    stopMeter = monitorRecordingLevel(stream);
    btn.disabled = false;
    recStart = Date.now();
    btn.textContent = "■ توقف ضبط";
    preview.classList.add("hidden");
    recTick = setInterval(() => {
      if ((Date.now() - recStart) / 1000 >= MAX_SEC() && recorder.state === "recording") {
        recorder.stop();
        return;
      }
      state.innerHTML = `<span class="rec-dot" style="display:inline-block"></span> در حال ضبط… ${fmtTime((Date.now() - recStart) / 1000)}`;
    }, 500);
    window.onbeforeunload = () => "Recording in progress";
  } catch (e) {
    stream?.getTracks().forEach(t => t.stop());
    btn.disabled = false;
    lock(false);
    state.textContent = "میکروفون در دسترس نیست • " + e.message;
  }
}

// ---------- meeting detail ----------
const KIND_LABEL = { meeting: "جلسه", class: "کلاس", interview: "مصاحبه", call: "تماس", note: "یادداشت صوتی" };
const meetingTab = {};
const askHistory = {};

function timeChip(t) {
  const sec = parseTime(t);
  return sec == null ? "" : `<button type="button" class="time-link" data-seek="${sec}">${fmtTime(sec)}</button>`;
}
function block(title, body, extra = "") {
  return body ? `<section class="out-block ${extra}"><h3>${title}</h3>${body}</section>` : "";
}
function rowsList(items, fn) {
  return items && items.length ? `<ul class="out-list">${items.map(x => `<li>${fn(x)}</li>`).join("")}</ul>` : "";
}

function renderOutput(m) {
  const x = m.minutes;
  if (!x) return `<p class="muted">${["done", "failed"].includes(m.status) ? "خروجی‌ای ساخته نشد." : "خروجی بعد از آماده شدن متن ساخته می‌شود."}</p>`;
  const t = s => `<span dir="auto">${esc(s)}</span>`;
  let h = "";
  if (!CONFIG.llm_configured) h += `<p class="note-warn">مدل هوش مصنوعی وصل نیست. این خروجی با قواعد ساده استخراج شده و باید بازبینی شود.</p>`;
  h += block("خلاصه", x.summary ? `<p dir="auto">${esc(x.summary)}</p>` : "");
  h += block("نکات کلیدی", rowsList(x.key_points, t));
  (x.sections || []).forEach(s => { h += block(`${esc(s.title || "بخش")} ${timeChip(s.start)}`, rowsList(s.points, t)); });
  h += block("تعریف‌ها", rowsList(x.definitions, d => `<b dir="auto">${esc(d.term)}</b>: ${t(d.definition)} ${timeChip(d.time)}`));
  h += block("فرمول‌ها و قاعده‌ها", rowsList(x.formulas, d => `<code dir="ltr">${esc(d.formula)}</code> ${t(d.note || "")} ${timeChip(d.time)}`));
  h += block("نکته‌های مورد تأکید", rowsList(x.emphasis, d => `${t(d.text)} ${timeChip(d.time)}`));
  h += block(`تصمیم‌ها (${x.decisions.length})`, x.decisions.length ? rowsList(x.decisions, d => `${t(d.text)} ${timeChip(d.time)}`) : (m.kind === "meeting" ? `<p class="muted">تصمیم قطعی‌ای ثبت نشد.</p>` : ""));
  if (x.action_items.length || m.kind === "meeting" || m.kind === "call") {
    h += block(`${m.kind === "call" || m.kind === "note" ? "پیگیری‌ها" : "اقدام‌ها"} (${x.action_items.length})`, x.action_items.length ? `
      <p class="muted small no-print">برای ویرایش، روی مسئول یا موعد بزنید.</p>
      <table id="actionsTable"><thead><tr><th>کار</th><th>مسئول</th><th>موعد</th><th></th></tr></thead><tbody>
      ${x.action_items.map((a, i) => `<tr><td dir="auto">${esc(a.task)}</td>
        <td dir="auto" contenteditable data-i="${i}" data-f="owner" class="${a.owner ? "" : "missing"}">${esc(a.owner || "نامشخص")}</td>
        <td dir="auto" contenteditable data-i="${i}" data-f="due" class="${a.due ? "" : "missing"}">${esc(a.due || "نامشخص")}</td>
        <td>${timeChip(a.time)}</td></tr>`).join("")}</tbody></table>` : `<p class="muted">موردی پیدا نشد.</p>`);
  }
  h += block("تکلیف‌ها", rowsList(x.homework, d => `${t(d.task)}${d.due ? ` <span class="chip">موعد: ${esc(d.due)}</span>` : ""} ${timeChip(d.time)}`));
  h += block("پرسش و پاسخ", rowsList(x.qa, d => `<b dir="auto">${esc(d.question)}</b> ${timeChip(d.time)}<br>${d.answer ? t(d.answer) : '<span class="muted">بی‌پاسخ ماند</span>'}`));
  if (x.evaluation && x.evaluation.length) {
    h += block("ارزیابی", `<table><thead><tr><th>معیار</th><th>امتیاز</th><th>شاهد</th></tr></thead><tbody>${x.evaluation.map(e => `<tr>
      <td dir="auto">${esc(e.criterion)}</td><td class="score-cell">${e.score != null ? esc(e.score) + "/۵" : "—"}</td>
      <td dir="auto">${esc(e.evidence || "")} ${timeChip(e.time)}</td></tr>`).join("")}</tbody></table>
      <p class="muted small">امتیازها پیشنهاد مدل از روی حرف‌های همین ضبط‌اند و جای قضاوت مصاحبه‌گر را نمی‌گیرند.</p>`);
  }
  h += block("موارد باز", rowsList(x.open_questions, t));
  h += block("سرفصل‌ها", rowsList(x.topics, d => `${t(d.title)} ${timeChip(d.start)}`));
  h += renderFollowupsFa(m);
  return h || `<p class="muted">خروجی خالی است.</p>`;
}

function renderFollowupsFa(m) {
  const f = m.followups || [];
  if (!f.length) return "";
  const label = { done: "انجام شد", in_progress: "در جریان", not_discussed: "مطرح نشد", dropped: "کنار گذاشته شد" };
  return block(`پیگیری از جلسه‌های قبلی سری «${esc(m.series)}»`, rowsList(f, x =>
    `<span dir="auto">${esc(x.task)}</span>${x.owner ? ` <span class="chip">${esc(x.owner)}</span>` : ""} <span class="fu-status fu-${x.status}">${label[x.status] || x.status}</span>
     ${x.note ? `<br><span class="muted small" dir="auto">${esc(x.note)}</span>` : ""}`));
}

function renderStats(m) {
  const a = m.analytics;
  if (!a) return `<p class="muted">آمار بعد از پایان پردازش آماده می‌شود.</p>`;
  const names = m.speaker_names || {};
  const sp = a.speakers || [];
  let h = `<div class="tiles">
    <div class="tile"><div class="k">مدت</div><div class="v">${fmtTime(a.duration_seconds || m.duration)}</div></div>
    <div class="tile"><div class="k">گوینده‌ها</div><div class="v">${sp.length || "—"}</div></div>
    <div class="tile"><div class="k">تصمیم‌ها</div><div class="v">${a.decisions ?? "—"}</div></div>
    <div class="tile"><div class="k">اقدام‌ها</div><div class="v">${a.action_items ?? "—"}</div></div>
    <div class="tile"><div class="k">سکوت</div><div class="v">${pct(a.silence_share)}</div></div></div>`;
  if (sp.length) {
    h += `<h3>سهم حرف زدن</h3>${sp.map(s => `<div class="bar-row"><span dir="auto">${esc(speakerLabel(s.speaker, names))}</span>
      <div class="bar"><div style="width:${Math.round(s.share * 100)}%"></div></div><span class="val">${Math.round(s.share * 100)}٪</span></div>`).join("")}
      <table class="small"><thead><tr><th>گوینده</th><th>زمان صحبت</th><th>نوبت‌ها</th><th>طولانی‌ترین صحبت</th><th>سرعت (کلمه در دقیقه)</th></tr></thead><tbody>
      ${sp.map(s => `<tr><td dir="auto">${esc(speakerLabel(s.speaker, names))}</td><td>${fmtTime(s.talk_seconds)}</td><td>${s.turns}</td>
        <td>${fmtTime(s.longest_monologue)}</td><td>${s.words_per_minute ?? "—"}</td></tr>`).join("")}</tbody></table>`;
    if (sp.length === 1) h += `<p class="muted small">تفکیک گوینده روی این سرور خاموش است، برای همین همهٔ متن به یک گوینده نسبت داده شده.</p>`;
  }
  return h;
}

function renderAsk(m) {
  const hist = askHistory[m.id] || [];
  return `<div class="ask-box">
    <div id="askLog" class="ask-log">${hist.length ? hist.map(askBubble).join("") : `<p class="muted">دربارهٔ همین ${KIND_LABEL[m.kind] || "جلسه"} بپرسید؛ مثلاً «چه کسی مسئول پیگیری شد؟» یا «چرا تاریخ عوض شد؟». پاسخ با ارجاع به لحظهٔ گفت‌وگو می‌آید.</p>`}</div>
    <form id="askForm" class="ask-form"><input id="askInput" dir="auto" autocomplete="off" placeholder="پرسش خود را بنویسید" maxlength="1000">
    <button class="btn primary" type="submit">بپرس</button></form></div>`;
}
function askBubble(x) {
  return `<div class="q" dir="auto">${esc(x.q)}</div><div class="a"><p dir="auto">${esc(x.a)}</p>
    ${(x.citations || []).length ? `<ul class="cites">${x.citations.map(c => `<li>${x.multi
      ? `<a href="#/meeting/${c.meeting_id}" dir="auto">${esc(c.title || "جلسه " + c.meeting_id)}</a> ${c.time != null ? fmtTime(c.time) : ""}`
      : timeChip(c.time)} <span dir="auto">${esc(c.quote)}</span></li>`).join("")}</ul>` : ""}</div>`;
}
async function submitAsk(form, url, key, extra = {}, multi = false) {
  const input = form.querySelector("input");
  const q = input.value.trim();
  if (!q) return;
  const hist = askHistory[key] = askHistory[key] || [];
  const log = document.getElementById("askLog");
  input.value = ""; input.disabled = true;
  log.innerHTML = hist.map(askBubble).join("") + `<div class="q" dir="auto">${esc(q)}</div><div class="a muted">در حال جست‌وجو و نوشتن پاسخ…</div>`;
  try {
    const r = await api(url, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: q, history: hist.map(h => ({ q: h.q, a: h.a })), ...extra }) });
    hist.push({ q, a: r.answer, citations: r.citations, multi });
  } catch (e) { hist.push({ q, a: "خطا: " + e.message, citations: [] }); }
  log.innerHTML = hist.map(askBubble).join("");
  input.disabled = false; input.focus();
  wireSeek();
}

function wireSeek() {
  $app.querySelectorAll("[data-seek]").forEach(b => b.onclick = () => {
    const player = document.getElementById("player");
    if (!player) return;
    player.currentTime = Number(b.dataset.seek) || parseTime(b.dataset.seek) || 0;
    player.play().catch(() => {});
    player.scrollIntoView({ block: "nearest", behavior: "smooth" });
  });
}

async function renderMeeting(id) {
  const m = await api(`/api/meetings/${id}`);
  if (location.hash !== `#/meeting/${id}`) return;
  if (document.activeElement?.id === "askInput" || document.activeElement?.closest?.("#actionsTable, .speakers-edit, .transcript textarea")) {
    stopPolling(); pollTimer = setTimeout(() => renderMeeting(id).catch(() => {}), 3000); return;
  }
  const busy = !["done", "failed"].includes(m.status);
  const full = m.access === "full";
  const tab = meetingTab[id] || "output";
  const hasRows = (m.transcript || []).length > 0;
  const date = new Date(m.created_at).toLocaleString("fa-IR", { dateStyle: "medium", timeStyle: "short" });
  $app.innerHTML = `
    <section class="card glass result-header">
      <div class="result-meta">
        <div><span class="chip">${KIND_LABEL[m.kind] || "جلسه"}</span>${m.series ? ` <span class="chip" dir="auto">${esc(m.series)}</span>` : ""}
          <h1 dir="auto">${esc(m.title)}</h1><p class="muted small">${date}${m.duration ? " · " + fmtTime(m.duration) : ""}</p></div>
        <span class="badge ${m.status}">${STATUS_LABEL[m.status] || esc(m.status)}</span>
      </div>
      ${busy ? `<div class="progress" aria-label="پیشرفت مرحله"><div style="width:${Math.round((m.progress || 0) * 100)}%"></div></div>` : ""}
      ${m.status === "failed" ? `<p class="error" role="alert">${esc(m.error)}</p><button class="btn" id="retryBtn">تلاش مجدد</button>` : ""}
      ${hasRows && !m.audio_deleted ? `<audio id="player" controls preload="metadata" src="/api/meetings/${id}/audio"></audio>` : ""}
      ${m.audio_deleted ? `<p class="muted small">فایل صوتی این ضبط حذف شده؛ متن و خروجی باقی مانده‌اند.</p>` : ""}
      ${!full ? `<p class="muted small">این ضبط از طریق عضویت در سری «${esc(m.series)}» با شما به اشتراک گذاشته شده؛ فقط خروجی و متن را می‌بینید.</p>` : ""}
      ${m.status === "done" ? `<div class="actions no-print">
        <a class="btn" href="/api/meetings/${id}/export.docx">Word</a>
        <button class="btn" id="pdfBtn">PDF</button>
        <a class="btn" href="/api/meetings/${id}/export.md">Markdown</a>
        <button class="btn" id="copyAll">کپی خروجی</button>
        ${full ? `<button class="btn" id="emailBtn">ایمیل</button>
        <button class="btn" id="shareBtn">${m.share_token ? "لینک اشتراک" : "ساخت لینک اشتراک"}</button>
        <button class="btn" id="regenBtn">بازسازی خروجی</button>
        <details class="more"><summary class="btn">بیشتر</summary><div class="more-menu">
          ${!m.audio_deleted ? `<button class="btn" id="delAudio">حذف فایل صوتی</button>` : ""}
          <button class="btn danger" id="delMeeting">حذف کامل</button></div></details>` : ""}
      </div>
      ${full ? `<div class="owner-row no-print">${teamSelect(m)}</div>` : ""}
      <div id="shareBox" class="share-box ${m.share_token ? "" : "hidden"}">
        ${m.share_token ? `<input readonly dir="ltr" id="shareUrl" value="${location.origin}/share.html#${esc(m.share_token)}">
        <button class="btn" id="copyShare">کپی</button><button class="btn danger" id="revokeShare">باطل کردن</button>
        <span class="muted small">${m.share_views ? `${m.share_views.toLocaleString("fa-IR")} بازدید · آخرین بار ${new Date(m.share_last_view).toLocaleString("fa-IR", { dateStyle: "short", timeStyle: "short" })}` : "هنوز بازدیدی نداشته"} · صدا با لینک فرستاده نمی‌شود</span>` : ""}
      </div>` : ""}
    </section>
    ${hasRows || m.minutes ? `
    <nav class="tabs no-print" role="tablist">
      ${[["output", "خروجی"], ["text", "متن کامل"], ["ask", "پرسش"], ["stats", "آمار"]].map(([k, l]) =>
        `<button role="tab" data-tab="${k}" aria-selected="${k === tab}" class="${k === tab ? "active" : ""}">${l}</button>`).join("")}
    </nav>
    <section class="card glass tab-panel">${tab === "output" ? renderOutput(m) : tab === "text" ? renderTranscript(m) : tab === "ask" ? renderAsk(m) : renderStats(m)}</section>` : ""}`;

  $app.querySelectorAll("[data-tab]").forEach(b => b.onclick = () => { meetingTab[id] = b.dataset.tab; renderMeeting(id); });
  wireSeek();
  if (tab === "output" && m.minutes && full) wireActionEditor(m);
  if (tab === "text") { if (full) { wireSpeakerEditor(m); wireCaptionEditor(m); } wireTranscriptFilters(); }
  if (!full) {  // series members read only
    $app.querySelectorAll("[contenteditable]").forEach(el => el.removeAttribute("contenteditable"));
    $app.querySelectorAll("[data-edit-caption]").forEach(el => el.remove());
    $app.querySelector(".speakers-edit")?.closest(".card")?.remove();
  }
  if (tab === "ask") {
    const f = document.getElementById("askForm");
    f.onsubmit = ev => { ev.preventDefault(); submitAsk(f, `/api/meetings/${id}/ask`, id); };
  }
  const on = (elId, fn) => { const el = document.getElementById(elId); if (el) el.onclick = fn; };
  on("pdfBtn", () => { meetingTab[id] = "output"; renderMeeting(id).then(() => window.print()); });
  on("copyAll", async () => {
    const b = document.getElementById("copyAll");
    const panel = $app.querySelector(".tab-panel");
    try { await navigator.clipboard.writeText(panel ? panel.innerText : ""); b.textContent = "کپی شد"; }
    catch { b.textContent = "کپی در دسترس نیست"; }
  });
  on("emailBtn", () => openEmail(id).catch(e => alert(e.message)));
  const ts = document.getElementById("teamSel");
  if (ts) ts.onchange = async () => {
    try { await api(`/api/meetings/${id}/team`, json("PATCH", { team_id: ts.value ? Number(ts.value) : null })); }
    catch (e) { alert(e.message); }
    renderMeeting(id);
  };
  on("shareBtn", async () => { await api(`/api/meetings/${id}/share`, { method: "POST" }); renderMeeting(id); });
  on("copyShare", async () => { const i = document.getElementById("shareUrl"); i.select(); try { await navigator.clipboard.writeText(i.value); } catch {} });
  on("revokeShare", async () => {
    if (!confirm("لینک باطل شود؟ کسانی که آن را دارند دیگر نمی‌توانند صفحه را ببینند.")) return;
    await api(`/api/meetings/${id}/share`, { method: "DELETE" }); renderMeeting(id);
  });
  on("regenBtn", async () => {
    if (!confirm("خروجی دوباره ساخته شود؟ ویرایش‌های دستی اقدام‌ها جایگزین می‌شوند.")) return;
    await api(`/api/meetings/${id}/regenerate?scope=minutes`, { method: "POST" }); renderMeeting(id);
  });
  on("delAudio", async () => {
    if (!confirm("فایل صوتی حذف شود؟ متن و خروجی می‌مانند ولی پخش از روی زمان دیگر ممکن نیست.")) return;
    await api(`/api/meetings/${id}/audio`, { method: "DELETE" }); renderMeeting(id);
  });
  on("delMeeting", async () => {
    if (!confirm("این ضبط و همهٔ متن و خروجی آن برای همیشه حذف شود؟")) return;
    await api(`/api/meetings/${id}`, { method: "DELETE" }); location.hash = "#/";
  });
  on("retryBtn", async () => {
    document.getElementById("retryBtn").disabled = true;
    try { await api(`/api/meetings/${id}/regenerate?scope=full`, { method: "POST" }); await renderMeeting(id); }
    catch (e) { document.querySelector(".result-header .error").textContent = e.message; }
  });
  stopPolling();
  if (busy) pollTimer = setTimeout(() => renderMeeting(id).catch(() => {}), 3000);
}

function wireTranscriptFilters() {
  [["onlyReview", ".seg:not(.review)"], ["onlyVoiceReview", ".seg"]].forEach(([idName]) => {
    const box = document.getElementById(idName);
    if (!box) return;
    box.onchange = () => $app.querySelectorAll(".transcript .seg").forEach(seg => {
      const keep = idName === "onlyReview" ? seg.classList.contains("review") : seg.querySelector(".spk")?.textContent.includes("؟");
      seg.classList.toggle("hidden", box.checked && !keep);
    });
  });
}

function wireCaptionEditor(m) {
  $app.querySelectorAll("[data-edit-caption]").forEach(btn => btn.onclick = () => {
    const i = Number(btn.dataset.editCaption);
    const row = m.transcript[i];
    const txt = btn.closest(".txt");
    txt.innerHTML = `<textarea dir="auto">${esc(row.text)}</textarea><div class="actions"><button class="btn primary" data-save>ذخیره</button><button class="btn" data-cancel>انصراف</button></div>`;
    txt.querySelector("textarea").focus();
    txt.querySelector("[data-cancel]").onclick = () => renderMeeting(m.id);
    txt.querySelector("[data-save]").onclick = async () => {
      const replacement = txt.querySelector("textarea").value.trim();
      if (!replacement || replacement === row.text) return renderMeeting(m.id);
      try {
        await api(`/api/meetings/${m.id}/caption`, { method: "PATCH", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ index: i, original: row.text, replacement }) });
      } catch (e) { alert(e.message); }
      renderMeeting(m.id);
    };
  });
}

// ---------- search & ask across recordings ----------
async function renderSearch() {
  const params = new URLSearchParams(location.hash.split("?")[1] || "");
  const q = params.get("q") || "";
  const series = await api("/api/series");
  $app.innerHTML = `
    <section class="card glass">
      <h1>جست‌وجو و پرسش</h1>
      <p class="capture-intro">برای پیدا کردن یک عبارت <b>جست‌وجو</b> کنید. برای گرفتن جواب از حرف‌های چند جلسه <b>بپرسید</b>.</p>
      <form id="searchForm" class="inline-form"><input id="q" type="search" dir="auto" value="${esc(q)}" placeholder="مثلاً «بودجه» یا «اسکای‌روم»"><button class="btn primary">جست‌وجو</button></form>
      <div id="results"></div>
    </section>
    <section class="card glass">
      <h2>پرسش از مجموعهٔ جلسه‌ها</h2>
      <label for="askSeries">محدوده</label>
      <select id="askSeries"><option value="">۱۲ ضبط آخر</option>${series.map(s => `<option value="${esc(s.name)}">سری «${esc(s.name)}» (${s.meetings})</option>`).join("")}</select>
      <div class="ask-box"><div id="askLog" class="ask-log">${(askHistory.all || []).map(askBubble).join("") || `<p class="muted">مثلاً «در سه جلسهٔ آخر دربارهٔ این خطا چه تصمیمی گرفتیم؟»</p>`}</div>
      <form id="askForm" class="ask-form"><input id="askInput" dir="auto" autocomplete="off" placeholder="پرسش خود را بنویسید" maxlength="1000"><button class="btn primary">بپرس</button></form></div>
    </section>`;
  document.getElementById("searchForm").onsubmit = ev => { ev.preventDefault(); location.hash = "#/search?q=" + encodeURIComponent(document.getElementById("q").value.trim()); };
  const f = document.getElementById("askForm");
  f.onsubmit = ev => { ev.preventDefault(); const sv = document.getElementById("askSeries").value; submitAsk(f, "/api/ask", "all", sv ? { series: sv } : {}, true); };
  if (q.length >= 2) {
    const hits = await api("/api/search?q=" + encodeURIComponent(q));
    const words = q.trim().split(/\s+/).filter(w => w.length > 1).map(w => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
    const mark = s => { let out = esc(s); words.forEach(w => { out = out.replace(new RegExp(esc(w), "g"), x => `<mark>${x}</mark>`); }); return out; };
    document.getElementById("results").innerHTML = hits.length ? `<p class="muted small">${hits.length.toLocaleString("fa-IR")} نتیجه</p><ul class="list">${hits.map(h => `
      <li><a href="#/meeting/${h.meeting_id}"><span><strong dir="auto">${esc(h.title)}</strong><small class="meeting-date">${esc(h.where)}${h.time != null ? " · " + fmtTime(h.time) : ""}</small>
      <span class="hit" dir="auto">${mark(h.text.length > 260 ? h.text.slice(0, 260) + "…" : h.text)}</span></span></a></li>`).join("")}</ul>`
      : `<p class="muted">نتیجه‌ای پیدا نشد. املای دیگری را امتحان کنید.</p>`;
  }
}

// ---------- settings: vocabulary, memory, data retention ----------
async function renderSettings() {
  const [st, mem] = await Promise.all([api("/api/settings"), api("/api/memory")]);
  $app.innerHTML = `
    <section class="card glass">
      <h2>واژگان اختصاصی من</h2>
      <p class="muted small">نام آدم‌ها، محصول‌ها و اصطلاح‌هایی مثل OKR یا اسکای‌روم را هر کدام در یک خط بنویسید تا در متن و خروجی درست نوشته شوند.</p>
      <textarea id="glossary" dir="auto" rows="6">${esc(st.glossary)}</textarea>
      <p><button class="btn primary" id="saveGlossary">ذخیرهٔ واژگان</button> <span id="glossaryState" class="muted small"></span></p>
    </section>
    <section class="card glass">
      <h2>حافظه</h2>
      <p class="muted small">دانسته‌هایی دربارهٔ نقش افراد، پروژه‌ها و اصطلاح‌ها که در ساختن خروجی‌های بعدی به کار می‌روند. ${st.llm_configured ? "" : "یادگیری خودکار فقط وقتی مدل هوش مصنوعی وصل است انجام می‌شود."}</p>
      <label class="switch"><input type="checkbox" id="memOn" ${st.memory_enabled ? "checked" : ""}> یادگیری و استفاده از حافظه روشن باشد</label>
      <form id="memForm" class="inline-form"><input id="memText" dir="auto" placeholder="مثلاً «سارا مدیر محصول تیم پرداخت است»"><button class="btn">افزودن</button></form>
      <ul class="list mem-list">${mem.map(r => `<li data-mem="${r.id}"><div class="mem-row"><span dir="auto" class="mem-text">${esc(r.text)}</span>
        ${r.source_meeting_id ? `<a class="small" href="#/meeting/${r.source_meeting_id}">از ضبط ${r.source_meeting_id.toLocaleString("fa-IR")}</a>` : `<span class="small muted">دستی</span>`}
        <button class="btn" data-mem-edit>ویرایش</button><button class="btn danger" data-mem-del>حذف</button></div></li>`).join("") || `<li class="muted">چیزی در حافظه نیست.</li>`}</ul>
      ${mem.length ? `<p><button class="btn danger" id="memClear">پاک کردن کل حافظه</button></p>` : ""}
    </section>
    ${st.can_edit_workspace ? "" : "<!--"}<section class="card glass">
      <h2>نگهداری داده</h2>
      <label class="switch"><input type="checkbox" id="delAudioOn" ${st.delete_audio_after_processing ? "checked" : ""}> فایل صوتی بعد از ساخته شدن خروجی حذف شود (متن و خروجی می‌مانند)</label>
      <label for="retention">حذف خودکار کل ضبط، متن و خروجی بعد از</label>
      <select id="retention">${[[0, "هیچ‌وقت"], [24, "۲۴ ساعت"], [72, "۳ روز"], [168, "۷ روز"], [720, "۳۰ روز"], [2160, "۹۰ روز"]].map(([v, l]) =>
        `<option value="${v}" ${Number(st.retention_hours) === v ? "selected" : ""}>${l}</option>`).join("")}</select>
      <p class="muted small">حذف خودکار هر ده دقیقه بررسی می‌شود و برگشت‌پذیر نیست.</p>
      <p><button class="btn primary" id="saveData">ذخیره</button> <span id="dataState" class="muted small"></span></p>
    </section>${st.can_edit_workspace ? "" : "-->"}`;
  const put = body => api("/api/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  document.getElementById("saveGlossary").onclick = async () => { await put({ glossary: document.getElementById("glossary").value }); document.getElementById("glossaryState").textContent = "ذخیره شد"; };
  document.getElementById("memOn").onchange = e => put({ memory_enabled: e.target.checked });
  if (st.can_edit_workspace) document.getElementById("saveData").onclick = async () => {
    const hours = Number(document.getElementById("retention").value);
    if (hours && !confirm("ضبط‌های قدیمی‌تر از این مدت، از جمله ضبط‌های فعلی، خودکار و برای همیشه حذف می‌شوند. ادامه می‌دهید؟")) return;
    await put({ delete_audio_after_processing: document.getElementById("delAudioOn").checked, retention_hours: hours });
    document.getElementById("dataState").textContent = "ذخیره شد";
  };
  document.getElementById("memForm").onsubmit = async ev => {
    ev.preventDefault();
    const t = document.getElementById("memText").value.trim();
    if (t) { await api("/api/memory", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: t }) }); renderSettings(); }
  };
  $app.querySelectorAll("[data-mem]").forEach(li => {
    const mid = li.dataset.mem;
    li.querySelector("[data-mem-del]").onclick = async () => { await api(`/api/memory/${mid}`, { method: "DELETE" }); renderSettings(); };
    li.querySelector("[data-mem-edit]").onclick = async () => {
      const cur = li.querySelector(".mem-text").textContent;
      const next = prompt("ویرایش مورد حافظه", cur);
      if (next && next.trim() && next !== cur) {
        await api(`/api/memory/${mid}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: next }) });
        renderSettings();
      }
    };
  });
  const clear = document.getElementById("memClear");
  if (clear) clear.onclick = async () => { if (confirm("کل حافظه پاک شود؟")) { await api("/api/memory", { method: "DELETE" }); renderSettings(); } };
}

async function renderActions() {
  const params = new URLSearchParams(location.hash.split("?")[1] || "");
  const status = params.get("status") || "open";
  const series = params.get("series");
  const owner = params.get("owner");
  const q = new URLSearchParams({ status });
  if (series !== null) q.set("series", series);
  if (owner !== null) q.set("owner", owner);
  const [items, seriesList, allOpen] = await Promise.all([
    api(`/api/action-items?${q}`), api("/api/series"), api("/api/action-items?status=all"),
  ]);
  if (!location.hash.startsWith("#/actions")) return;
  const owners = [...new Set(allOpen.map((i) => i.owner || ""))].sort();
  const opt = (v, label, cur) => `<option value="${esc(v)}" ${cur === v ? "selected" : ""}>${esc(label)}</option>`;

  let h = `<div class="card"><h2>وظایف</h2>
    <div class="filters">
      <div><label>وضعیت</label><select id="fStatus">${opt("open", "باز", status)}${opt("done", "انجام‌شده", status)}${opt("dropped", "لغوشده", status)}${opt("all", "همه", status)}</select></div>
      <div><label>گروه جلسات</label><select id="fSeries">${opt("__any", "همه گروه‌ها", series === null ? "__any" : "")}${opt("", "جلسه‌های مستقل", series ?? "__any")}
        ${seriesList.map((x) => opt(x.name, x.name, series)).join("")}</select></div>
      <div><label>مسئول</label><select id="fOwner">${opt("__any", "همه", owner === null ? "__any" : "")}
        ${owners.map((o) => opt(o, o || "بدون مسئول", owner)).join("")}</select></div>
    </div>`;
  if (!items.length) {
    h += `<p class="muted">وظیفه‌ای با این مشخصات پیدا نشد.</p></div>`;
  } else {
    h += `<p class="muted small">${items.length} وظیفه • می‌توانید وضعیت هر مورد را تغییر دهید.</p>
      <table><thead><tr><th>وظیفه</th><th>مسئول</th><th>مهلت</th><th class="hide-sm">جلسه</th><th>وضعیت</th></tr></thead><tbody>
      ${items.map((i) => `<tr>
        <td dir="auto">${esc(i.task)}${i.status_note ? `<br><span class="muted small" dir="auto">${esc(i.status_note)}</span>` : ""}
          ${i.times_carried >= 2 && i.status === "open" ? `<br><span class="carried">در ${i.times_carried} جلسه مطرح نشد</span>` : ""}</td>
        <td dir="auto" class="${i.owner ? "" : "missing"}">${esc(i.owner || "نامشخص")}</td>
        <td dir="auto" class="${i.due ? "" : "muted"}">${esc(i.due || "—")}</td>
        <td class="hide-sm small"><a href="#/meeting/${i.meeting_id}" dir="auto">${esc(i.meeting_title)}</a>
          ${i.series ? `<br><span class="series-chip" dir="auto">${esc(i.series)}</span>` : ""}
          ${i.closed_meeting_id ? `<br><span class="muted">بسته شد در <a href="#/meeting/${i.closed_meeting_id}">${esc(i.closed_meeting_title || "")}</a></span>` : ""}</td>
        <td><select data-item="${i.id}">${opt("open", "باز", i.status)}${opt("done", "انجام‌شده", i.status)}${opt("dropped", "لغوشده", i.status)}</select></td>
      </tr>`).join("")}</tbody></table></div>`;
  }
  $app.innerHTML = h;

  const go = () => {
    const p = new URLSearchParams({ status: document.getElementById("fStatus").value });
    const sv = document.getElementById("fSeries").value, ov = document.getElementById("fOwner").value;
    if (sv !== "__any") p.set("series", sv);
    if (ov !== "__any") p.set("owner", ov);
    location.hash = `#/actions?${p}`;
  };
  ["fStatus", "fSeries", "fOwner"].forEach((id) => document.getElementById(id).onchange = go);
  $app.querySelectorAll("[data-item]").forEach((sel) => sel.onchange = async () => {
    await api(`/api/action-items/${sel.dataset.item}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ status: sel.value }) });
    renderActions();
  });
}

function speakerLabel(label, names = {}) {
  const match = /^SPEAKER_(\d+)$/.exec(label);
  return names[label] || (match ? "گوینده " + (Number(match[1])+1).toLocaleString("fa-IR") : label);
}

function alternatives(row) {
  const versions = [["متن خام", row.raw], ["قبل از بازبینی", row.prior_text], ["بازخوانی محلی", row.local_candidate],
    ["بازشنوی Gemini", row.audio_candidate], ["تغییر حساس", row.sensitive_candidate]];
  const lines = versions.filter(([, text]) => text && text !== row.text)
    .map(([label, text]) => "<div><b>" + label + "</b> · " + esc(text) + "</div>");
  if (row.audio_pending) lines.push("بازشنوی صوت با Gemini ناموفق بود.");
  if (row.review_skipped) lines.push("بازخوانی محلی انجام نشد.");
  return lines.length ? '<details class="versions"><summary>مقایسهٔ متن‌ها</summary>' + lines.join("") + "</details>" : "";
}

function renderTranscript(m) {
  if (!m.transcript.length) return `<div class="card muted">متن پس از پردازش اینجا نمایش داده می‌شود.</div>`;
  const speakers = [...new Set(m.transcript.map((s) => s.speaker))];
  const names = m.speaker_names || {};
  const nCorrected = m.transcript.filter((s) => !s.reviewed && s.raw && s.raw !== s.text).length;
  let h = nCorrected ? `<p class="muted small">✎ ${nCorrected} بخش اصلاح شده است. برای دیدن متن خام، نشانگر را روی عبارت نگه دارید.</p>` : "";
  if (speakers.length > 1 || m.transcript.some(s=>s.diarized)) h += `<div class="card no-print"><h3>نام گویندگان</h3>
    <p class="muted small">تفکیک صداها تخمینی است. علامت «؟» یعنی گوینده از روی نزدیک‌ترین نوبت حدس زده شده است. نام هر نفر را وارد کنید یا از دکمهٔ ویرایش کنار متن، گویندهٔ همان بخش را عوض کنید.</p>
    <div class="speakers-edit">${speakers.map((s) => `<div><label>${esc(speakerLabel(s))}</label><input dir="auto" data-spk="${esc(s)}" value="${esc(names[s] || "")}" placeholder="نام گوینده"></div>`).join("")}</div>
    <p class="actions"><button class="btn" id="saveSpk">ذخیره نام‌ها</button><button class="btn primary" id="saveSpkRegen">ذخیره و بازسازی صورت‌جلسه</button></p></div>`;
  const flagged = m.transcript.filter(s => s.needs_review).length;
  const uncertainVoices = m.transcript.filter(s => s.speaker_uncertain).length;
  const single = speakers.length === 1 && !names[speakers[0]];
  h += `<div class="card transcript ${single ? "single" : ""}"><div class="actions no-print"><button class="btn" id="copyText">کپی متن</button>
    ${flagged ? `<label class="review-filter"><input type="checkbox" id="onlyReview"> فقط بخش‌های نیازمند بازبینی (<span id="reviewCount">${flagged}</span>)</label>` : ""}
    ${uncertainVoices ? `<label class="review-filter"><input type="checkbox" id="onlyVoiceReview"> گویندهٔ نامطمئن (<span id="voiceReviewCount">${uncertainVoices}</span>)</label>` : ""}
    <span class="muted small">برای شنیدن هر بخش روی زمان آن بزنید.</span></div>
    <p id="captionNotice" class="muted small ${m.transcript.some(s=>s.reviewed) ? "" : "hidden"}">متن بازبینی شده است. برای به‌روزرسانی گزیده و وظایف، صورت‌جلسه را دوباره بسازید.</p>
    ${m.transcript.map((s, i) => `
    <div class="seg${s.needs_review ? " review" : ""}"><button type="button" class="t" data-seek="${esc(s.start)}">${fmtTime(s.start)}</button>
    <span class="spk" dir="auto">${esc(speakerLabel(s.speaker,names))}${s.speaker_uncertain ? " ؟" : ""}</span>
    <span class="txt" dir="auto"${s.raw && s.raw !== s.text ? ` title="متن خام • ${esc(s.raw)}"` : ""}>${s.needs_review ? `<small class="review-tag">${s.cleanup_pending ? "اصلاح انجام نشد" : s.number_conflict ? "بررسی عدد" : s.recovered ? "بازیابی‌شده" : "بازبینی"}</small>` : ""}${esc(s.text)}${s.raw && s.raw !== s.text ? ` <span class="corrected" title="متن خام • ${esc(s.raw)}">✎</span>` : ""} ${m.status === "done" ? `<button class="edit-caption no-print" data-edit-caption="${i}">ویرایش</button>` : ""}${alternatives(s)}</span></div>`).join("")}</div>`;
  return h;
}

function wireSpeakerEditor(m) {
  const save = async (regen) => {
    const names = {};
    $app.querySelectorAll("[data-spk]").forEach((i) => names[i.dataset.spk] = i.value);
    await api(`/api/meetings/${m.id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ speaker_names: names }) });
    if (regen) await api(`/api/meetings/${m.id}/regenerate?scope=minutes`, { method: "POST" });
    renderMeeting(m.id);
  };
  const a = document.getElementById("saveSpk"), b = document.getElementById("saveSpkRegen");
  if (a) a.onclick = () => save(false);
  if (b) b.onclick = () => save(true);
}

function wireActionEditor(m) {
  $app.querySelectorAll("#actionsTable [contenteditable]").forEach((cell) => {
    cell.addEventListener("focus", () => {
      if (cell.classList.contains("missing")) { cell.textContent = ""; cell.classList.remove("missing"); }
    });
    cell.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); cell.blur(); } });
    cell.addEventListener("blur", async () => {
      const i = Number(cell.dataset.i), f = cell.dataset.f;
      const val = cell.textContent.trim() || null;
      if ((m.minutes.action_items[i][f] || null) === val) { if (!val) renderMeeting(m.id); return; }
      m.minutes.action_items[i][f] = val;
      await api(`/api/meetings/${m.id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ minutes: m.minutes }) });
      renderMeeting(m.id);
    });
  });
}

// ---------- accounts ----------
let ME = null;
const json = (method, body) => ({ method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

function renderLogin(message = "") {
  document.querySelector(".topbar .nav").classList.add("hidden");
  $app.innerHTML = `
  <form class="card glass capture-card login-card" id="loginForm">
    <h1>ورود به خودنویس</h1>
    <p class="capture-intro">با نام کاربری سازمانی که مدیر سیستم برایتان ساخته وارد شوید.</p>
    <label for="lu">نام کاربری</label><input id="lu" name="username" dir="ltr" autocomplete="username" required>
    <label for="lp">رمز</label><input id="lp" name="password" type="password" dir="ltr" autocomplete="current-password" required>
    <div id="formError" class="error" role="alert">${esc(message)}</div>
    <p><button class="btn primary" id="submitBtn">ورود</button></p>
  </form>`;
  document.getElementById("loginForm").onsubmit = async ev => {
    ev.preventDefault();
    const f = new FormData(ev.target);
    try {
      await api("/api/auth/login", json("POST", { username: f.get("username"), password: f.get("password") }));
      await boot();
    } catch (e) { document.getElementById("formError").textContent = e.message; }
  };
}

function renderUserMenu() {
  const nav = document.querySelector(".topbar .nav");
  nav.classList.remove("hidden");
  let menu = document.getElementById("userMenu");
  if (!menu) {
    menu = document.createElement("details");
    menu.id = "userMenu";
    menu.className = "more user-menu";
    nav.appendChild(menu);
  }
  menu.innerHTML = `<summary class="btn" aria-label="حساب کاربری">${esc((ME.display_name || ME.username).slice(0, 18))}</summary>
    <div class="more-menu"><a class="btn" href="#/settings/account">حساب من</a>
    ${ME.role === "admin" ? `<a class="btn" href="#/settings/admin">مدیریت کاربران</a>` : ""}
    <button class="btn" id="logoutBtn">خروج</button></div>`;
  document.getElementById("logoutBtn").onclick = async () => { await api("/api/auth/logout", { method: "POST" }); ME = null; renderLogin(); };
}

const SETTINGS_TABS = [["general", "واژگان و حافظه"], ["account", "حساب"], ["teams", "تیم‌ها"], ["series", "سری‌ها"],
  ["guest", "لینک ضبط مهمان"], ["developer", "توسعه‌دهنده"], ["admin", "مدیریت"]];

async function renderSettingsPage() {
  const tab = (location.hash.split("/")[2] || "general").split("?")[0];
  const tabs = SETTINGS_TABS.filter(([k]) => k !== "admin" || ME.role === "admin");
  const head = `<nav class="tabs settings-tabs">${tabs.map(([k, l]) => `<a href="#/settings/${k}" class="${k === tab ? "active" : ""}" role="tab" aria-selected="${k === tab}">${l}</a>`).join("")}</nav>`;
  if (tab === "general") { await renderSettings(); $app.insertAdjacentHTML("afterbegin", head); return; }
  const body = { account: settingsAccount, teams: settingsTeams, series: settingsSeries, guest: settingsGuest, developer: settingsDeveloper, admin: settingsAdmin }[tab];
  $app.innerHTML = head + `<div id="settingsBody"></div>`;
  if (body) await body(document.getElementById("settingsBody"));
}

async function settingsAccount(el) {
  el.innerHTML = `<section class="card glass"><h2>حساب من</h2>
    <p class="muted small">نام کاربری: <b dir="ltr">${esc(ME.username)}</b> · نقش: ${ME.role === "admin" ? "مدیر سیستم" : "عضو"}</p>
    <form id="profileForm"><label for="dn">نام نمایشی</label><input id="dn" dir="auto" value="${esc(ME.display_name)}">
    <label for="em">ایمیل</label><input id="em" dir="ltr" type="email" value="${esc(ME.email)}">
    <p><button class="btn primary">ذخیره</button> <span id="pState" class="muted small"></span></p></form></section>
    <section class="card glass"><h2>تغییر رمز</h2><form id="pwForm">
    <label for="pc">رمز فعلی</label><input id="pc" type="password" dir="ltr" autocomplete="current-password" required>
    <label for="pn">رمز تازه (دست‌کم ۱۰ نویسه)</label><input id="pn" type="password" dir="ltr" autocomplete="new-password" minlength="10" required>
    <div id="pwErr" class="error"></div><p><button class="btn primary">تغییر رمز</button> <span id="pwState" class="muted small"></span></p></form>
    <p class="muted small">با تغییر رمز، بقیهٔ دستگاه‌ها از حساب خارج می‌شوند.</p></section>`;
  document.getElementById("profileForm").onsubmit = async ev => {
    ev.preventDefault();
    try { ME = { ...ME, ...await api("/api/me", json("PATCH", { display_name: dn.value, email: em.value })) }; renderUserMenu(); pState.textContent = "ذخیره شد"; }
    catch (e) { pState.textContent = e.message; }
  };
  document.getElementById("pwForm").onsubmit = async ev => {
    ev.preventDefault(); pwErr.textContent = "";
    try { await api("/api/me/password", json("POST", { current: pc.value, new: pn.value })); pwState.textContent = "رمز عوض شد"; ev.target.reset(); }
    catch (e) { pwErr.textContent = e.message; }
  };
}

async function settingsTeams(el) {
  const id = Number(new URLSearchParams(location.hash.split("?")[1] || "").get("id")) || null;
  if (id) return teamDetail(el, id);
  const teams = await api("/api/teams");
  el.innerHTML = `<section class="card glass"><h2>تیم‌ها</h2>
    <p class="muted small">ضبط‌هایی که برای تیم ثبت شوند برای همهٔ اعضا قابل دیدن‌اند. آرشیو، حافظه و واژگان شخصی اعضا برای تیم دیده نمی‌شود.</p>
    <ul class="list">${teams.map(t => `<li><a href="#/settings/teams?id=${t.id}"><strong dir="auto">${esc(t.name)}</strong><span class="chip">${t.my_role === "admin" ? "ادمین" : t.my_role ? "عضو" : "مدیر سیستم"}</span></a></li>`).join("") || `<li class="muted">عضو تیمی نیستید.</li>`}</ul>
    <form id="newTeam" class="inline-form"><input id="tn" dir="auto" placeholder="نام تیم تازه" required><button class="btn primary">ساختن تیم</button></form></section>`;
  document.getElementById("newTeam").onsubmit = async ev => {
    ev.preventDefault();
    const t = await api("/api/teams", json("POST", { name: tn.value }));
    ME = await api("/api/me"); location.hash = `#/settings/teams?id=${t.id}`;
  };
}

async function teamDetail(el, id) {
  const t = await api(`/api/teams/${id}`);
  el.innerHTML = `<section class="card glass"><p><a href="#/settings/teams">→ همهٔ تیم‌ها</a></p><h2 dir="auto">${esc(t.name)}</h2>
    <h3>اعضا</h3><table><thead><tr><th>نام</th><th>نقش</th><th>مصرف این ماه</th><th></th></tr></thead><tbody>
    ${t.members.map(m => `<tr><td dir="auto">${esc(m.display_name || m.username)} <span class="muted small" dir="ltr">${esc(m.username)}</span></td>
      <td>${m.role === "admin" ? "ادمین" : "عضو"}</td><td>${m.minutes_month.toLocaleString("fa-IR")} دقیقه</td>
      <td>${t.is_admin || m.user_id === ME.id ? `<button class="btn danger" data-rm="${m.user_id}">${m.user_id === ME.id ? "خروج از تیم" : "حذف"}</button>` : ""}</td></tr>`).join("")}</tbody></table>
    ${t.is_admin ? `<form id="addMember" class="inline-form"><input id="mu" dir="ltr" placeholder="نام کاربری" required>
      <select id="mr"><option value="member">عضو</option><option value="admin">ادمین</option></select><button class="btn primary">افزودن</button></form>` : ""}
    <div id="teamErr" class="error"></div></section>
    <section class="card glass"><h3>واژگان مشترک تیم</h3>
    <textarea id="tg" dir="auto" rows="5" ${t.is_admin ? "" : "readonly"}>${esc(t.glossary)}</textarea>
    ${t.is_admin ? `<p><button class="btn primary" id="saveTg">ذخیره</button> <span id="tgState" class="muted small"></span></p>` : ""}
    <h3>حافظهٔ تیم</h3><ul class="list mem-list">${t.memory.map(m => `<li><div class="mem-row"><span class="mem-text" dir="auto">${esc(m.text)}</span>
      ${t.is_admin ? `<button class="btn danger" data-tm="${m.id}">حذف</button>` : ""}</div></li>`).join("") || `<li class="muted">خالی</li>`}</ul>
    ${t.is_admin ? `<form id="addTm" class="inline-form"><input id="tmt" dir="auto" placeholder="مثلاً «اسپرینت‌ها دوهفته‌ای‌اند»"><button class="btn">افزودن</button></form>` : ""}</section>
    ${t.is_admin ? `<section class="card glass"><h3>حذف تیم</h3><p class="muted small">ضبط‌ها نزد صاحبانشان می‌مانند؛ عضویت‌ها، واژگان، حافظه و توکن‌های تیم حذف می‌شوند.</p>
      <button class="btn danger" id="delTeam">حذف تیم</button></section>` : ""}`;
  const err = e => { document.getElementById("teamErr").textContent = e.message; };
  el.querySelectorAll("[data-rm]").forEach(b => b.onclick = async () => {
    if (!confirm("مطمئنید؟ دسترسی به ضبط‌های تیم قطع می‌شود.")) return;
    try { await api(`/api/teams/${id}/members/${b.dataset.rm}`, { method: "DELETE" }); ME = await api("/api/me"); renderSettingsPage(); } catch (e) { err(e); }
  });
  const add = document.getElementById("addMember");
  if (add) add.onsubmit = async ev => { ev.preventDefault(); try { await api(`/api/teams/${id}/members`, json("POST", { username: mu.value, role: mr.value })); renderSettingsPage(); } catch (e) { err(e); } };
  const sg = document.getElementById("saveTg");
  if (sg) sg.onclick = async () => { await api(`/api/teams/${id}/glossary`, json("PUT", { glossary: tg.value })); tgState.textContent = "ذخیره شد"; };
  const atm = document.getElementById("addTm");
  if (atm) atm.onsubmit = async ev => { ev.preventDefault(); if (tmt.value.trim()) { await api(`/api/teams/${id}/memory`, json("POST", { text: tmt.value })); renderSettingsPage(); } };
  el.querySelectorAll("[data-tm]").forEach(b => b.onclick = async () => { await api(`/api/teams/${id}/memory/${b.dataset.tm}`, { method: "DELETE" }); renderSettingsPage(); });
  const del = document.getElementById("delTeam");
  if (del) del.onclick = async () => { if (confirm("تیم حذف شود؟")) { await api(`/api/teams/${id}`, { method: "DELETE" }); ME = await api("/api/me"); location.hash = "#/settings/teams"; } };
}

async function settingsSeries(el) {
  const series = await api("/api/series");
  const rows = await Promise.all(series.map(s => api(`/api/series/${encodeURIComponent(s.name)}/members`).then(r => ({ ...s, ...r, mine: true })).catch(() => ({ ...s, mine: false }))));
  el.innerHTML = `<section class="card glass"><h2>سری‌ها</h2>
    <p class="muted small">با لینک دعوت، همکاران عضو سری می‌شوند و صورت‌جلسه و متن ضبط‌های آمادهٔ سری را می‌بینند. فایل صوتی با عضویت در سری به اشتراک گذاشته نمی‌شود.</p>
    ${rows.map(s => `<div class="series-row"><h3 dir="auto">${esc(s.name)} <span class="chip">${s.meetings.toLocaleString("fa-IR")} ضبط</span></h3>
      ${s.mine ? `${s.invite_token ? `<div class="share-box"><input readonly dir="ltr" value="${location.origin}/#/join/${esc(s.invite_token)}">
        <button class="btn" data-copy>کپی</button><button class="btn danger" data-revoke="${esc(s.name)}">باطل کردن دعوت</button></div>`
        : `<button class="btn" data-invite="${esc(s.name)}">ساخت لینک دعوت</button>`}
        <ul class="list">${s.members.map(m => `<li><div class="mem-row"><span class="mem-text" dir="auto">${esc(m.display_name || m.username)}</span>
          <button class="btn danger" data-unjoin="${esc(s.name)}" data-user="${m.user_id}">حذف عضو</button></div></li>`).join("") || `<li class="muted small">هنوز عضوی ندارد.</li>`}</ul>`
      : ME.series_memberships.includes(s.name) ? `<button class="btn danger" data-unjoin="${esc(s.name)}" data-user="${ME.id}">خروج از سری</button>` : ""}</div>`).join("") || `<p class="muted">هنوز سری‌ای ندارید. موقع ثبت ضبط، نام سری را بنویسید.</p>`}</section>`;
  el.querySelectorAll("[data-copy]").forEach(b => b.onclick = () => navigator.clipboard?.writeText(b.previousElementSibling.value));
  el.querySelectorAll("[data-invite]").forEach(b => b.onclick = async () => { await api(`/api/series/${encodeURIComponent(b.dataset.invite)}/invite`, { method: "POST" }); renderSettingsPage(); });
  el.querySelectorAll("[data-revoke]").forEach(b => b.onclick = async () => { await api(`/api/series/${encodeURIComponent(b.dataset.revoke)}/invite`, { method: "DELETE" }); renderSettingsPage(); });
  el.querySelectorAll("[data-unjoin]").forEach(b => b.onclick = async () => {
    if (!confirm("مطمئنید؟")) return;
    await api(`/api/series/${encodeURIComponent(b.dataset.unjoin)}/members/${b.dataset.user}`, { method: "DELETE" }); ME = await api("/api/me"); renderSettingsPage();
  });
}

async function settingsGuest(el) {
  const links = await api("/api/guest-links");
  el.innerHTML = `<section class="card glass"><h2>لینک ضبط مهمان</h2>
    <p class="muted small">مهمان بدون حساب با این لینک صدا را ضبط یا فایل را بارگذاری می‌کند. ضبط در حساب شما ثبت می‌شود.</p>
    <form id="guestForm"><div class="form-grid">
      <div><label for="gt">عنوان</label><input id="gt" dir="auto" placeholder="مثلاً «مصاحبه با نامزد»"></div>
      <div><label for="gk">نوع</label><select id="gk">${Object.entries(KIND_LABEL).map(([k, l]) => `<option value="${k}">${l}</option>`).join("")}</select></div>
      <div><label for="gh">اعتبار</label><select id="gh"><option value="24">۲۴ ساعت</option><option value="72" selected>۳ روز</option><option value="168">۷ روز</option><option value="720">۳۰ روز</option></select></div>
      <div><label for="gu">تعداد دفعات استفاده</label><input id="gu" type="number" min="1" max="50" value="1"></div>
      <div><label for="gs">سری (اختیاری)</label><input id="gs" dir="auto"></div>
      <div><label for="gteam">ثبت برای</label><select id="gteam"><option value="">خودم</option>${ME.teams.map(t => `<option value="${t.id}">تیم ${esc(t.name)}</option>`).join("")}</select></div>
    </div><div id="gErr" class="error"></div><p><button class="btn primary">ساخت لینک</button></p></form></section>
    <section class="card glass"><h3>لینک‌های من</h3><ul class="list">${links.map(g => `<li><div class="mem-row">
      <span class="mem-text" dir="auto">${esc(g.title || KIND_LABEL[g.kind])} <span class="chip">${g.uses}/${g.max_uses}</span> ${g.active ? "" : `<span class="chip">غیرفعال</span>`}</span>
      ${g.active ? `<input readonly dir="ltr" class="guest-url" value="${location.origin}/guest.html#${esc(g.token)}"><button class="btn" data-copy>کپی</button>
      <button class="btn danger" data-g="${esc(g.token)}">باطل</button>` : ""}</div></li>`).join("") || `<li class="muted">لینکی ساخته نشده.</li>`}</ul></section>`;
  document.getElementById("guestForm").onsubmit = async ev => {
    ev.preventDefault();
    try {
      await api("/api/guest-links", json("POST", { title: gt.value, kind: gk.value, hours: Number(gh.value), max_uses: Number(gu.value), series: gs.value, team_id: gteam.value ? Number(gteam.value) : null }));
      renderSettingsPage();
    } catch (e) { gErr.textContent = e.message; }
  };
  el.querySelectorAll("[data-copy]").forEach(b => b.onclick = () => navigator.clipboard?.writeText(b.previousElementSibling.value));
  el.querySelectorAll("[data-g]").forEach(b => b.onclick = async () => { await api(`/api/guest-links/${b.dataset.g}`, { method: "DELETE" }); renderSettingsPage(); });
}

async function settingsDeveloper(el) {
  const [tk, hooks] = await Promise.all([api("/api/tokens"), api("/api/webhooks")]);
  const adminTeams = ME.teams.filter(t => t.role === "admin");
  el.innerHTML = `<section class="card glass"><h2>توکن‌های API</h2>
    <p class="muted small">برای n8n، CLI، سرور MCP یا افزونهٔ Chrome. حداکثر ۱۰ توکن فعال. با توکن نمی‌شود ضبطی را حذف کرد یا کار مدیریتی انجام داد. <a href="/docs" target="_blank" rel="noopener">مستندات API (OpenAPI)</a></p>
    <div id="newToken" class="hidden note-warn"></div>
    <form id="tokenForm"><div class="form-grid">
      <div><label for="tkn">نام</label><input id="tkn" dir="auto" required placeholder="مثلاً n8n"></div>
      <div><label for="tke">انقضا</label><select id="tke"><option value="30">۳۰ روز</option><option value="90" selected>۹۰ روز</option><option value="365">۳۶۵ روز</option><option value="0">بدون انقضا</option></select></div>
      <div><label for="tkl">سقف روزانهٔ ثبت و پرسش (۰ یعنی بی‌سقف)</label><input id="tkl" type="number" min="0" value="0"></div>
      ${adminTeams.length ? `<div><label for="tkt">توکن تیمی</label><select id="tkt"><option value="">شخصی</option>${adminTeams.map(t => `<option value="${t.id}">${esc(t.name)}</option>`).join("")}</select></div>` : ""}
    </div><fieldset class="scopes"><legend>دسترسی‌ها</legend>${Object.entries(tk.scopes).map(([k, l]) =>
      `<label><input type="checkbox" value="${k}" ${k.endsWith(":read") ? "checked" : ""}> <code dir="ltr">${k}</code> ${l}</label>`).join("")}</fieldset>
    <div id="tkErr" class="error"></div><p><button class="btn primary">ساخت توکن</button></p></form>
    <table class="small"><thead><tr><th>نام</th><th>دسترسی</th><th>انقضا</th><th>آخرین استفاده</th><th></th></tr></thead><tbody>
    ${tk.tokens.map(t => `<tr class="${t.revoked || t.expired ? "muted" : ""}"><td dir="auto">${esc(t.name)} <code dir="ltr">${esc(t.prefix)}…</code></td>
      <td>${t.scopes.map(s => `<code dir="ltr">${s}</code>`).join(" ")}</td>
      <td>${t.revoked ? "باطل‌شده" : t.expired ? "منقضی" : t.expires_at ? new Date(t.expires_at).toLocaleDateString("fa-IR") : "بدون انقضا"}</td>
      <td>${t.last_used_at ? new Date(t.last_used_at).toLocaleString("fa-IR", { dateStyle: "short", timeStyle: "short" }) : "—"}${t.daily_limit ? ` · امروز ${t.used_today}/${t.daily_limit}` : ""}</td>
      <td>${t.revoked || t.expired ? "" : `<button class="btn danger" data-revoke="${t.id}">باطل</button>`}</td></tr>`).join("")}</tbody></table></section>
    <section class="card glass"><h2>Webhook</h2>
    <p class="muted small">وقتی پردازش ضبطی تمام شد یا شکست خورد، یک درخواست POST امضاشده (HMAC-SHA256 در هدر <code dir="ltr">X-Falgoosh-Signature</code>) به این آدرس فرستاده می‌شود؛ مثلاً برای n8n.</p>
    <div id="newHook" class="hidden note-warn"></div>
    <form id="hookForm" class="inline-form"><input id="hu" dir="ltr" placeholder="http://n8n.local/webhook/..." required>
      <label><input type="checkbox" id="hd" checked> پایان</label><label><input type="checkbox" id="hf"> شکست</label><button class="btn primary">افزودن</button></form>
    <div id="hErr" class="error"></div>
    <ul class="list">${hooks.map(h => `<li><div class="mem-row"><span class="mem-text" dir="ltr">${esc(h.url)}</span><span class="chip">${h.events.join("، ")}</span>
      <span class="small muted">${esc(h.last_status || "هنوز فراخوانی نشده")}</span><button class="btn danger" data-hook="${h.id}">حذف</button></div></li>`).join("")}</ul></section>
    <section class="card glass"><h2>ابزارها</h2>
    <p class="muted small">CLI، سرور MCP برای Claude و Cursor و Codex، و افزونهٔ Chrome برای ضبط تب جلسه در این بسته‌اند: <a href="/downloads/falgoosh-tools.zip" download>دانلود ابزارها (ZIP)</a>. راهنمای نصب در README داخل بسته است. همه با یکی از همین توکن‌ها کار می‌کنند.</p>
    <p class="muted small">آدرس این سرور برای ابزارها: <code dir="ltr">${location.origin}</code></p></section>`;
  document.getElementById("tokenForm").onsubmit = async ev => {
    ev.preventDefault(); tkErr.textContent = "";
    const scopes = [...el.querySelectorAll(".scopes input:checked")].map(i => i.value);
    try {
      const r = await api("/api/tokens", json("POST", { name: tkn.value, scopes, expires_days: Number(tke.value), daily_limit: Number(tkl.value),
        team_id: document.getElementById("tkt")?.value ? Number(tkt.value) : null }));
      await settingsDeveloper(el);
      const box = document.getElementById("newToken");
      box.innerHTML = `این توکن فقط همین یک بار نشان داده می‌شود. همین حالا کپی کنید:<div class="share-box"><input readonly dir="ltr" value="${esc(r.token)}"><button class="btn" id="cpTok">کپی</button></div>`;
      box.classList.remove("hidden");
      cpTok.onclick = () => navigator.clipboard?.writeText(r.token);
    } catch (e) { tkErr.textContent = e.message; }
  };
  el.querySelectorAll("[data-revoke]").forEach(b => b.onclick = async () => { if (confirm("توکن باطل شود؟")) { await api(`/api/tokens/${b.dataset.revoke}`, { method: "DELETE" }); settingsDeveloper(el); } });
  document.getElementById("hookForm").onsubmit = async ev => {
    ev.preventDefault(); hErr.textContent = "";
    const events = [hd.checked && "meeting.done", hf.checked && "meeting.failed"].filter(Boolean);
    try {
      const r = await api("/api/webhooks", json("POST", { url: hu.value, events }));
      await settingsDeveloper(el);
      const box = document.getElementById("newHook");
      box.innerHTML = `کلید امضا (فقط همین یک بار): <code dir="ltr">${esc(r.secret)}</code>`;
      box.classList.remove("hidden");
    } catch (e) { hErr.textContent = e.message; }
  };
  el.querySelectorAll("[data-hook]").forEach(b => b.onclick = async () => { await api(`/api/webhooks/${b.dataset.hook}`, { method: "DELETE" }); settingsDeveloper(el); });
}

async function settingsAdmin(el) {
  const [users, usage] = await Promise.all([api("/api/admin/users"), api("/api/admin/usage")]);
  const use = Object.fromEntries(usage.map(u => [u.user_id, u]));
  el.innerHTML = `<section class="card glass"><h2>کاربران</h2>
    <table class="small"><thead><tr><th>کاربر</th><th>نقش</th><th>مصرف این ماه</th><th>کل</th><th>وضعیت</th><th></th></tr></thead><tbody>
    ${users.map(u => `<tr><td dir="auto">${esc(u.display_name || "—")} <code dir="ltr">${esc(u.username)}</code></td>
      <td><select data-role="${u.id}"><option value="member" ${u.role === "member" ? "selected" : ""}>عضو</option><option value="admin" ${u.role === "admin" ? "selected" : ""}>مدیر</option></select></td>
      <td>${(use[u.id]?.minutes_month || 0).toLocaleString("fa-IR")} دقیقه</td><td>${(use[u.id]?.minutes_total || 0).toLocaleString("fa-IR")} دقیقه · ${(use[u.id]?.recordings || 0).toLocaleString("fa-IR")} ضبط</td>
      <td>${u.active ? "فعال" : "غیرفعال"}</td>
      <td><button class="btn" data-active="${u.id}" data-to="${u.active ? 0 : 1}">${u.active ? "غیرفعال کن" : "فعال کن"}</button>
        <button class="btn" data-rename="${u.id}" data-name="${esc(u.username)}">نام کاربری</button>
        <button class="btn" data-reset="${u.id}">رمز تازه</button></td></tr>`).join("")}</tbody></table><div id="aErr" class="error"></div></section>
    <section class="card glass"><h2>کاربر تازه</h2><form id="newUser"><div class="form-grid">
      <div><label for="nu">نام کاربری (لاتین)</label><input id="nu" dir="ltr" required pattern="[a-z0-9._-]{3,40}"></div>
      <div><label for="nd">نام نمایشی</label><input id="nd" dir="auto"></div>
      <div><label for="ne">ایمیل</label><input id="ne" dir="ltr" type="email"></div>
      <div><label for="np">رمز اولیه (دست‌کم ۱۰ نویسه)</label><input id="np" dir="ltr" type="text" minlength="10" required></div>
      <div><label for="nr">نقش</label><select id="nr"><option value="member">عضو</option><option value="admin">مدیر سیستم</option></select></div>
    </div><div id="nuErr" class="error"></div><p><button class="btn primary">ساختن</button></p></form></section>`;
  const fail = e => { aErr.textContent = e.message; };
  el.querySelectorAll("[data-role]").forEach(s => s.onchange = async () => { try { await api(`/api/admin/users/${s.dataset.role}`, json("PATCH", { role: s.value })); } catch (e) { fail(e); settingsAdmin(el); } });
  el.querySelectorAll("[data-active]").forEach(b => b.onclick = async () => { try { await api(`/api/admin/users/${b.dataset.active}`, json("PATCH", { active: b.dataset.to === "1" })); settingsAdmin(el); } catch (e) { fail(e); } });
  el.querySelectorAll("[data-rename]").forEach(b => b.onclick = async () => {
    const name = prompt("نام کاربری تازه (لاتین کوچک، رقم، . - _ ؛ ۳ تا ۴۰ نویسه). کاربر از همهٔ دستگاه‌ها خارج می‌شود.", b.dataset.name);
    if (!name || name.trim().toLowerCase() === b.dataset.name) return;
    try { await api(`/api/admin/users/${b.dataset.rename}`, json("PATCH", { username: name })); alert("نام کاربری عوض شد. از این به بعد با نام تازه وارد شوید."); settingsAdmin(el); }
    catch (e) { if (e.status === 401) return; fail(e); }
  });
  el.querySelectorAll("[data-reset]").forEach(b => b.onclick = async () => {
    const pw = prompt("رمز تازه (دست‌کم ۱۰ نویسه). کاربر از همهٔ دستگاه‌ها خارج می‌شود.");
    if (pw) try { await api(`/api/admin/users/${b.dataset.reset}`, json("PATCH", { password: pw })); alert("رمز عوض شد."); } catch (e) { fail(e); }
  });
  document.getElementById("newUser").onsubmit = async ev => {
    ev.preventDefault(); nuErr.textContent = "";
    try { await api("/api/admin/users", json("POST", { username: nu.value, display_name: nd.value, email: ne.value, password: np.value, role: nr.value })); settingsAdmin(el); }
    catch (e) { nuErr.textContent = e.message; }
  };
}

async function joinSeries(token) {
  try {
    const r = await api(`/api/series/join/${encodeURIComponent(token)}`, { method: "POST" });
    ME = await api("/api/me");
    $app.innerHTML = `<section class="card glass"><h1>عضو سری شدید</h1><p dir="auto">از این به بعد صورت‌جلسه و متن ضبط‌های آمادهٔ سری «${esc(r.series)}» در آرشیو شما دیده می‌شود.</p><a class="btn primary" href="#/">رفتن به آرشیو</a></section>`;
  } catch (e) { $app.innerHTML = `<section class="card glass"><h1>دعوت معتبر نیست</h1><p class="muted">${esc(e.message)}</p></section>`; }
}

// ---------- email from a meeting ----------
async function openEmail(id) {
  const d = await api(`/api/meetings/${id}/email`);
  const dlg = document.createElement("dialog");
  dlg.className = "glass email-dialog";
  dlg.innerHTML = `<form method="dialog" id="emailForm"><h2>ارسال با ایمیل</h2>
    ${d.enabled ? "" : `<p class="note-warn">ارسال ایمیل روی این سرور تنظیم نشده (SMTP). می‌توانید پیش‌نویس را ببینید و کپی کنید.</p>`}
    <label for="erc">گیرنده‌ها (با ویرگول یا خط جدا کنید)</label><textarea id="erc" dir="ltr" rows="2" placeholder="a@example.com, b@example.com"></textarea>
    <label for="esu">موضوع</label><input id="esu" dir="auto" value="${esc(d.subject)}">
    <label for="ebo">متن (پیش‌فرض: خلاصه و اقدام‌ها)</label><textarea id="ebo" dir="auto" rows="12">${esc(d.body)}</textarea>
    <label class="switch"><input type="checkbox" id="eat"> پیوست Word (بدون متن کامل)</label>
    <div id="eErr" class="error"></div>
    <div id="eConfirm" class="hidden note-warn"></div>
    <div class="actions"><button class="btn primary" id="eApprove" type="button">بررسی و تأیید</button>
      <button class="btn" id="eCopy" type="button">کپی متن</button><button class="btn" value="cancel">بستن</button></div>
    ${d.history.length ? `<h3>ارسال‌های قبلی</h3><ul class="out-list small">${d.history.map(h => `<li dir="auto">${esc(h.subject)} → <span dir="ltr">${esc(h.recipients)}</span> · ${h.status === "sent" ? "ارسال شد" : h.status === "failed" ? "ناموفق" : "در حال ارسال"}</li>`).join("")}</ul>` : ""}
  </form>`;
  document.body.appendChild(dlg);
  dlg.addEventListener("close", () => dlg.remove());
  dlg.showModal();
  const payload = () => ({ recipients: erc.value.split(/[\s,،;]+/).filter(Boolean), subject: esu.value, body: ebo.value, attach_docx: eat.checked });
  let approved = null;
  [erc, esu, ebo, eat].forEach(i => i.addEventListener("input", () => { approved = null; eConfirm.classList.add("hidden"); }));
  eCopy.onclick = () => navigator.clipboard?.writeText(`${esu.value}\n\n${ebo.value}`);
  eApprove.onclick = async () => {
    eErr.textContent = "";
    try {
      const r = await api(`/api/meetings/${id}/email/approve`, json("POST", payload()));
      approved = r.approval;
      eConfirm.innerHTML = `این ایمیل دقیقاً با همین متن برای <b dir="ltr">${r.recipients.map(esc).join(", ")}</b> فرستاده می‌شود.
        ${d.enabled ? `<div class="actions"><button class="btn primary" type="button" id="eSend">تأیید و ارسال</button></div>` : ""}`;
      eConfirm.classList.remove("hidden");
      const send = document.getElementById("eSend");
      if (send) send.onclick = async () => {
        send.disabled = true;
        try {
          const res = await api(`/api/meetings/${id}/email/send`, json("POST", { ...payload(), approval: approved }));
          eConfirm.textContent = res.duplicate ? "این ایمیل قبلاً فرستاده شده بود؛ دوباره ارسال نشد." : "ارسال شد.";
        } catch (e) { eErr.textContent = e.message; send.disabled = false; }
      };
    } catch (e) { eErr.textContent = e.message; }
  };
}

function teamSelect(m) {
  if (m.owner_id !== ME.id && ME.role !== "admin") return "";
  return `<label class="inline-label">مالکیت <select id="teamSel"><option value="">شخصی</option>${ME.teams.map(t =>
    `<option value="${t.id}" ${m.team_id === t.id ? "selected" : ""}>تیم ${esc(t.name)}</option>`).join("")}</select></label>`;
}

// ---------- boot ----------
async function boot() {
  try { ME = await api("/api/me"); }
  catch { ME = null; return renderLogin(); }
  try {
    CONFIG = await api("/api/config");
    const b = document.getElementById("banner");
    if (!CONFIG.llm_configured) {
      b.textContent = "مدل هوش مصنوعی وصل نیست • خلاصه و موعدها با قواعد ساده استخراج می‌شوند و باید بازبینی شوند.";
      b.classList.remove("hidden");
    } else b.classList.add("hidden");
  } catch {}
  renderUserMenu();
  route();
}
if ("serviceWorker" in navigator && (location.protocol === "https:" || location.hostname === "localhost")) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}
boot();
