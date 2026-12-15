async function ensureOffscreen() {
  if (await chrome.offscreen.hasDocument()) return;
  await chrome.offscreen.createDocument({ url: "offscreen.html", reasons: ["USER_MEDIA"], justification: "Recording the meeting tab audio" });
}
const setState = rec => chrome.storage.session.set({ rec });

chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
  if (msg.to !== "background") return;
  (async () => {
    if (msg.type === "start") {
      const { url, token } = await chrome.storage.local.get(["url", "token"]);
      await ensureOffscreen();
      await setState({ state: "recording", message: "در حال ضبط…" });
      chrome.action.setBadgeText({ text: "REC" });
      chrome.action.setBadgeBackgroundColor({ color: "#c4302b" });
      chrome.runtime.sendMessage({ to: "offscreen", type: "start", ...msg, url, token });
    } else if (msg.type === "stop") {
      chrome.runtime.sendMessage({ to: "offscreen", type: "stop" });
    } else if (msg.type === "save") {
      await chrome.downloads.download({ url: msg.url, filename: `falgoosh-${new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-")}.webm` });
      await setState({ state: "idle", message: msg.message });
      chrome.action.setBadgeText({ text: "" });
      setTimeout(() => chrome.offscreen.closeDocument().catch(() => {}), 60000);  // keep the blob alive while it downloads
    } else if (msg.type === "status") {
      await setState({ state: msg.state, message: msg.message });
      if (msg.state !== "recording") chrome.action.setBadgeText({ text: "" });
      if (msg.state === "idle" && await chrome.offscreen.hasDocument()) chrome.offscreen.closeDocument();
    }
    reply({ ok: true });
  })();
  return true;
});
