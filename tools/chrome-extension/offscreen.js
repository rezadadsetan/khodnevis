/* Records the tab (and optionally the microphone), keeps the tab audible, and uploads when stopped. */
const MAX_SECONDS = 5400, MAX_BYTES = 300 * 1024 * 1024;
let recorder, streams = [], chunks = [], ctx, job, timer;
const status = (state, message) => chrome.runtime.sendMessage({ to: "background", type: "status", state, message });

chrome.runtime.onMessage.addListener(msg => {
  if (msg.to !== "offscreen") return;
  if (msg.type === "start") start(msg).catch(e => status("idle", "ضبط شروع نشد: " + e.message));
  if (msg.type === "stop" && recorder?.state === "recording") recorder.stop();
});

async function start(msg) {
  job = msg;
  const tab = await navigator.mediaDevices.getUserMedia({ audio: { mandatory: { chromeMediaSource: "tab", chromeMediaSourceId: msg.streamId } } });
  streams = [tab];
  ctx = new AudioContext();
  const mix = ctx.createMediaStreamDestination();
  const tabSource = ctx.createMediaStreamSource(tab);
  tabSource.connect(mix);
  tabSource.connect(ctx.destination); // capturing mutes the tab; play it back so the user still hears the meeting
  let note = "";
  if (msg.mic) {
    try {
      const mic = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
      streams.push(mic);
      ctx.createMediaStreamSource(mic).connect(mix);
    } catch { note = " (میکروفون در دسترس نبود؛ فقط صدای تب ضبط می‌شود)"; }
  }
  chunks = [];
  let bytes = 0;
  recorder = new MediaRecorder(mix.stream, { mimeType: "audio/webm;codecs=opus", audioBitsPerSecond: 64000 });
  recorder.ondataavailable = e => { if (e.data.size) { chunks.push(e.data); bytes += e.data.size; if (bytes > MAX_BYTES * 0.95) recorder.stop(); } };
  recorder.onstop = upload;
  recorder.start(10000);
  const began = Date.now();
  timer = setInterval(() => {
    const sec = Math.floor((Date.now() - began) / 1000);
    if (sec >= MAX_SECONDS) recorder.stop();
    else status("recording", `در حال ضبط ${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}${note}`);
  }, 1000);
}

async function upload() {
  clearInterval(timer);
  streams.forEach(s => s.getTracks().forEach(t => t.stop()));
  ctx?.close();
  status("uploading", "در حال فرستادن…");
  const fd = new FormData();
  fd.append("file", new Blob(chunks, { type: "audio/webm" }), "tab-recording.webm");
  fd.append("title", job.title || "");
  fd.append("kind", job.kind || "meeting");
  try {
    const r = await fetch(job.url + "/api/meetings", { method: "POST", body: fd,
      headers: { Authorization: "Bearer " + job.token, "Idempotency-Key": crypto.randomUUID() } });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(body.detail || r.status);
    status("idle", `فرستاده شد (شمارهٔ ${body.id}). پردازش روی سرور شروع شد.`);
  } catch (e) {
    // Do not lose the recording: hand it to the background worker to save as a file
    const url = URL.createObjectURL(fd.get("file"));
    chrome.runtime.sendMessage({ to: "background", type: "save", url, message: "فرستاده نشد: " + e.message + " · فایل ضبط در پوشهٔ Downloads ذخیره شد؛ آن را در پنل بارگذاری کنید." });
  }
  chunks = [];
}
