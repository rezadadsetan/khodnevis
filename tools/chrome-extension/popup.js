const $ = id => document.getElementById(id);
const get = keys => chrome.storage.local.get(keys);

async function show() {
  const { url, token } = await get(["url", "token"]);
  $("setup").hidden = !!(url && token);
  $("main").hidden = !(url && token);
  $("url").value = url || ""; $("token").value = token || "";
  const st = (await chrome.storage.session.get("rec")).rec || {};
  $("start").hidden = st.state === "recording";
  $("stop").hidden = st.state !== "recording";
  $("state").textContent = st.message || "";
}

$("save").onclick = async () => {
  let url = $("url").value.trim().replace(/\/+$/, "");
  try { url = new URL(url).origin; } catch { $("url").focus(); return; }
  const ok = await chrome.permissions.request({ origins: [url + "/*"] });
  if (!ok) return;
  await chrome.storage.local.set({ url, token: $("token").value.trim() });
  show();
};
$("settings").onclick = e => { e.preventDefault(); $("setup").hidden = false; $("main").hidden = true; };
$("grantMic").onclick = e => { e.preventDefault(); chrome.tabs.create({ url: chrome.runtime.getURL("permission.html") }); };

$("start").onclick = async () => {
  if (!$("consent").checked) { $("state").textContent = "رضایت را تأیید کنید."; return; }
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tab.id });
  await chrome.runtime.sendMessage({ to: "background", type: "start", streamId, mic: $("mic").checked,
    title: $("title").value.trim() || tab.title, kind: $("kind").value });
  setTimeout(show, 300);
};
$("stop").onclick = async () => { await chrome.runtime.sendMessage({ to: "background", type: "stop" }); setTimeout(show, 300); };
chrome.storage.onChanged.addListener(show);
show();
