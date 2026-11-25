const storage = chrome.storage.local;
let chain = Promise.resolve();
let sending = false;

function mutate(operation) {
  const result = chain.then(async () => {
    const { capture = { queue: [], active: null, error: "" } } = await storage.get("capture");
    const value = await operation(capture);
    await storage.set({ capture });
    return value;
  });
  chain = result.catch(() => {});
  return result;
}

function canonical(url) {
  return url.protocol + "//" + url.hostname + ":" + (url.port || (url.protocol === "https:" ? 443 : 80));
}

function safeUrl(raw, active) {
  try {
    const url = new URL(raw);
    if (canonical(url) !== active.origin || url.username || url.password) return null;
    let path = url.pathname;
    if (!active.unmaskedPaths?.includes(path)) {
      path = path.split("/").map(part => {
        try { return !part || active.words.includes(decodeURIComponent(part)) && !part.includes("%") ? part : "{masked}"; }
        catch { return "{masked}"; }
      }).join("/");
    }
    const query_keys = [...new Set([...url.searchParams.keys()].filter(k => active.words.includes(k)))].slice(0, 50);
    return { path: path.length > 2048 ? "/{masked}" : path, query_keys };
  } catch {
    return null;
  }
}

function append(state, active, kind, fields = {}) {
  if (state.queue.length >= 3000 && !["SESSION_START", "SESSION_END"].includes(kind)) {
    state.error = "전송 대기열이 가득 찼습니다. 서버 연결을 확인하세요.";
    active.paused = true;
    return;
  }
  state.queue.push({
    project: active.project, session: active.session, server: active.server,
    event: { event_id: crypto.randomUUID(), sequence: ++active.sequence, kind,
      at: new Date().toISOString(), origin: active.origin, ...fields }
  });
}

async function flush() {
  if (sending) return;
  sending = true;
  try {
    while (true) {
      const { capture, connection } = await storage.get(["capture", "connection"]);
      const first = capture?.queue[0];
      if (!first || !connection?.key) return;
      const batch = capture.queue.filter(x => x.session === first.session).slice(0, 20);
      const response = await fetch(first.server + "/api/v1/ingest/browser/events", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Webmap-Browser-Key": connection.key },
        body: JSON.stringify({ project: first.project, session: first.session, events: batch.map(x => x.event) }),
        signal: AbortSignal.timeout(3000)
      });
      if (!response.ok) throw new Error("수신 서버 응답 " + response.status);
      const { ack } = await response.json();
      if (!Array.isArray(ack) || batch.some(x => !ack.includes(x.event.event_id))) {
        throw new Error("전송 확인이 일치하지 않습니다.");
      }
      await mutate(s => {
        s.queue = s.queue.filter(x => !ack.includes(x.event.event_id));
        s.error = "";
      });
    }
  } catch (error) {
    await mutate(s => { s.error = error.message; });
  } finally {
    sending = false;
  }
}

function record(operation) {
  void mutate(operation).then(flush).catch(console.error);
}

function sourceFields(details, active) {
  if (active.paused) return null;
  const safe = safeUrl(details.url, active);
  if (!safe || details.tabId !== active.tab) return null;
  return { ...safe, tab: details.tabId, frame: Math.max(0, details.frameId),
    document: details.documentId || null, at: new Date(details.timeStamp || Date.now()).toISOString() };
}

chrome.webNavigation.onCommitted.addListener(d => record(s => {
  const a = s.active;
  const fields = a && sourceFields(d, a);
  if (fields) append(s, a, "PAGE_VIEW", fields);
}));
function spa(d) {
  record(s => {
    const a = s.active;
    const fields = a && sourceFields(d, a);
    if (fields) append(s, a, "SPA_NAVIGATION", fields);
  });
}
chrome.webNavigation.onHistoryStateUpdated.addListener(spa);
chrome.webNavigation.onReferenceFragmentUpdated.addListener(spa);

const filter = { urls: ["http://*/*", "https://*/*"] };
chrome.webRequest.onBeforeRequest.addListener(d => record(s => {
  const a = s.active;
  const fields = a && sourceFields(d, a);
  if (!fields) return;
  const step = a.redirects[d.requestId] || 0;
  a.requests[d.requestId] = true;
  const metadata = { ...fields, request_id: d.requestId, redirect_step: step, method: d.method, resource: d.type };
  append(s, a, "NETWORK_REQUEST", metadata);
  if (d.type === "script") append(s, a, "JS_RESOURCE", metadata);
}), filter);

function response(d, result) {
  record(s => {
    const a = s.active;
    const fields = a && sourceFields(d, a);
    if (!a?.requests[d.requestId]) return;
    delete a.requests[d.requestId];
    const step = a.redirects[d.requestId] || 0;
    if (fields) append(s, a, "NETWORK_RESPONSE", { ...fields, request_id: d.requestId,
      redirect_step: step, method: d.method, resource: d.type,
      status: d.statusCode || null, result });
    if (result === "redirect") a.redirects[d.requestId] = step + 1;
    else delete a.redirects[d.requestId];
  });
}
chrome.webRequest.onCompleted.addListener(d => response(d, d.fromCache ? "cache" : "complete"), filter);
chrome.webRequest.onErrorOccurred.addListener(d => response(d, "error"), filter);
chrome.webRequest.onBeforeRedirect.addListener(d => response(d, "redirect"), filter);

async function configuration(connection) {
  if (!/^http:\/\/127\.0\.0\.1:[0-9]{1,5}$/.test(connection.server) || connection.key.length < 32) {
    throw new Error("로컬 주소와 등록 키를 확인하세요.");
  }
  const response = await fetch(connection.server + "/api/v1/browser/config", {
    headers: { "X-Webmap-Browser-Key": connection.key }, signal: AbortSignal.timeout(3000)
  });
  if (!response.ok) throw new Error("서버 연결 또는 등록 키 오류");
  return response.json();
}

async function message(msg, sender) {
  if (sender.id !== chrome.runtime.id) return;
  if (sender.tab && !sender.url?.startsWith(chrome.runtime.getURL(""))) {
    return mutate(s => {
      const a = s.active;
      const fields = a && sourceFields({ ...sender, tabId: sender.tab.id }, a);
      if (!fields) return {};
      if (msg.type === "policy") return { labels: a.labels };
      if (!["CLICK", "VIEW_CHANGE"].includes(msg.type)) return {};
      const allowed = a.labels.includes(msg.label);
      append(s, a, msg.type, { ...fields, at: msg.at, control: msg.control, label: allowed ? msg.label : null, suppressed: !allowed });
      return {};
    }).then(value => { void flush(); return value; });
  }
  if (msg.type === "config") {
    const projects = await configuration(msg.connection);
    const { capture } = await storage.get("capture");
    if (capture?.active || capture?.queue.length) {
      const { connection } = await storage.get("connection");
      if (connection?.server !== msg.connection.server || connection?.key !== msg.connection.key) {
        throw new Error("현재 탐색과 대기 기록을 먼저 전송하세요.");
      }
    }
    await storage.set({ connection: msg.connection });
    void flush();
    return projects;
  }
  if (msg.type === "start") {
    const { connection } = await storage.get("connection");
    if (!connection) throw new Error("서버에 먼저 연결하세요.");
    const projects = await configuration(connection);
    const p = projects.find(x => x.id === msg.project && x.origins.includes(msg.origin));
    const tab = await chrome.tabs.get(msg.tab);
    if (!p || !tab.url || canonical(new URL(tab.url)) !== msg.origin) throw new Error("선택한 Origin의 탭에서 시작하세요.");
    const scope = new URL(msg.origin);
    const matches = [scope.protocol + "//" + scope.hostname + "/*"];
    await mutate(async s => {
      if (s.active) throw new Error("이미 진행 중인 탐색이 있습니다.");
      if (s.queue.length >= 3000) throw new Error("대기열을 먼저 전송하세요.");
      const registered = await chrome.scripting.getRegisteredContentScripts({ ids: ["webmap-capture"] });
      if (registered.length) await chrome.scripting.unregisterContentScripts({ ids: ["webmap-capture"] });
      await chrome.scripting.registerContentScripts([{id:"webmap-capture",matches,js:["content.js"],allFrames:true}]);
      const a = { project: p.id, origin: msg.origin, tab: msg.tab, words: p.words, labels: p.labels,
        unmaskedPaths: p.unmasked_paths,
        session: crypto.randomUUID(), server: connection.server, sequence: 0, requests: {}, redirects: {} };
      s.active = a;
      const fields = { ...safeUrl(tab.url, a), tab: tab.id, frame: 0 };
      append(s, a, "SESSION_START", { feature: p.labels.includes(msg.feature) ? msg.feature : null,
        role: ["guest","member","admin"].includes(msg.role) ? msg.role : null });
      append(s, a, "PAGE_VIEW", fields);
    });
    await chrome.scripting.executeScript({target:{tabId:tab.id,allFrames:true},files:["content.js"]}).catch(() => {});
    await chrome.alarms.create("webmap-retry", { periodInMinutes: 0.5 });
  }
  if (msg.type === "pause") {
    await mutate(s => {
      if (!s.active) throw new Error("진행 중인 탐색이 없습니다.");
      s.active.paused = !s.active.paused;
      if (s.active.paused) {
        s.active.requests = {};
        s.active.redirects = {};
      }
    });
  }
  if (msg.type === "stop") {
    await mutate(s => {
      if (s.active) append(s,s.active,"SESSION_END");
      s.active = null;
    });
    const scripts = await chrome.scripting.getRegisteredContentScripts({ids:["webmap-capture"]});
    if (scripts.length) await chrome.scripting.unregisterContentScripts({ids:["webmap-capture"]});
  }
  void flush();
  return true;
}

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  message(msg, sender).then(value => reply({ value }), error => reply({ error: error.message }));
  return true;
});
chrome.alarms.onAlarm.addListener(alarm => { if (alarm.name === "webmap-retry") void flush(); });
chrome.runtime.onStartup.addListener(async () => {
  await chrome.alarms.create("webmap-retry", { periodInMinutes: 0.5 });
  void flush();
});
