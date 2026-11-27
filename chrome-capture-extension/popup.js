const el = id => document.getElementById(id);
let tab;
let current;
let sessions = [];
let configuredServer = "";
let refreshVersion = 0;

async function call(message) {
  const result = await chrome.runtime.sendMessage(message);
  if (result.error) throw new Error(result.error);
  return result.value;
}

function serverAddress() {
  const server = el("server").value.trim();
  if (!/^http:\/\/127\.0\.0\.1:[0-9]{1,5}$/.test(server)) throw new Error("로컬 서버 주소를 확인하세요.");
  return server;
}

async function refreshProjects(version) {
  const server = serverAddress();
  const stored = await chrome.storage.local.get(["server","project","resumeSession"]);
  const previousProject = configuredServer === server ? el("project").value :
    stored.server === server ? stored.project : "";
  const [projects, captured] = await Promise.all(["projects","sessions"].map(async endpoint => {
    const response = await fetch(server + "/api/v1/chrome/" + endpoint,{signal:AbortSignal.timeout(4000)});
    if (!response.ok) throw new Error("Chrome 지도의 프로젝트를 불러오지 못했습니다 · HTTP " + response.status);
    return response.json();
  }));
  if (version !== refreshVersion || server !== el("server").value.trim()) return;
  sessions = captured.filter(session => session.state === "detached" ||
    (session.state === "active" && stored.resumeSession?.server === server && session.id === stored.resumeSession.id));
  el("project").replaceChildren(...projects.map(project => new Option(project.name,project.id)));
  const choice = current?.active?.project || previousProject;
  if (projects.some(project => project.id === choice)) el("project").value = choice;
  configuredServer = server;
}

function render() {
  const project = el("project").value;
  const ready = configuredServer === el("server").value.trim() && project && current?.origin && !current.active;
  el("scope").textContent = current?.active?.origin || current?.origin || "HTTP 웹 탭을 선택하세요.";
  el("start").disabled = !ready;
  el("resume").disabled = !ready || !sessions.some(s => s.project === project && new URL(s.origin).origin === current.origin);
  el("stop").disabled = !current?.active;
  el("project").disabled = Boolean(current?.active);
  el("status").textContent = current?.active ? (current.active.error || "캡처 중 · 새로고침 후 탐색하세요.")
    : (current?.previous?.error || (current?.previous?.reason === "detached" ? "연결 해제 · 기존 기록을 이어서 캡처할 수 있습니다."
      : current?.previous ? "캡처 종료" : ""));
}

async function refresh() {
  const version = ++refreshVersion;
  const status = await call({type:"status", tab:tab?.id});
  if (version !== refreshVersion) return;
  current = status;
  try {
    await refreshProjects(version);
  } catch (error) {
    if (version !== refreshVersion) return;
    configuredServer = "";
    el("project").replaceChildren();
    render();
    el("status").textContent = error.message;
    return;
  }
  if (version === refreshVersion) render();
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

function begin(resume) {
  const button = el(resume ? "resume" : "start");
  return perform(button, () => call({
    type:"start", tab:tab.id, origin:current.origin, project:el("project").value, resume,
    server:serverAddress(), key:el("key").value.trim(),
  }));
}

el("start").onclick = () => begin(false);
el("resume").onclick = () => begin(true);
el("project").onchange = render;
el("server").oninput = render;
el("projects-reload").onclick = () => void refresh();
el("stop").onclick = () => perform(el("stop"), () => call({type:"stop"}));
el("open").onclick = () => perform(null, () => {
  const server = current?.active?.server || serverAddress();
  const project = el("project").value;
  return chrome.tabs.create({url:server + "/chrome-map" + (project ? "?project=" + encodeURIComponent(project) : "")});
});

perform(null, async () => {
  [tab] = await chrome.tabs.query({active:true,currentWindow:true});
  const {server} = await chrome.storage.local.get("server");
  if (server) el("server").value = server;
});
