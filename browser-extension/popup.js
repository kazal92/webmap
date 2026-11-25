const el = id => document.getElementById(id);
let projects = [];

async function send(message) {
  const result = await chrome.runtime.sendMessage(message);
  if (result.error) throw new Error(result.error);
  return result.value;
}

function choices() {
  const p = projects.find(p => p.id === el("project").value);
  el("origin").replaceChildren(...(p?.origins || []).map(s => new Option(s,s)));
  el("feature").replaceChildren(new Option("선택 안 함",""), ...(p?.labels || []).map(s => new Option(s,s)));
  el("start").disabled = !p;
}

function status(capture) {
  el("pause").disabled = !capture?.active;
  el("pause").textContent = capture?.active?.paused ? "재개" : "일시정지";
  el("status").textContent = (capture?.active?.paused ? "일시정지" : capture?.active ? "탐색 중" : "탐색 중지") +
    " · 전송 대기 " + (capture?.queue.length || 0) + "건" + (capture?.error ? " · " + capture.error : "");
}

async function perform(run) {
  try {
    await run();
    status((await chrome.storage.local.get("capture")).capture);
  } catch (error) {
    el("status").textContent = error.message;
  }
}

async function connect() {
  const connection = {server:el("server").value.trim(),key:el("key").value.trim()};
  projects = await send({type:"config",connection});
  el("project").replaceChildren(...projects.map(p => new Option(p.id,p.id)));
  choices();
}

el("project").onchange = choices;
el("connect").onclick = () => perform(connect);
el("start").onclick = () => perform(async () => {
  const origin = el("origin").value;
  const parsed = new URL(origin);
  if (!await chrome.permissions.request({origins:[parsed.protocol+"//"+parsed.hostname+"/*"]})) {
    throw new Error("사이트 권한이 필요합니다.");
  }
  const [tab] = await chrome.tabs.query({active:true,currentWindow:true});
  await send({type:"start", tab:tab.id, project:el("project").value, origin,
    feature:el("feature").value, role:el("role").value});
});
el("pause").onclick = () => perform(() => send({type:"pause"}));
el("stop").onclick = () => perform(() => send({type:"stop"}));
chrome.storage.onChanged.addListener(changes => {if (changes.capture) status(changes.capture.newValue);});
perform(async () => {
  const { connection } = await chrome.storage.local.get("connection");
  if (connection) {
    el("server").value = connection.server;
    el("key").value = connection.key;
    await connect();
  }
});
