const el = id => document.getElementById(id);
let tab;
let current;

async function call(message) {
  const result = await chrome.runtime.sendMessage(message);
  if (result.error) throw new Error(result.error);
  return result.value;
}

async function refresh() {
  current = await call({type:"status", tab:tab?.id});
  el("scope").textContent = current.active?.origin || current.origin || "HTTP 웹 탭을 선택하세요.";
  el("start").disabled = !current.origin || Boolean(current.active);
  el("stop").disabled = !current.active;
  el("status").textContent = current.active ? (current.active.error || "캡처 중 · 새로고침 후 탐색하세요.")
    : (current.previous?.error || (current.previous ? "캡처 종료" : ""));
}

async function perform(button, action) {
  if (button) button.disabled = true;
  try {
    await action();
    await refresh();
  } catch (error) {
    await refresh().catch(() => {});
    el("status").textContent = error.message;
  }
}

el("start").onclick = () => perform(el("start"), () => call({
  type:"start", tab:tab.id, origin:current.origin,
  server:el("server").value.trim(), key:el("key").value.trim(),
}));
el("stop").onclick = () => perform(el("stop"), () => call({type:"stop"}));
el("open").onclick = () => perform(null, () => {
  const server = current?.active?.server || el("server").value.trim();
  if (!/^http:\/\/127\.0\.0\.1:[0-9]{1,5}$/.test(server)) throw new Error("로컬 서버 주소를 확인하세요.");
  return chrome.tabs.create({url:server + "/chrome-map"});
});

perform(null, async () => {
  [tab] = await chrome.tabs.query({active:true,currentWindow:true});
  const {server} = await chrome.storage.local.get("server");
  if (server) el("server").value = server;
});
