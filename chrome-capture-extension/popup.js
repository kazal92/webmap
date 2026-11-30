const el = id => document.getElementById(id);
let tab;
let current = {};
let origin;
let connection;
let connectionError = "";
let captureError = "";
let busy = "";
let statusPort;

async function call(message) {
  const result = await chrome.runtime.sendMessage(message);
  if (result.error) throw new Error(result.error);
  return result.value;
}

function note(id, message, tone = "") {
  const node = el(id);
  if (node.textContent !== message) node.textContent = message;
  node.dataset.tone = tone;
}

function configured() {
  return connection?.server === el("server").value.trim() && connection.key === el("key").value.trim();
}

function pausedCapture() {
  const mode = el("scope-mode").value;
  return configured() ? connection.paused.find(item =>
    item.project === el("project").value && item.origin === origin && (item.scope_mode || "origin") === mode) : null;
}

function render() {
  const {active, previous, starting} = current;
  const connected = configured();
  const project = el("project").value;
  if (active?.scope_mode) el("scope-mode").value = active.scope_mode;
  const paused = pausedCapture();
  const locked = Boolean(active || starting || busy);
  el("server").disabled = el("key").disabled = el("connect").disabled = locked;
  el("connect").textContent = busy === "connect" ? "연결 확인 중…" : "연결";
  el("project-controls").hidden = !connected;
  el("project").disabled = locked || !project;
  el("scope-mode").disabled = locked;
  el("scope").textContent = active?.origin || origin || "HTTP 웹 탭을 선택하세요.";
  el("start").textContent = paused ? "캡처 재개" : "캡처 시작";
  el("start").disabled = !connected || !project || !origin || origin === connection.server || locked;
  el("pause").disabled = !active || Boolean(busy || starting || active.stopping || (active.closing && active.closing !== "paused"));
  el("stop").disabled = !(active || paused) || Boolean(busy || starting || active?.stopping);
  el("open").disabled = !connected;
  note("connection-status", connectionError || (busy === "connect" ? "서버 주소와 등록 키 확인 중…" :
    connected ? (project ? "연결됨" : "연결됨 · Chrome 지도에서 프로젝트를 만들어 주세요.") : "연결 대기"),
    connectionError ? "error" : connected ? "ok" : "");

  const recent = connected && previous?.server === connection.server && previous?.project === project &&
    (previous.origin === origin || previous.reason === "outside_scope" && previous.tab === tab?.id) ? previous : null;
  const report = active || paused || recent;
  const message = busy === "start" || starting ? "캡처 시작 중…" :
    active?.stopping || busy === "stop" ? "전송 중인 기록 정리 중…" :
    active?.closing ? "세션 상태 전송 실패 · 종료를 눌러 다시 시도하세요." :
    active ? "캡처 중" : paused ? "일시 중지 · 같은 세션에서 재개할 수 있어요." :
    recent?.reason === "detached" ? "Chrome 연결 해제 · 캡처 시작을 누르면 이어서 기록합니다." :
    recent?.reason === "outside_scope" ? "캡처 종료 · 수집 출처 밖으로 이동했습니다." :
    recent?.reason === "user" ? "캡처 종료" : "캡처 대기";
  const stats = report ? [
    "서버에 저장 " + (report.saved ?? report.record_count) + "건",
    ...(active ? ["전송 중 " + active.pending + "건"] : []),
    ...((report.dropped ?? report.omitted) ? ["누락 " + (report.dropped ?? report.omitted) + "건"] : []),
  ] : [];
  const error = captureError || active?.error || recent?.error;
  note("status", [message, ...stats, error].filter(Boolean).join(" · "), error ? "error" : active && !active.closing ? "ok" : "");
}

function updateStatus(snapshot) {
  current = snapshot;
  render();
}

async function refresh() {
  const status = await call({type:"status", tab:tab?.id});
  origin = status.origin;
  updateStatus(status);
}

function watchStatus() {
  const port = chrome.runtime.connect({name:"capture-status"});
  statusPort = port;
  port.onMessage.addListener(updateStatus);
  port.onDisconnect.addListener(() => {
    if (statusPort !== port) return;
    statusPort = null;
    setTimeout(watchStatus, 500);
  });
}

async function connect() {
  if (busy) return;
  const selectedProject = el("project").value;
  const server = el("server").value.trim();
  const key = el("key").value.trim();
  busy = "connect";
  connectionError = "";
  connection = undefined;
  render();
  try {
    const {project} = await chrome.storage.local.get("project");
    const {projects, paused} = await call({type:"connect", server, key});
    connection = {server, key, paused};
    const select = el("project");
    select.replaceChildren(...projects.map(project => new Option(project.name, project.id)));
    const preferred = current.active?.project || selectedProject || project;
    if (projects.some(item => item.id === preferred)) select.value = preferred;
  } catch (error) {
    connectionError = error.message;
  } finally {
    busy = "";
    render();
  }
}

async function perform(action, request) {
  if (busy) return;
  busy = action;
  captureError = "";
  render();
  try {
    const result = await call(request);
    if (result && connection) {
      connection.paused = connection.paused.filter(item => item.id !== result.id);
      if (result.state === "paused") connection.paused.unshift(result);
    }
    await refresh();
  } catch (error) {
    captureError = error.message;
  } finally {
    busy = "";
    render();
  }
}

el("connect").onclick = connect;
el("start").onclick = () => perform("start", {
  type:"start", tab:tab?.id, origin, project:el("project").value,
  server:connection?.server, scope_mode:el("scope-mode").value,
});
el("pause").onclick = () => perform("pause", {type:"pause"});
el("stop").onclick = () => perform("stop", current.active ? {type:"stop"} :
  {type:"end-paused", server:connection?.server, id:pausedCapture()?.id});
el("scope-mode").onchange = () => {
  captureError = "";
  void chrome.storage.local.set({scopeMode:el("scope-mode").value});
  render();
};
el("project").onchange = () => {
  captureError = "";
  void chrome.storage.local.set({project:el("project").value});
  render();
};
for (const field of ["server","key"]) {
  el(field).oninput = () => {
    connectionError = "";
    captureError = "";
    render();
  };
}
el("open").onclick = () => {
  if (!configured()) return;
  const project = el("project").value;
  void chrome.tabs.create({url:connection.server + "/chrome-map" + (project ? "?project=" + encodeURIComponent(project) : "")});
};
chrome.tabs.onUpdated.addListener((tabId, change) => {
  if (tabId === tab?.id && (change.url || change.status === "complete")) void refresh().catch(() => {});
});

async function initialize() {
  [tab] = await chrome.tabs.query({active:true,currentWindow:true});
  const [{server, scopeMode}, stored] = await Promise.all([
    chrome.storage.local.get(["server", "scopeMode"]),
    chrome.storage.session.get("connection"),
  ]);
  if (server) el("server").value = server;
  if (scopeMode === "subdomains") el("scope-mode").value = scopeMode;
  await refresh();
  watchStatus();
  if (stored.connection && stored.connection.server === server) {
    el("key").value = stored.connection.key;
    await connect();
  }
}

void initialize().catch(error => {
  connectionError = error.message;
  render();
});
