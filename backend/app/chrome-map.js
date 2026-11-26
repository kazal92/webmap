"use strict";

const el = id => document.getElementById(id);
const api = "/api/v1/chrome/sessions";
const savedApi = "/api/v1/chrome/sites";
const pageSize = 80;
const collator = new Intl.Collator("ko", {numeric:true});
const labels = {
  active:"캡처 중", user:"캡처 종료", detached:"Chrome 연결 해제",
  outside_scope:"다른 출처로 이동해 종료", error:"캡처 연결 오류", saved:"저장된 지도",
  HTTP:"HTTP 관찰", CALL:"JS 호출식", STRING:"문자열 참조",
  COMMENT:"주석", NAVIGATION:"화면 이동", DYNAMIC:"동적 주소 미해결",
  EXACT:"전체 경로 일치", TEMPLATE:"템플릿 일치",
  CALL_METHOD_UNKNOWN:"코드상 호출식 · Method 미확인",
  RUNTIME:"실제 요청 시작 위치 · Chrome",
  OK:"분석 완료", PARSE_ERROR:"파싱 실패", ANALYZER_ERROR:"분석기 오류",
  ANALYSIS_LIMIT:"분석 파일 한도 초과", available:"본문 확보", none:"본문 없음",
  unavailable:"본문 미확보", truncated:"본문 일부만 확보", binary:"바이너리 본문",
  interrupted:"캡처 종료로 본문 미완료",
  CAPTURED_MAP:"원본 위치 있음", NO_MAP:"소스맵 참조 없음", MAP_UNAVAILABLE:"소스맵 미확보",
  MAP_AMBIGUOUS:"소스맵 버전 불명확", MAP_INVALID:"소스맵 해석 실패",
  HARDCODED_CREDENTIAL:"하드코딩된 인증정보 후보", PRIVATE_KEY_HEADER:"개인 키 헤더 후보",
};

let sessionId = "";
let siteId = "";
let currentView = "routes";
let mapRevision = -1;
let sessionData = {routes:[],assets:[],sensitive:[],unresolved:[]};
let routeId = "";
let recordId = "";
let detailGeneration = 0;
let latestDetail = null;
let evidenceOpen = false;
let stringOffset = 0;
let selectedString = "";
let positionOffset = 0;
let stringGeneration = 0;
let positionGeneration = 0;
let previewGeneration = 0;
let refreshRunning = false;
let stringTimer;
let reviewContext = null;
const reviewDrafts = new Map();

function add(parent, tag, text, css) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (css) node.className = css;
  parent.append(node);
  return node;
}

function button(parent, label, fn, css) {
  const node = add(parent, "button", label, css);
  node.type = "button";
  node.addEventListener("click", fn);
  return node;
}

async function load(path, data, method = "POST") {
  const response = await fetch(path, data === undefined ? undefined : {
    method, headers:{"Content-Type":"application/json","X-Webmap-Action":method === "PATCH" ? "review" : "sync"},
    body:JSON.stringify(data),
  });
  if (!response.ok) {
    const failure = await response.json().catch(() => ({}));
    const error = new Error(typeof failure.detail === "string" ? failure.detail : "서버 응답 " + response.status);
    error.status = response.status;
    throw error;
  }
  return response.json();
}

function sessionURL(sid = sessionId) {
  return api + "/" + sid;
}

function savedView(sid = sessionId) {
  return sid.startsWith("saved:");
}

function statusError(error) {
  el("status").textContent = error.message;
}

function filename(url) {
  try {
    const path = new URL(url).pathname;
    return path.substring(path.lastIndexOf("/") + 1) || path;
  } catch {
    return url;
  }
}

function formatLocation(item) {
  return filename(item.url) + ":" + item.line + ":" + item.column;
}

function isActive(sid, generation, current) {
  return sid === sessionId && generation === current;
}

function closePreview() {
  previewGeneration++;
  el("source-preview").hidden = true;
}

async function showPosition(item) {
  const sid = sessionId;
  const generation = ++previewGeneration;
  const asset = item.asset || sessionData.assets.find(entry => entry.url === item.url && entry.status === "OK")?.id;
  el("source-title").textContent = formatLocation(item);
  el("source-code").textContent = item.original
    ? "원본 위치 " + item.original.file + ":" + item.original.line + ":" + item.original.column + "\n"
    : "";
  el("source-preview").hidden = false;
  el("source-preview").scrollIntoView({block:"nearest"});
  if (!asset) {
    el("source-code").textContent += "해당 위치의 JS 본문을 확보하지 못했습니다.";
    return;
  }
  try {
    const row = await load(sessionURL(sid) + "/records/" + asset);
    if (!isActive(sid, generation, previewGeneration)) return;
    const line = row.response_body.text?.split(/\r\n|[\n\r\u2028\u2029]/)[item.line - 1];
    if (line === undefined) {
      el("source-code").textContent += "이 줄의 JS 본문을 확인할 수 없습니다.";
      return;
    }
    const column = Math.min(item.column - 1, line.length);
    const start = Math.max(0, column - 120);
    el("source-code").textContent += (start ? "…" : "") + line.slice(start,column + 160)
      + (line.length > column + 160 ? "…" : "") + "\n" + " ".repeat(column - start + (start ? 1 : 0)) + "^";
  } catch (error) {
    if (isActive(sid, generation, previewGeneration)) el("source-code").textContent = error.message;
  }
}

function renderPosition(parent, item, title) {
  const row = add(parent, "div", undefined, "row");
  add(row, "strong", title);
  if (item.target) add(row, "code", item.target);
  button(row, formatLocation(item), () => void showPosition(item));
  if (item.function) add(row, "code", item.function);
  if (item.callers?.length) {
    const callers = add(row, "details");
    add(callers, "summary", "이 함수를 참조하는 호출식");
    for (const call of item.callers) {
      const position = {...item,...call,original:null};
      button(callers, call.function + " · " + formatLocation(position), () => void showPosition(position));
    }
  }
  if (item.original) add(row, "span", item.original.file + ":" + item.original.line + ":" + item.original.column);
  return row;
}

function selectedRoute() {
  return sessionData.routes.find(route => route.id === routeId);
}

function pickRoute(id) {
  const changed = routeId !== id;
  routeId = id;
  if (changed) {
    recordId = "";
    evidenceOpen = false;
    closePreview();
  }
  updateSelection();
  void renderDetail().catch(statusError);
}

function updateSelection() {
  el("route-tree").querySelectorAll("[data-route]").forEach(node =>
    node.setAttribute("aria-current", String(node.dataset.route === routeId)));
}

function renderTree() {
  const query = el("route-query").value.trim().toLocaleLowerCase();
  const routes = sessionData.routes.filter(route =>
    ((route.method || "") + " " + route.path).toLocaleLowerCase().includes(query));
  el("route-count").textContent = routes.length + "개";
  const root = {branches:new Map(), routes:[]};
  for (const route of routes) {
    const parts = route.path.split("/").slice(1);
    let branch = root;
    for (const part of parts.slice(0, 24).slice(0, -1)) {
      if (!branch.branches.has(part)) branch.branches.set(part, {branches:new Map(),routes:[]});
      branch = branch.branches.get(part);
    }
    branch.routes.push(route);
  }
  const output = document.createDocumentFragment();
  function writeTree(parent, branch) {
    const list = add(parent, "ul");
    const children = [
      ...branch.routes.map(route => ({name:route.path.split("/").at(-1),route})),
      ...Array.from(branch.branches, ([name,child]) => ({name,child})),
    ];
    children.sort((a,b) => collator.compare(a.name, b.name));
    for (const {name,route,child} of children) {
      const line = add(list, "li");
      if (child) {
        add(line, "span", "/" + name, "segment");
        writeTree(line, child);
      } else {
        const node = button(line, (route.method || "?") + " " + route.path, () => pickRoute(route.id), "path-button");
        node.dataset.route = route.id;
        for (const source of route.sources) add(node, "span", labels[source], "tag");
      }
    }
  }
  if (routes.length) writeTree(output, root);
  else add(output, "p", query ? "검색 결과가 없습니다." : "관찰한 요청이나 경로가 아직 없습니다.");
  el("route-tree").replaceChildren(output);
  updateSelection();
}

function updateOptions(id, options, selected) {
  const old = el(id);
  old.replaceChildren(...options.map(([value,label]) => new Option(label, value)));
  old.value = selected;
}

function formatHeaders(entries) {
  return Object.entries(entries).map(([key,value]) => key + ": " + value).join("\n");
}

function exchangeSide(first, headers, wire, data) {
  const bodyText = data.state === "available" ? data.text || "" :
    "[" + labels[data.state] + "]" + (data.text ? "\n" + data.text : "");
  const headerTitle = wire == null ? "전송 헤더 미확보 · Chrome 관찰 헤더" : "실제 전송 헤더";
  const headerText = formatHeaders(wire ?? headers);
  return [first, headerTitle + (headerText ? "\n" + headerText : ""), bodyText].join("\n\n");
}

function observedStatus(record) {
  return record.status ? "브라우저 응답 " + record.status : "브라우저 응답 미확보";
}

function responseStatus(record) {
  const wire = record.wire_status == null ? "실제 전송 상태 미확보" : "실제 전송 " + record.wire_status;
  const statuses = record.wire_status != null && record.wire_status === record.status
    ? [wire] : [wire,observedStatus(record)];
  if (record.failed) statuses.push("요청 실패");
  if (record.cached) statuses.push("캐시");
  if (record.interrupted) statuses.push("캡처 종료");
  return statuses.join(" · ");
}

function showSavedEvidence(data) {
  el("saved-statuses").textContent = ["WIRE", "BROWSER"].map(side => {
    const codes = data.statuses.filter(entry => entry.side === side).map(entry => entry.code);
    return codes.length ? (side === "WIRE" ? "실제 전송 " : "브라우저 응답 ") + codes.join(", ") : "";
  }).filter(Boolean).join(" · ") || "저장된 HTTP 상태가 없습니다.";
  const positions = el("saved-positions");
  positions.replaceChildren();
  for (const item of data.locations) {
    const location = (item.file || "파일 이름 미확인") + ":" + item.line + ":" + item.column;
    const original = item.original_file ? item.original_file + ":" + item.original_line + ":" + item.original_column : "";
    add(positions, "li", [labels[item.kind],location,item.function,original].filter(Boolean).join(" · "));
  }
  if (!data.locations.length) add(positions,"li","저장된 JS 위치가 없습니다.");
}

function showReview(context) {
  el("review-state").value = context.draft?.state || context.value?.state || "UNREVIEWED";
  el("review-note").value = context.draft?.note ?? context.value?.note ?? "";
  el("review-result").textContent = context.message || "";
  for (const id of ["review-state","review-note","review-save"]) el(id).disabled = !context.value || context.saving;
}

async function reviewFor(route) {
  const path = savedApi + "/" + siteId + "/routes/" + route.saved_id;
  let context = reviewDrafts.get(path);
  if (!context) {
    context = {path,value:null,message:"불러오는 중"};
    reviewDrafts.set(path,context);
  }
  if (reviewContext !== context) {
    reviewContext = context;
    showReview(context);
  }
  el("review-path").textContent = "저장 경로 " + route.saved_path;
  const revision = savedView() ? mapRevision : null;
  if (context.data && savedView()) showSavedEvidence(context.data);
  if (context.loading || (context.data && (revision === null || context.revision === revision))) return;
  context.loading = true;
  try {
    const data = await load(path);
    context.data = data;
    context.revision = revision;
    if (!context.draft && !context.saving) {
      context.value = data.review;
      if (context.message === "불러오는 중") context.message = "";
    }
    if (reviewContext === context) {
      if (savedView()) showSavedEvidence(data);
      if (!context.draft) showReview(context);
    }
  } catch (error) {
    context.message = error.message;
    if (reviewContext === context) showReview(context);
  } finally {
    context.loading = false;
  }
}

function editReview() {
  if (!reviewContext?.value) return;
  reviewContext.draft = {state:el("review-state").value,note:el("review-note").value};
  reviewContext.message = "저장 전 변경 사항이 있습니다.";
  el("review-result").textContent = reviewContext.message;
}

async function saveReview(event) {
  event.preventDefault();
  const context = reviewContext;
  if (!context?.value || context.saving) return;
  const values = context.draft || context.value;
  context.saving = true;
  context.message = "저장 중";
  showReview(context);
  try {
    context.value = await load(context.path,{...values,version:context.value.version},"PATCH");
    context.draft = null;
    context.message = "저장했습니다.";
  } catch (error) {
    context.message = error.message;
    if (error.status === 409) {
      // 다른 편집을 먼저 불러오되 사용자가 적은 초안은 유지한다.
      try {
        const data = await load(context.path);
        context.value = data.review;
        context.message = "다른 화면에서 메모가 갱신됐습니다. 현재 초안을 다시 확인하고 저장하세요.";
        context.draft ||= {state:values.state,note:values.note};
      } catch {}
    }
  } finally {
    context.saving = false;
    if (reviewContext === context) showReview(context);
  }
}

async function renderDetail() {
  const sid = sessionId;
  const generation = ++detailGeneration;
  const route = selectedRoute();
  const detail = el("route-detail");
  detail.hidden = !route;
  el("route-title").textContent = route ? (route.method || "메서드 미확인") + " " + route.path : "경로를 선택하세요";
  if (!route) {
    reviewContext = null;
    return;
  }
  const archived = savedView(sid);
  el("live-controls").hidden = archived;
  el("saved-evidence").hidden = !archived;
  if (archived && reviewContext?.path !== savedApi + "/" + siteId + "/routes/" + route.saved_id) {
    el("saved-positions").replaceChildren();
    el("saved-statuses").textContent = "불러오는 중";
  }
  void reviewFor(route);
  if (archived) {
    el("exchange").hidden = true;
    el("evidence").hidden = true;
    el("route-fields").replaceChildren();
    return;
  }
  if (!route.records.some(row => row.id === recordId)) recordId = route.records[0]?.id || "";
  const captured = recordId;
  const records = route.records.map(row => [row.id, [
    row.failed ? "요청 실패" : row.wire_status != null ? "HTTP " + row.wire_status : observedStatus(row),
    new Date(row.at).toLocaleTimeString(), row.url,
  ].join(" · ")]);
  updateOptions("requests", records.length ? records : [["","이 세션에서 HTTP 미관찰"]], captured);
  el("requests").disabled = !captured;
  el("exchange").hidden = !captured;
  el("evidence").hidden = !evidenceOpen;
  el("route-fields").replaceChildren();
  if (captured) {
    if (latestDetail?.id !== captured) {
      el("request-raw").textContent = "요청 불러오는 중";
      el("response-raw").textContent = "응답 불러오는 중";
    }
    const record = latestDetail?.id === captured ? latestDetail :
      await load(sessionURL(sid) + "/records/" + captured);
    if (!isActive(sid,generation,detailGeneration)) return;
    latestDetail = record;
    el("request-raw").textContent = exchangeSide(record.method + " " + record.url,
      record.request_headers,record.wire_request_headers,record.request_body);
    el("response-raw").textContent = exchangeSide(responseStatus(record),
      record.response_headers,record.wire_response_headers,record.response_body);
    for (const field of record.fields.filter(entry => entry.names.length)) {
      add(el("route-fields"), "p", field.kind + " · " + field.names.join(", ") + " · " + field.source);
    }
  }
  if (evidenceOpen) await renderEvidence(sid,generation,route,captured);
}

async function renderEvidence(sid,generation,route,captured) {
  const host = el("evidence-list");
  host.replaceChildren();
  const path = captured ? "/records/" + captured : "/routes/" + route.id;
  const results = await load(sessionURL(sid) + path + "/references");
  if (!isActive(sid,generation,detailGeneration)) return;
  const frames = captured ? latestDetail?.initiator || [] : [];
  for (const frame of frames) renderPosition(host,frame,"실제 요청 시작 위치 · Chrome");
  for (const result of results) {
    const row = renderPosition(host,result,labels[result.match || result.kind]);
    if (result.target && result.kind !== "COMMENT") {
      button(row, "문자열에서 찾기", () => openStrings(result.target, result.asset));
    }
    for (const field of result.fields || []) {
      add(row, "span", field.kind + " · " + field.names.join(", ") + " · " + field.source);
    }
  }
  if (!frames.length && !results.length) add(host, "p", "이 경로에 연결할 코드 근거를 찾지 못했습니다.");
  button(host, "JS 문자열에서 경로 검색", () => openStrings(route.path));
}

function openStrings(query, asset = "") {
  el("string-query").value = query;
  el("string-kind").value = "";
  el("string-asset").value = asset;
  resetStrings();
  setView("strings");
}

function renderAnalysis() {
  const names = [["asset-list",sessionData.assets],["unresolved-list",sessionData.unresolved],
    ["sensitive-list",sessionData.sensitive]];
  for (const [id,entries] of names) {
    const host = el(id);
    host.replaceChildren();
    if (!entries.length) add(host, "p", "표시할 항목이 없습니다.");
    for (const item of entries) {
      if (id === "asset-list") {
        const row = add(host, "div", undefined, "row");
        add(row, "strong", filename(item.url));
        add(row, "span", [labels[item.status],labels[item.map_status],item.limited ? "일부 항목만 분석" : ""].filter(Boolean).join(" · "));
        if (item.status === "OK") button(row, "문자열 보기", () => {
          el("string-asset").value = item.id;
          el("string-query").value = "";
          el("string-kind").value = "";
          resetStrings();
          setView("strings");
        });
      } else {
        const row = renderPosition(host,item,labels[item.kind]);
        if (item.reason) add(row,"span",item.reason);
      }
    }
  }
}

function stringFilters() {
  return {
    query:el("string-query").value, kind:el("string-kind").value,
    asset:el("string-asset").value || null,
  };
}

function resetStrings() {
  positionGeneration++;
  selectedString = "";
  stringOffset = 0;
  positionOffset = 0;
  el("occurrences").hidden = true;
}

async function renderStrings() {
  const sid = sessionId;
  const generation = ++stringGeneration;
  const data = await load(sessionURL(sid) + "/strings", {...stringFilters(),offset:stringOffset});
  if (!isActive(sid,generation,stringGeneration) || currentView !== "strings") return;
  el("string-count").textContent = data.total + "개";
  el("strings-prev").disabled = stringOffset === 0;
  el("strings-next").disabled = stringOffset + pageSize >= data.total;
  el("string-list").replaceChildren();
  for (const group of data.items) {
    const row = add(el("string-list"),"tr");
    const text = add(row,"td");
    button(text, group.value || "(빈 문자열)", () => {
      selectedString = group.id;
      positionOffset = 0;
      void renderOccurrences(true).catch(statusError);
    });
    add(row,"td",group.kind === "URL" ? (group.dynamic ? "경로 템플릿" : "URL·경로") : "일반 문자열");
    add(row,"td",formatLocation(group.positions[0]) + (group.count > 1 ? " · 외 " + (group.count - 1) + "곳" : ""));
  }
  if (!data.items.length) {
    const empty = add(add(el("string-list"),"tr"),"td","조건에 맞는 문자열이 없습니다.");
    empty.colSpan = 3;
  }
}

async function renderOccurrences(reset) {
  const sid = sessionId;
  const generation = ++positionGeneration;
  const data = await load(sessionURL(sid) + "/strings", {
    ...stringFilters(),offset:positionOffset,selected:selectedString,
  });
  if (!isActive(sid,generation,positionGeneration) || !data.items.length) return;
  if (reset) el("occurrence-list").replaceChildren();
  for (const item of data.items[0].positions) renderPosition(el("occurrence-list"),item,"문자열 위치");
  el("occurrences").hidden = false;
  el("occurrences-more").hidden = positionOffset + pageSize >= data.total;
}

function setView(view) {
  currentView = view;
  for (const node of el("views").querySelectorAll("[data-view]")) {
    node.setAttribute("aria-pressed", String(node.dataset.view === view));
    el(node.dataset.view).hidden = node.dataset.view !== view;
  }
  closePreview();
  if (view === "strings" && sessionId) void renderStrings().catch(statusError);
}

function changeSession(id) {
  sessionId = id;
  siteId = "";
  reviewContext = null;
  mapRevision = -1;
  routeId = "";
  recordId = "";
  latestDetail = null;
  evidenceOpen = false;
  closePreview();
  resetStrings();
  el("workspace").hidden = true;
  if (savedView() && currentView !== "routes") setView("routes");
  for (const view of ["strings","analysis"]) el("views").querySelector('[data-view="' + view + '"]').hidden = savedView();
}

async function refresh() {
  if (refreshRunning) return;
  refreshRunning = true;
  try {
    const [live, sites] = await Promise.all([load(api),load(savedApi)]);
    const sessions = [...live, ...sites.map(site => ({
      id:"saved:" + site.id, site:site.id, origin:site.origin, state:"saved", revision:site.revision,
    }))];
    const selection = sessions.find(session => session.id === sessionId) || sessions[0];
    if (sessionId !== (selection?.id || "")) changeSession(selection?.id || "");
    siteId = selection?.site || "";
    updateOptions("sessions",sessions.map(s => [s.id,s.origin + " · " + labels[s.state]]),sessionId);
    el("sessions").disabled = !sessions.length;
    el("empty").hidden = Boolean(selection);
    el("status").textContent = selection
      ? labels[selection.state] + (savedView() ? " · 경로와 검토 근거" : " · 수집 " + selection.record_count + "건")
        + (selection.omitted ? " · 누락 " + selection.omitted + "건" : "")
        + (selection.archive_error ? " · JS 근거 저장 실패" : "")
      : "";
    if (!selection || selection.revision === mapRevision) return;
    const sid = sessionId;
    const data = await load((savedView(sid) ? savedApi + "/" + siteId : sessionURL(sid)) + "/map");
    if (sessionId !== sid) return;
    sessionData = data;
    mapRevision = selection.revision;
    el("workspace").hidden = false;
    const assetSelect = el("string-asset").value;
    const assets = data.assets.filter(asset => asset.status === "OK");
    updateOptions("string-asset",[["","모든 파일"],...assets.map(asset => [asset.id,filename(asset.url)])],
      assets.some(asset => asset.id === assetSelect) ? assetSelect : "");
    renderTree();
    renderAnalysis();
    if (currentView === "strings") await renderStrings();
    else if (currentView === "routes") await renderDetail();
  } catch (error) {
    statusError(error);
  } finally {
    refreshRunning = false;
  }
}

el("sessions").addEventListener("change", () => {
  changeSession(el("sessions").value);
  void refresh();
});
el("route-query").addEventListener("input",renderTree);
el("requests").addEventListener("change", () => {
  recordId = el("requests").value;
  void renderDetail().catch(statusError);
});
el("find-js").addEventListener("click", () => {
  evidenceOpen = true;
  void renderDetail().catch(statusError);
});
el("route-review").addEventListener("submit",event => void saveReview(event));
el("review-note").addEventListener("input",editReview);
el("review-state").addEventListener("change",editReview);
el("source-close").addEventListener("click", closePreview);
el("views").querySelectorAll("[data-view]").forEach(entry =>
  entry.addEventListener("click", () => setView(entry.dataset.view)));
el("string-query").addEventListener("input", () => {
  clearTimeout(stringTimer);
  resetStrings();
  stringTimer = setTimeout(() => void renderStrings().catch(statusError),120);
});
for (const id of ["string-kind","string-asset"]) el(id).addEventListener("change", () => {
  resetStrings();
  void renderStrings().catch(statusError);
});
for (const [id, delta] of [["strings-prev",-pageSize],["strings-next",pageSize]]) {
  el(id).addEventListener("click", () => {
    stringOffset = Math.max(0,stringOffset + delta);
    void renderStrings().catch(statusError);
  });
}
el("occurrences-more").addEventListener("click", () => {
  positionOffset += pageSize;
  void renderOccurrences(false).catch(statusError);
});
void refresh();
setInterval(refresh,2000);
