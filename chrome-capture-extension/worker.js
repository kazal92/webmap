const API = "/api/v1/chrome/capture/";
const BODY_LIMIT = 4 * 1024 * 1024;
const UPLOAD_BATCH = 32;
const UPLOAD_CONCURRENCY = 4;
const MAX_PENDING_RESULTS = 96;
const WIRE_WAIT = 400;
const WIRE_LANES = {
  request:{name:"wire_request_headers", event:"Network.requestWillBeSentExtraInfo"},
  response:{name:"wire_response_headers", event:"Network.responseReceivedExtraInfo"},
};
const SKIP_TYPES = new Set(["Image", "Stylesheet", "Font", "Media", "Manifest"]);
const SKIP_PATH = /\.(?:css|png|jpg|jpeg|gif|webp|avif|svg|ico|woff2?|ttf|eot|mp[34]|webm)$/i;
const TEXT_MEDIA = /^(?:text\/|application\/(?:[\w.-]+\+)?(?:json|xml|javascript|ecmascript|x-www-form-urlencoded))/i;
const missing = state => ({state, text: null});
let active = null;
let starting = false;
let previous = null;
const statusPorts = new Set();

function captureStatus() {
  const session = active;
  return {starting, previous, active:session ? {
    id:session.id, origin:session.scope, scope_mode:session.scopeMode, server:session.server, project:session.project,
    saved:session.saved, pending:session.pending.size, dropped:session.dropped + session.omitted,
    closing:session.closing, stopping:session.stopping, error:session.closeError || session.error,
  } : null};
}

function publishStatus() {
  const status = captureStatus();
  for (const port of statusPorts) {
    try {
      port.postMessage(status);
    } catch {
      statusPorts.delete(port);
    }
  }
}

function localhostServer(value) {
  if (typeof value !== "string" || !/^http:\/\/127\.0\.0\.1:[0-9]{1,5}$/.test(value)) return false;
  const port = Number(value.slice(value.lastIndexOf(":") + 1));
  return port >= 1 && port <= 65535;
}

const TWO_PART_PUBLIC_SUFFIXES = new Set([
  "co.kr", "or.kr", "ne.kr", "re.kr", "pe.kr", "go.kr", "ac.kr", "hs.kr", "ms.kr", "es.kr", "sc.kr", "kg.kr",
  "seoul.kr", "busan.kr", "daegu.kr", "incheon.kr", "gwangju.kr", "daejeon.kr", "ulsan.kr", "gyeonggi.kr",
  "co.jp", "ne.jp", "or.jp", "ac.jp", "ad.jp", "ed.jp", "go.jp", "gr.jp", "lg.jp",
  "co.uk", "org.uk", "me.uk", "ac.uk", "gov.uk", "ltd.uk", "plc.uk",
  "com.au", "net.au", "org.au", "edu.au", "gov.au",
  "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn",
  "com.tw", "org.tw", "net.tw", "com.hk", "org.hk", "net.hk",
  "com.br", "net.br", "org.br", "co.nz", "net.nz", "org.nz",
  "co.in", "net.in", "org.in", "com.sg", "co.id", "co.th", "com.vn", "com.my", "com.ph", "com.tr", "co.za",
]);

function siteDomain(hostname) {
  const host = (hostname || "").replace(/^\.+|\.+$/g, "").toLowerCase();
  if (!host || !host.includes(".") || (host.startsWith("[") && host.endsWith("]"))) return null;
  if (/^[0-9.]+$/.test(host)) return null;
  const parts = host.split(".");
  if (parts.some(part => !part) || parts.length < 2) return null;
  const tail = parts.slice(-2).join(".");
  if (TWO_PART_PUBLIC_SUFFIXES.has(tail)) {
    return parts.length >= 3 ? parts.slice(-3).join(".") : null;
  }
  return tail;
}

function inCaptureScope(targetOrigin, scope, scopeMode = "origin") {
  if (!targetOrigin) return false;
  if (targetOrigin === scope) return true;
  if (scopeMode !== "subdomains") return false;
  try {
    const target = new URL(targetOrigin);
    const base = new URL(scope);
    if (target.protocol !== base.protocol) return false;
    const baseDomain = siteDomain(base.hostname);
    return Boolean(baseDomain && siteDomain(target.hostname) === baseDomain);
  } catch {
    return false;
  }
}

function webOrigin(value) {
  try {
    const url = new URL(value);
    return ["http:", "https:"].includes(url.protocol) ? url.origin : null;
  } catch {
    return null;
  }
}

function body(text, limit = BODY_LIMIT) {
  const bytes = new TextEncoder().encode(text);
  if (bytes.length <= limit) return {state:"available", text};
  return {state:"truncated", text:new TextDecoder().decode(bytes.subarray(0, limit))};
}

function headers(entries = {}) {
  return Object.fromEntries(Object.entries(entries).slice(0, 200).map(([key, value]) =>
    [key, String(value).slice(0, 8192)]));
}

function frames(initiator, scope, scopeMode = "origin") {
  const found = [];
  for (let stack = initiator?.stack; stack && found.length < 16; stack = stack.parent) {
    for (const frame of stack.callFrames || []) {
      if (inCaptureScope(webOrigin(frame.url), scope, scopeMode) && frame.url.length <= 4096) {
        found.push({
          url:frame.url, function:frame.functionName.slice(0, 256),
          line:frame.lineNumber + 1, column:frame.columnNumber + 1,
        });
        if (found.length === 16) break;
      }
    }
  }
  return found;
}

async function send(session, path, data, retry = false) {
  const serialized = JSON.stringify(data);
  const headers = {"Content-Type":"application/json", "X-Webmap-Browser-Key":session.key};
  if (session.generation) headers["X-Webmap-Capture-Generation"] = String(session.generation);
  const timeoutMs = path.endsWith("/record") ? 30000 : 10000;
  for (let attempt = 0; ; attempt++) {
    try {
      const response = await fetch(session.server + API + path, {
        method:"POST", headers,
        body:serialized, redirect:"error", signal:AbortSignal.timeout(timeoutMs),
      });
      if (response.ok) return await response.json();
      const detail = (await response.json().catch(() => ({}))).detail;
      const error = new Error(typeof detail === "string" ? detail : "서버 응답 " + response.status);
      error.permanent = response.status < 500;
      error.status = response.status;
      throw error;
    } catch (error) {
      if (!retry || error.permanent || attempt === 2) throw error;
      await new Promise(done => setTimeout(done, 300 * (attempt + 1)));
    }
  }
}

function runQueuedUpload(session, taskFn) {
  session.uploadQueue ??= [];
  session.activeUploads ??= 0;
  return new Promise((resolve, reject) => {
    const run = async () => {
      session.activeUploads++;
      try {
        resolve(await taskFn());
      } catch (error) {
        reject(error);
      } finally {
        session.activeUploads--;
        const next = session.uploadQueue.shift();
        if (next) void next();
      }
    };
    if (session.activeUploads < UPLOAD_CONCURRENCY) void run();
    else session.uploadQueue.push(run);
  });
}

function command(session, method, params = {}) {
  return chrome.debugger.sendCommand({tabId:session.tab}, method, params);
}

function applyResponse(row, result) {
  if (!result) return;
  row.status = result.status >= 100 ? result.status : null;
  row.media = (result.mimeType || "").slice(0, 256);
  row.response_headers = headers(result.headers);
  row.cached ||= Boolean(result.fromDiskCache || result.fromPrefetchCache || result.fromServiceWorker);
}

function wireTrace(session, id) {
  const existing = session.wire.get(id);
  if (existing || session.wire.size >= 600) return existing;
  const trace = {hops:[], request:{index:0,queue:[]}, response:{index:0,queue:[]}};
  session.wire.set(id,trace);
  return trace;
}

function reconcileWire(trace) {
  if (!trace || trace.discard) return;
  // 같은 requestId를 공유하는 리다이렉트 단계 중 Chrome이 예고한 단계에만 연결한다.
  for (const [side, {name}] of Object.entries(WIRE_LANES)) {
    const lane = trace[side];
    while (lane.index < trace.hops.length) {
      const hop = trace.hops[lane.index];
      if (hop.expected === undefined || (hop.expected && !lane.queue.length)) break;
      lane.index++;
      if (!hop.expected) continue;
      const extra = lane.queue.shift();
      if (!hop.item) continue; // 범위 밖 단계의 전송 데이터는 전달하지 않는다.
      hop.item.row[name] = extra.headers;
      if (side === "response") hop.item.row.wire_status = extra.status;
      if (hasWirePair(hop.item)) hop.item.wireReady?.();
    }
  }
}

function expectWire(trace, expected) {
  const hop = trace?.hops.at(-1);
  if (!hop || hop.expected !== undefined) return;
  hop.expected = expected;
  if (hop.item) hop.item.expectWire = expected;
  reconcileWire(trace);
}

function hasWirePair(item) {
  return item.row.wire_request_headers != null && item.row.wire_response_headers != null;
}

function waitForWire(item) {
  if (!item.expectWire || hasWirePair(item)) return Promise.resolve();
  return new Promise(resolve => {
    const done = () => {
      clearTimeout(timer);
      delete item.wireReady;
      resolve();
    };
    const timer = setTimeout(done,WIRE_WAIT);
    item.wireReady = done;
  });
}

function noteWire(session, side, params) {
  const id = params.requestId;
  const trace = wireTrace(session,id);
  if (!trace || trace.discard || trace[side].queue.length >= 24) return;
  if (!trace.hops.length && !trace.awaitingStart) {
    trace.awaitingStart = true;
    setTimeout(() => {
      if (!trace.hops.length && session.wire.get(id) === trace) session.wire.delete(id);
    },WIRE_WAIT);
  }
  trace[side].queue.push({headers:headers(params.headers), status:params.statusCode});
  reconcileWire(trace);
}

function closeWire(session, id) {
  const trace = session.wire.get(id);
  if (trace) setTimeout(() => {
    if (session.wire.get(id) === trace) session.wire.delete(id);
  },WIRE_WAIT);
}

function hasNoResponseBody(row) {
  return row.method === "HEAD" || [204, 205, 304].includes(row.status);
}

async function responseBody(session, id, row) {
  if (hasNoResponseBody(row)) return missing("none");
  if (row.failed || !row.status) return missing("unavailable");
  try {
    const result = await command(session, "Network.getResponseBody", {requestId:id});
    if (!result.base64Encoded) return body(result.body);
    if (!TEXT_MEDIA.test(row.media) && row.resource !== "Script"
        && !/\.(?:m?js|cjs|map)$/i.test(new URL(row.url).pathname)) return missing("binary");
    const limited = result.body.length > (BODY_LIMIT + 2) * 4 / 3;
    const base64 = limited ? result.body.slice(0, Math.ceil(BODY_LIMIT / 3) * 4) : result.body;
    const bytes = Uint8Array.from(atob(base64), char => char.charCodeAt(0));
    const text = new TextDecoder().decode(bytes.subarray(0, BODY_LIMIT));
    return limited || bytes.length > BODY_LIMIT ? {state:"truncated", text} : body(text);
  } catch {
    return missing("unavailable");
  }
}

function finish(session, id, item, allowBody) {
  if (session.pending.size >= MAX_PENDING_RESULTS) {
    session.dropped++;
    publishStatus();
    return;
  }
  const task = (async () => {
    try {
      const completion = hasNoResponseBody(item.row) ? "none" :
        item.row.interrupted ? "interrupted" : "unavailable";
      const response = allowBody ? responseBody(session,id,item.row) : missing(completion);
      const [responseData,requestData] = await Promise.all([response,item.requestBody,waitForWire(item)]);
      item.row.response_body = responseData;
      item.row.request_body = requestData;
      const result = await runQueuedUpload(session, () => send(session, session.id + "/record", item.row, true));
      session.saved = Math.max(session.saved, result.record_count);
      session.omitted = Math.max(session.omitted, result.omitted);
    } catch (error) {
      session.dropped++;
      session.error = error.message;
    }
  })();
  session.pending.add(task);
  publishStatus();
  void task.finally(() => {
    session.pending.delete(task);
    publishStatus();
  });
}

async function stop(reason, detach = true) {
  const session = active;
  if (!session || session.stopping) return;
  session.stopping = true;
  session.closing = reason;
  session.closeError = "";
  publishStatus();
  const unfinished = Array.from(session.requests.values());
  session.requests.clear();
  let summary;
  let failure;
  try {
    await Promise.allSettled(session.pending);
    for (let offset = 0; offset < unfinished.length; offset += UPLOAD_BATCH) {
      for (const item of unfinished.slice(offset,offset + UPLOAD_BATCH)) {
        item.row.interrupted = true;
        finish(session,null,item,false);
      }
      await Promise.allSettled(session.pending);
    }
    summary = await send(session, session.id + "/stop", {reason, dropped:session.dropped}, true);
  } catch (error) {
    failure = error;
  } finally {
    session.wire.clear();
    if (detach) await chrome.debugger.detach({tabId:session.tab}).catch(() => {});
    session.stopping = false;
    if (!failure || failure.status === 404 || failure.status === 409) {
      previous = {server:session.server, origin:session.scope, project:session.project, tab:session.tab,
        reason:summary?.state || "error", error:failure?.message || session.error,
        saved:summary?.record_count ?? session.saved, dropped:summary?.omitted ?? session.dropped + session.omitted};
      if (active === session) active = null;
    } else {
      session.closeError = failure.message;
    }
    publishStatus();
  }
  if (failure) throw failure;
  return summary;
}

async function connect(message) {
  if (!localhostServer(message.server) || typeof message.key !== "string") {
    throw new Error("로컬 서버 주소를 http://127.0.0.1:포트 형식으로 입력하세요.");
  }
  const connection = {server:message.server, key:message.key};
  let result;
  try {
    result = await send(connection, "connect", {});
  } catch (error) {
    if (error.status === 404) throw new Error("연결 확인 주소가 없습니다. WebMap 서버를 최신 코드로 다시 실행하세요.");
    if (!error.status) throw new Error("로컬 서버에 연결할 수 없습니다. 주소와 실행 상태를 확인하세요.");
    throw error;
  }
  await chrome.storage.session.set({connection});
  await chrome.storage.local.set({server:connection.server});
  return result;
}

async function connectedServer(server) {
  const {connection} = await chrome.storage.session.get("connection");
  if (!connection || connection.server !== server) throw new Error("먼저 로컬 서버에 연결하세요.");
  return connection;
}

async function start(message) {
  if (active || starting) throw new Error("진행 중인 캡처를 먼저 종료하세요.");
  if (!localhostServer(message.server) || !Number.isInteger(message.tab)) {
    throw new Error("127.0.0.1의 대시보드 주소와 Chrome 탭을 확인하세요.");
  }
  const connection = await connectedServer(message.server);
  const target = (await chrome.debugger.getTargets()).find(item => item.tabId === message.tab && item.type === "page");
  const scope = webOrigin(target?.url);
  if (!scope || scope !== message.origin || scope === message.server || active || starting) {
    throw new Error("표시된 수집 출처와 일치하는 웹 탭을 선택하세요.");
  }
  const scopeMode = message.scope_mode === "subdomains" ? "subdomains" : "origin";
  starting = true;
  publishStatus();
  const session = {
    ...connection, tab:message.tab, scope, scopeMode,
    project:message.project,
    requests:new Map(), wire:new Map(), pending:new Set(), dropped:0, saved:0, omitted:0,
  };
  try {
    const {resumeSession} = await chrome.storage.local.get("resumeSession");
    const resumeId = resumeSession?.server === session.server ? resumeSession.id : null;
    const created = await send(session, "start", {origin:scope, project:session.project,
      scope_mode:scopeMode, resume:"auto", resume_session:resumeId});
    session.id = created.id;
    session.scopeMode = created.scope_mode || scopeMode;
    session.generation = created.generation;
    session.saved = created.record_count;
    session.omitted = created.omitted;
    active = session;
    await chrome.debugger.attach({tabId:session.tab}, "1.3");
    const result = await command(session, "Page.getFrameTree");
    session.main = result.frameTree.frame.id;
    if (webOrigin(result.frameTree.frame.url) !== scope) throw new Error("탭이 수집 범위를 벗어났습니다.");
    await command(session, "Page.enable");
    await command(session, "Network.enable", {maxPostDataSize:128 * 1024, maxTotalBufferSize:16 * 1024 * 1024,
      maxResourceBufferSize:2 * 1024 * 1024});
    await chrome.storage.local.set({server:message.server, project:session.project,
      resumeSession:{server:session.server,id:session.id}});
    return created;
  } catch (error) {
    if (active === session) await stop(session.generation > 1 ? "detached" : "error").catch(() => {});
    throw error;
  } finally {
    starting = false;
    publishStatus();
  }
}

async function endPaused(message) {
  const connection = await connectedServer(message.server);
  const {paused} = await send(connection, "connect", {});
  const session = paused.find(item => item.id === message.id);
  if (!session) throw new Error("종료할 일시 중지 세션을 찾을 수 없습니다.");
  const summary = await send({...connection, generation:session.generation}, session.id + "/stop", {reason:"user"}, true);
  previous = {...summary, server:connection.server, reason:summary.state,
    saved:summary.record_count, dropped:summary.omitted};
  publishStatus();
  return summary;
}

function requestStarted(session, data) {
  const id = data.requestId;
  const prior = session.requests.get(id);
  const trace = wireTrace(session,id);
  if (data.redirectResponse) {
    if (trace && !trace.hops.length) {
      trace.discard = true;
      trace.request.queue.length = trace.response.queue.length = 0;
    }
    expectWire(trace,Boolean(data.redirectHasExtraInfo));
  }
  if (prior && data.redirectResponse) {
    applyResponse(prior.row, data.redirectResponse);
    finish(session, id, prior, false);
  }
  session.requests.delete(id);
  const {request} = data;
  const mainDocument = data.type === "Document" && data.frameId === session.main;
  const key = webOrigin(request.url);
  if (mainDocument && !inCaptureScope(key, session.scope, session.scopeMode)) {
    void stop("outside_scope").catch(() => {});
    return;
  }
  const document = mainDocument ? request.url : data.documentURL;
  const hop = {};
  if (trace && !trace.discard) trace.hops.push(hop);
  if (!inCaptureScope(key, session.scope, session.scopeMode) ||
      !inCaptureScope(webOrigin(document), session.scope, session.scopeMode) ||
      request.url.length > 4096 || document.length > 4096) return;
  const path = new URL(request.url).pathname;
  if (SKIP_TYPES.has(data.type) || SKIP_PATH.test(path)) return;
  if (session.requests.size >= 1500) {
    session.dropped++;
    publishStatus();
    return;
  }
  const row = {
    id:crypto.randomUUID(), url:request.url, document, method:request.method,
    at:data.wallTime * 1000, resource:data.type || "Other",
    request_headers:headers(request.headers), initiator:frames(data.initiator, session.scope, session.scopeMode),
    response_headers:{}, media:"", status:null, cached:false, failed:false,
  };
  let requestBody = Promise.resolve(missing("none"));
  if (typeof request.postData === "string") {
    requestBody = Promise.resolve(body(request.postData, 128 * 1024));
  } else if (request.hasPostData) {
    requestBody = command(session, "Network.getRequestPostData", {requestId:id})
      .then(result => body(result.postData, 128 * 1024)).catch(() => missing("unavailable"));
  }
  hop.item = {row, requestBody};
  session.requests.set(id,hop.item);
}

chrome.debugger.onEvent.addListener((source, method, params) => {
  const session = active;
  if (!session || session.closing || source.tabId !== session.tab) return;
  if (method === "Page.frameNavigated" && !params.frame.parentId) {
    session.main = params.frame.id;
    if (!inCaptureScope(webOrigin(params.frame.url), session.scope, session.scopeMode)) void stop("outside_scope").catch(() => {});
  }
  if (method === "Network.requestWillBeSent") return requestStarted(session, params);
  for (const [side,{event}] of Object.entries(WIRE_LANES)) {
    if (method === event) return noteWire(session,side,params);
  }
  const loadingFailed = method === "Network.loadingFailed";
  const finished = loadingFailed || method === "Network.loadingFinished";
  const trace = session.wire.get(params.requestId);
  if (method === "Network.responseReceived") expectWire(trace,Boolean(params.hasExtraInfo));
  if (loadingFailed) expectWire(trace,true);
  const item = session.requests.get(params.requestId);
  if (item && method === "Network.responseReceived") {
    applyResponse(item.row, params.response);
    item.row.resource = params.type || item.row.resource;
  } else if (item && method === "Network.requestServedFromCache") {
    item.row.cached = true;
  }
  if (finished) {
    if (item) {
      session.requests.delete(params.requestId);
      item.row.failed = loadingFailed;
      finish(session,params.requestId,item,!loadingFailed);
    }
    closeWire(session,params.requestId);
  }
});

chrome.debugger.onDetach.addListener(source => {
  if (active && !active.closing && source.tabId === active.tab) void stop("detached", false).catch(() => {});
});

chrome.runtime.onConnect.addListener(port => {
  if (port.name !== "capture-status" || port.sender?.url !== chrome.runtime.getURL("popup.html")) return;
  statusPorts.add(port);
  port.onDisconnect.addListener(() => statusPorts.delete(port));
  port.postMessage(captureStatus());
});

async function dispatch(message, sender) {
  if (sender.id !== chrome.runtime.id || sender.url !== chrome.runtime.getURL("popup.html")) return;
  if (message.type === "connect") return connect(message);
  if (message.type === "start") return start(message);
  if (message.type === "pause") return stop("paused");
  if (message.type === "stop") return stop("user");
  if (message.type === "end-paused") return endPaused(message);
  if (message.type === "status") {
    const targets = await chrome.debugger.getTargets();
    return {
      origin:webOrigin(targets.find(t => t.tabId === message.tab && t.type === "page")?.url),
      ...captureStatus(),
    };
  }
}
chrome.runtime.onMessage.addListener((message, sender, reply) => {
  dispatch(message, sender).then(value => reply({value}), error => reply({error:error.message}));
  return true;
});
