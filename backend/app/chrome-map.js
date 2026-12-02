"use strict";

const el = id => document.getElementById(id);
const api = "/api/v1/chrome/sessions";
const savedApi = "/api/v1/chrome/sites";
const projectsApi = "/api/v1/chrome/projects";
const settingsApi = "/api/v1/chrome/settings";
const viewButtons = document.querySelectorAll("#views [data-view],#capture-list-open");
const pageSize = 80;
const collator = new Intl.Collator("ko", {numeric:true});
const labels = {
  active:"캡처 중", paused:"일시 중지", user:"캡처 종료", detached:"Chrome 연결 해제",
  outside_scope:"다른 출처로 이동해 종료", error:"캡처 연결 오류",
  HTTP:"HTTP 관찰", CALL:"JS 호출식", STRING:"문자열 참조",
  COMMENT:"주석", NAVIGATION:"화면 이동", DYNAMIC:"동적 주소 미해결",
  EXACT:"전체 경로 일치", TEMPLATE:"템플릿 일치",
  CALL_METHOD_UNKNOWN:"코드상 호출식 · Method 미확인",
  PENDING:"분석 대기", INCOMPLETE:"분석 완료 전 캡처 종료",
  RUNTIME:"실제 요청 시작 위치 · Chrome",
  OK:"분석 완료", PARSE_ERROR:"파싱 실패", ANALYZER_ERROR:"분석기 오류",
  available:"본문 확보", none:"본문 없음",
  unavailable:"본문 미수집", truncated:"본문 일부만 확보", binary:"바이너리 본문",
  interrupted:"캡처 종료로 본문 미완료",
  CAPTURED_MAP:"원본 위치 있음", NO_MAP:"소스맵 참조 없음", MAP_UNAVAILABLE:"소스맵 미확보",
  MAP_AMBIGUOUS:"소스맵 버전 불명확", MAP_INVALID:"소스맵 해석 실패",
  HARDCODED_CREDENTIAL:"하드코딩된 인증정보 후보", PRIVATE_KEY_HEADER:"개인 키 헤더 후보",
};

let siteId = "";
let siteOrigin = "";
let stringIndexRevision = "";
let projectGeneration = 0;
let projectId = new URLSearchParams(location.search).get("project") || localStorage.getItem("chrome-map-project") || "legacy";
let currentView = "routes";
let routeGraph;
let graphStorageKey = "";
let graphSignature = "";
let graphLayoutData;
let graphTraceActive = false;
let graphLayoutContext = null;
let graphNarrowed = false;
let graphDirection = "horizontal";
let fullGraphDirection = "horizontal";
let movedGraphNodes = new Map();
let graphFullscreenFallback = false;
const graphDetailStorageKey = "chrome-map-graph-detail";
const graphDetailMargin = 12;
let graphDetailPlacement = readGraphDetailPlacement();
let mapRevision = -1;
let archiveRevision = null;
let sessionData = {routes:[],jsRoutes:[],assets:[],scripts:[],sensitive:[]};
let routeSource = "http";
let hiddenRoutes = new Set();
let routeId = "";
let recordId = "";
let jsPath = "";
let jsRecord = "";
let jsFocus = null;
let prettyPrint = false;
const PREVIEW_CHAR_LIMIT = 200_000;
const fullCopyTexts = new WeakMap();
let forceFullSource = false;
let jsGeneration = 0;
let jsLoaded = null;
let jsEvidenceSignature = "";
let detailGeneration = 0;
let latestDetail = null;
let evidenceSignature = "";
let captureList = {sessions:[], session:null, chosen:"", revision:null, pending:null, selected:""};
const captureTime = new Intl.DateTimeFormat("ko", {hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"});
let stringOffset = 0;
let stringAsset = null;
let stringLoading = false;
let stringTotal = null;
let selectedString = "";
let privacyState = {offset:0,query:0,detail:0,busy:false,entities:new Set(),selected:""};
let privacySearchTimer;
let installingBetterleaks = false;
const privacyCoverage = {
  pending:"미분석",complete:"본문 분석",partial:"확보한 일부 본문만 분석",
  text_fallback:"텍스트로 분석",none:"본문 없음",unavailable:"본문 미수집",
  binary:"바이너리 제외",interrupted:"본문 미완료",error:"분석 오류",
};
let positionOffset = 0;
let stringGeneration = 0;
let positionGeneration = 0;
let previewGeneration = 0;
let refreshRunning = false;
let deletingProject = false;
let stringTimer;
let reviewContext = null;
const reviewDrafts = new Map();
const treeModes = new Map();
const closedJsFolders = new Set();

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
  const response = await fetch(path, data === undefined && method !== "DELETE" ? undefined : {
    method, headers:{"Content-Type":"application/json","X-Webmap-Action":method === "POST" ? "sync" : "review"},
    body:JSON.stringify(data),
  });
  if (!response.ok) {
    const failure = await response.json().catch(() => ({}));
    const error = new Error(typeof failure.detail === "string" ? failure.detail : "서버 응답 " + response.status);
    error.status = response.status;
    throw error;
  }
  return response.status === 204 ? null : response.json();
}

function sessionURL(sid) {
  return api + "/" + sid;
}

function siteURL() {
  return savedApi + "/" + siteId;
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

function isActive(site, generation, current) {
  return site === siteId && generation === current;
}

function closePreview() {
  previewGeneration++;
  const preview = el("source-preview");
  preview.hidden = true;
  if (preview.parentElement !== el("workspace")) el("workspace").append(preview);
  el("source-open").onclick = null;
}

async function showPosition(item, anchor) {
  const site = siteId;
  const generation = ++previewGeneration;
  const entry = sessionData.assets.find(asset => asset.url === item.url && asset.status === "OK" &&
    (!item.session || asset.session === item.session));
  const asset = item.asset || entry?.id;
  const sid = item.session || entry?.session;
  const output = el("source-code");
  const open = el("source-open");
  open.disabled = true;
  open.onclick = null;
  el("source-title").textContent = formatLocation(item);
  const header = item.original
    ? "원본 위치 " + item.original.file + ":" + item.original.line + ":" + item.original.column + "\n"
    : "";
  output.textContent = header + "불러오는 중…";
  const preview = el("source-preview");
  const evidence = currentView === "scripts" ? el("js-evidence-panel") : el("evidence-list");
  const inline = anchor && evidence.contains(anchor);
  (inline ? anchor : el("workspace")).append(preview);
  preview.hidden = false;
  preview.scrollIntoView({block:"nearest"});
  if (!asset || !sid) {
    output.textContent = header + "해당 위치의 JS 본문을 확보하지 못했습니다.";
    return;
  }
  try {
    const path = entry?.archived || item.archived ? siteURL() + "/scripts/" + asset : sessionURL(sid) + "/records/" + asset;
    const row = await load(path);
    if (!isActive(site, generation, previewGeneration)) return;
    const text = row.response_body.text;
    const range = sourceFocusRange(text,item);
    if (!range) {
      output.textContent = header + "이 위치의 JS 본문을 확인할 수 없습니다.";
      return;
    }
    const [from,to] = range;
    const start = Math.max(0,from - 120);
    const end = Math.min(text.length,Math.max(from + 160,Math.min(to + 60,from + 360)));
    const snippet = text.slice(start,end) + (end < text.length ? "…" : "");
    renderSourceText(output,header + (start ? "…" : ""),snippet,[from - start,Math.min(to,end) - start],"javascript");
    open.disabled = false;
    open.onclick = () => openJsOccurrence({...item,asset,session:sid,range});
  } catch (error) {
    if (isActive(site, generation, previewGeneration)) output.textContent = header + error.message;
  }
}

function renderPosition(parent, item, title, select = showPosition) {
  const row = add(parent, "div", undefined, "row");
  add(row, "strong", title);
  if (item.target) add(row, "code", item.target);
  button(row, formatLocation(item), () => void select(item,row));
  if (item.function) add(row, "code", item.function);
  if (item.callers?.length) {
    const callers = add(row, "details");
    add(callers, "summary", "호출 지점 (" + item.callers.length + ")");
    for (const call of item.callers) {
      const position = {...item,...call,range:call.range,original:null};
      button(callers, call.function + " · " + formatLocation(position), () => void showPosition(position,row));
    }
  }
  if (item.original) add(row, "span", item.original.file + ":" + item.original.line + ":" + item.original.column);
  if (item.base_unknown) add(row,"span","기본 경로 미확인","tag");
  if (item.evidence?.length) {
    const evidence = add(row,"details");
    add(evidence,"summary","URL 조합 근거");
    const roles = {base:"기본 URL",target:"요청 경로",setup:"Axios 기본 URL 설정",request:"Axios 요청"};
    for (const proof of item.evidence) {
      const position = {...proof,session:item.session,archived:item.archived};
      button(evidence,roles[proof.role] + " · " + formatLocation(position),() => void select(position,row));
    }
  }
  return row;
}

function selectedRoute() {
  const graph = currentView === "graph";
  return visibleRoutes().find(route => route.id === routeId &&
    (!graph || matchesRoute(route,searchQuery("graph-query"))));
}

function pickRoute(id) {
  const changed = routeId !== id;
  routeId = id;
  graphTraceActive = true;
  if (changed) {
    recordId = "";
    el("route-action-status").textContent = "";
    const route = selectedRoute();
    setRouteDetailTab(route && !isObservedRoute(route) ? "js" : "http");
    clearEvidence();
  }
  if (currentView === "graph") setGraphDetail(true);
  updateSelection();
  void renderDetail().catch(statusError);
}

function updateSelection() {
  el("route-panel").querySelectorAll("[data-route]").forEach(node =>
    node.setAttribute("aria-current", String(node.dataset.route === routeId)));
  if (currentView === "graph") updateGraphTrace();
}

function updateGraphTrace() {
  if (!routeGraph) return;
  const selected = graphTraceActive
    ? routeGraph.nodes("[routeId]").filter(node => node.data("routeId") === routeId)
    : routeGraph.collection();
  const trace = selected.predecessors("edge");
  const previous = routeGraph.edges(".graph-trace");
  routeGraph.batch(() => {
    routeGraph.nodes(":selected").not(selected).unselect();
    selected.select();
    previous.not(trace).removeClass("graph-trace");
    trace.not(previous).addClass("graph-trace");
  });
}

function clearGraphTrace() {
  graphTraceActive = false;
  updateGraphTrace();
}

function isObservedRoute(route) {
  return route.sources.includes("HTTP");
}

function isCallRoute(route) {
  return route.sources.includes("CALL") || route.sources.includes("TEMPLATE");
}

function routesForSource(source) {
  if (source === "js") return sessionData.jsRoutes;
  if (source === "js-calls") return sessionData.jsRoutes.filter(isCallRoute);
  const http = sessionData.routes.filter(isObservedRoute);
  return source === "all" ? [...http,...sessionData.jsRoutes] : http;
}

function hiddenRoutesKey() {
  return "chrome-map-hidden-routes:" + projectId + ":" + siteId;
}

function routeVisibilityKey(route) {
  return route.saved_id || JSON.stringify([route.method,route.path]);
}

function isHiddenRoute(route) {
  return hiddenRoutes.has(routeVisibilityKey(route));
}

function showingHiddenRoutes() {
  return currentView === "routes" && el("tree-show-hidden").checked;
}

function visibleRoutes() {
  const hidden = showingHiddenRoutes();
  return routesForSource(hidden ? "all" : routeSource).filter(route => isHiddenRoute(route) === hidden);
}

function routeSourceStorageKey() {
  return "chrome-map-js-references:" + projectId + ":" + siteId;
}

function setRouteSource(source) {
  routeSource = source;
  el("tree-route-source").value = el("graph-route-source").value = source;
}

function searchQuery(id) {
  return el(id).value.trim().toLocaleLowerCase();
}

function matchesRoute(route, query) {
  return !query || ((route.method || "미확인") + " " + route.path).toLocaleLowerCase().includes(query);
}

function treeRoutes() {
  const query = searchQuery("route-query");
  return visibleRoutes().filter(route => matchesRoute(route,query));
}

function routeListStatus(text) {
  const feedback = el("route-list-status");
  feedback.textContent = text;
  feedback.hidden = !text;
}

function endpointURL(route) {
  return new URL(siteOrigin).origin + route.path;
}

async function copyRouteURL() {
  const route = selectedRoute();
  if (!route) return;
  const site = siteId;
  const generation = detailGeneration;
  const record = route.records.find(item => item.id === recordId);
  const feedback = el("route-action-status");
  feedback.textContent = "";
  try {
    await navigator.clipboard.writeText(record?.url || endpointURL(route));
    if (isActive(site,generation,detailGeneration)) feedback.textContent = "URL을 복사했습니다.";
  } catch {
    if (isActive(site,generation,detailGeneration)) feedback.textContent = "URL을 복사하지 못했습니다.";
  }
}

function exportTreeRoutes() {
  if (showingHiddenRoutes()) return;
  const routes = treeRoutes();
  if (!routes.length) return;
  routes.sort((a,b) => collator.compare(a.path,b.path) || collator.compare(a.method || "",b.method || ""));
  const rows = [["메서드","URL","근거"], ...routes.map(route => [
    route.method || "", endpointURL(route), route.sources.map(source => labels[source] || source).join(" · "),
  ])];
  const csv = rows.map(row => row.map(value => '"' + value.replaceAll('"','""') + '"').join(",")).join("\r\n");
  const url = URL.createObjectURL(new Blob(["\uFEFF",csv,"\r\n"],{type:"text/csv;charset=utf-8"}));
  const download = document.createElement("a");
  download.href = url;
  download.download = "webmap-" + new URL(siteOrigin).hostname.replace(/[^a-zA-Z0-9.-]/g,"-") + "-routes.csv";
  download.hidden = true;
  document.body.append(download);
  download.click();
  download.remove();
  setTimeout(() => URL.revokeObjectURL(url),1000);
  routeListStatus(routes.length + "개 경로를 내보냈습니다.");
}

function toggleRouteHidden() {
  const route = selectedRoute();
  if (!route || !siteId) return;
  const restoring = isHiddenRoute(route);
  const key = routeVisibilityKey(route);
  const updated = new Set(hiddenRoutes);
  if (restoring) updated.delete(key);
  else updated.add(key);
  try {
    localStorage.setItem(hiddenRoutesKey(),JSON.stringify([...updated]));
  } catch {
    routeListStatus("숨긴 경로 설정을 저장하지 못했습니다.");
    return;
  }
  hiddenRoutes = updated;
  routeId = recordId = "";
  clearEvidence();
  renderTree();
  void renderDetail().catch(statusError);
  routeListStatus(restoring ? "경로를 복원했습니다." : "경로를 숨겼습니다.");
}

function routeButton(parent, route, css) {
  const node = button(parent,undefined,() => pickRoute(route.id),css);
  node.dataset.route = route.id;
  const badge = add(node,"span",route.method || "?","method-badge");
  badge.dataset.method = route.method || "unknown";
  if (!route.method) {
    badge.title = "메서드 미확인";
    badge.setAttribute("aria-label",badge.title);
  }
  node.append(" " + route.path);
  if (isObservedRoute(route)) return;
  node.dataset.jsOnly = "";
  for (const source of route.sources) {
    if (source === "STRING") {
      const dot = add(node,"span",undefined,"source-dot");
      dot.title = labels.STRING;
      dot.setAttribute("role","img");
      dot.setAttribute("aria-label",labels.STRING);
    } else {
      add(node,"span",labels[source],"tag");
    }
  }
}

function treeMode() {
  if (!treeModes.has(siteId)) treeModes.set(siteId,{open:true,overrides:new Map()});
  return treeModes.get(siteId);
}

function setBranches(open) {
  const state = treeMode();
  state.open = open;
  state.overrides.clear();
  renderTree();
}

function sortedChildren(branch) {
  return [
    ...branch.routes.map(route => ({name:route.path.split("/").at(-1),route})),
    ...Array.from(branch.branches, ([name,child]) => ({name,child})),
  ].sort((a,b) => collator.compare(a.name,b.name) || collator.compare(a.route?.method || "",b.route?.method || ""));
}

function routeHierarchy(routes) {
  const root = {branches:new Map(),routes:[]};
  for (const route of routes) {
    const parts = route.path.split("/").slice(1,25);
    let branch = root;
    for (const part of parts.slice(0,-1)) {
      if (!branch.branches.has(part)) branch.branches.set(part,{branches:new Map(),routes:[]});
      branch = branch.branches.get(part);
    }
    branch.routes.push(route);
  }
  return root;
}

function graphData(routes) {
  const nodes = [], edges = [];
  const root = routeHierarchy(routes);
  function writeGraph(branch, id, label, parts) {
    const level = parts.length;
    nodes.push({id,label,level,kind:"group",filterPath:parts.length ? "/" + parts.join("/") : ""});
    for (const item of sortedChildren(branch)) {
      const target = JSON.stringify(item.child ? ["group",...parts,item.name] : ["route",item.route.path,item.route.method]);
      edges.push({id:JSON.stringify(["edge",id,target]),source:id,target});
      if (item.child) {
        writeGraph(item.child,target,"/" + item.name,[...parts,item.name]);
      } else {
        const route = item.route;
        nodes.push({id:target,label:(route.method || "?") + " " + route.path,caption:route.path,method:route.method || "?",level:level + 1,
          kind:isObservedRoute(route) ? "http" : "js",routeId:route.id});
      }
    }
  }
  if (routes.length) writeGraph(root,"site",siteOrigin,[]);
  return {nodes,edges};
}

const graphBadges = new Map();
function graphBadge(method) {
  if (!graphBadges.has(method)) {
    const probe = document.createElement("span");
    probe.className = "method-badge";
    probe.dataset.method = method === "?" ? "unknown" : method;
    probe.hidden = true;
    document.body.append(probe);
    const style = getComputedStyle(probe);
    const canvas = document.createElement("canvas");
    canvas.width = 100;
    canvas.height = 40;
    const ctx = canvas.getContext("2d");
    ctx.scale(2,2);
    ctx.fillStyle = style.backgroundColor;
    ctx.strokeStyle = style.color;
    ctx.beginPath();
    ctx.roundRect(.5,.5,49,19,4);
    ctx.fill();
    if (method === "?") ctx.setLineDash([2,2]);
    ctx.stroke();
    ctx.fillStyle = style.color;
    ctx.font = "bold 12px monospace";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(method,25,10,43);
    probe.remove();
    graphBadges.set(method,canvas.toDataURL());
  }
  return graphBadges.get(method);
}

const graphStyles = [
  {selector:"node",style:{label:"data(label)",width:192,height:38,shape:"round-rectangle",
    "background-color":"#eaf6ef","border-color":"#468168","border-width":1,color:"#1b272e",
    "text-valign":"center","text-halign":"center","text-wrap":"ellipsis","text-max-width":178,"font-size":13}},
  {selector:'node[kind="group"]',style:{"background-color":"#e9f0fa","border-color":"#6784ac"}},
  {selector:'node[kind="js"]',style:{"background-color":"#fff1d1","border-color":"#a76608","border-style":"dashed"}},
  {selector:"node[routeId]",style:{label:"data(caption)","text-margin-x":28,"text-max-width":122,
    "background-image":node => graphBadge(node.data("method")),"background-width":50,"background-height":20,
    "background-position-x":6,"background-position-y":"50%"}},
  {selector:"node:selected",style:{"border-color":"#116d54","border-width":3}},
  {selector:"edge",style:{width:1.25,"line-color":"#aebebc","curve-style":"round-taxi",
    "taxi-direction":"horizontal","taxi-radius":7}},
  {selector:"edge.graph-vertical",style:{"taxi-direction":"vertical"}},
  {selector:"edge.graph-trace",style:{width:2.8,"line-color":"#116d54","target-arrow-color":"#116d54",
    "target-arrow-shape":"triangle","arrow-scale":0.85}},
];

function loadGraphPositions(key) {
  try {
    const saved = JSON.parse(localStorage.getItem(key) || "[]");
    return new Map(saved.filter(([id,position]) => typeof id === "string" &&
      Number.isFinite(position?.x) && Number.isFinite(position?.y)));
  } catch {
    return new Map();
  }
}

function fitGraph() {
  if (!routeGraph?.nodes().length) return;
  routeGraph.resize();
  routeGraph.fit(32);
  if (routeGraph.zoom() > 1.25) {
    routeGraph.zoom(1.25);
    routeGraph.center();
  }
}

function graphPositionsKey() {
  return graphDirection === "vertical" ? graphStorageKey + ":vertical" : graphStorageKey;
}

function updateGraphDirection() {
  const vertical = graphDirection === "vertical";
  el("graph-sort-horizontal").setAttribute("aria-pressed",String(!vertical));
  el("graph-sort-vertical").setAttribute("aria-pressed",String(vertical));
  routeGraph.edges().toggleClass("graph-vertical",vertical);
}

function sortGraph(direction) {
  if (!routeGraph?.nodes().length) return;
  graphDirection = direction;
  if (!graphNarrowed) {
    fullGraphDirection = direction;
    localStorage.setItem(graphStorageKey + ":direction",direction);
    movedGraphNodes.clear();
    localStorage.removeItem(graphPositionsKey());
  }
  const positions = sitemapGraphPositions(graphLayoutData,direction);
  routeGraph.batch(() => {
    routeGraph.nodes().positions(node => positions.get(node.id()));
    updateGraphDirection();
  });
  fitGraph();
}

function sitemapGraphPositions({nodes,edges}, direction = "horizontal") {
  const vertical = direction === "vertical";
  const children = new Map(nodes.map(node => [node.id,[]]));
  const parents = new Set();
  for (const {source,target} of edges) {
    children.get(source).push(target);
    parents.add(target);
  }
  const siblings = new Map();
  const spacing = vertical ? 224 : 64;
  let leaf = 0;
  function place(id) {
    const branches = children.get(id).map(place);
    const offset = branches.length ? (branches[0] + branches.at(-1)) / 2 : leaf++ * spacing;
    siblings.set(id,offset);
    return offset;
  }
  for (const {id} of nodes) if (!parents.has(id)) place(id);

  return new Map(nodes.map(({id,level}) => [id,vertical ? {x:siblings.get(id),y:level * 96} : {x:level * 240,y:siblings.get(id)}]));
}

function renderGraph() {
  const query = searchQuery("graph-query");
  const jsOnly = routeSource === "js" || routeSource === "js-calls";
  const routes = visibleRoutes().filter(route => matchesRoute(route,query));
  const hasRoutes = routes.length > 0;
  const ready = typeof cytoscape === "function";
  el("graph-message").textContent = ready ? (jsOnly && !query ?
    (routeSource === "js-calls" ? "JS 호출식에서만 발견한 경로가 없습니다." : "JS에서만 발견한 경로가 없습니다.") :
    "표시할 경로가 없습니다.") :
    "그래프 라이브러리를 불러올 수 없습니다. npm --prefix backend ci 실행 후 다시 열어 주세요.";
  el("graph-message").hidden = ready && hasRoutes;
  el("graph-legend").hidden = routeSource === "http";
  for (const id of ["graph-zoom-in","graph-zoom-out","graph-fit","graph-sort-horizontal","graph-sort-vertical"]) el(id).disabled = !ready || !hasRoutes;
  if (!ready) return;
  const key = "chrome-map-graph-layout:" + projectId + ":" + siteId;
  if (key !== graphStorageKey) {
    routeGraph?.destroy();
    routeGraph = cytoscape({container:el("route-graph"),style:graphStyles,selectionType:"single",
      layout:{name:"preset",fit:false},minZoom:.005,maxZoom:2.5,boxSelectionEnabled:false});
    graphStorageKey = key;
    graphSignature = "";
    graphLayoutContext = null;
    fullGraphDirection = localStorage.getItem(key + ":direction") === "vertical" ? "vertical" : "horizontal";
    graphDirection = fullGraphDirection;
    movedGraphNodes = loadGraphPositions(graphPositionsKey());
    routeGraph.on("tap","node[routeId]",event => pickRoute(event.target.data("routeId")));
    routeGraph.on("tap",'node[kind="group"]',event => {
      const input = el("graph-query");
      input.value = event.target.data("filterPath");
      input.dispatchEvent(new Event("input",{bubbles:true}));
    });
    routeGraph.on("tap",event => {
      if (event.target !== routeGraph) return;
      clearGraphTrace();
      if (!el("route-inspector").hidden) setGraphDetail(false);
    });
    routeGraph.on("dragfree","node",event => {
      if (graphNarrowed) return;
      const {x,y} = event.target.position();
      movedGraphNodes.set(event.target.id(),{x,y});
      localStorage.setItem(graphPositionsKey(),JSON.stringify([...movedGraphNodes]));
    });
  }

  const data = graphData(routes);
  const signature = JSON.stringify(data);
  const context = JSON.stringify([query,routeSource]);
  const reflow = context !== graphLayoutContext || (jsOnly && signature !== graphSignature);
  if (!reflow && signature === graphSignature) return;
  const narrowed = Boolean(query) || jsOnly;
  if (graphNarrowed && !narrowed) {
    graphDirection = fullGraphDirection;
    movedGraphNodes = loadGraphPositions(graphPositionsKey());
  }
  graphNarrowed = narrowed;
  graphLayoutContext = context;
  graphSignature = signature;
  graphLayoutData = data;
  const graphPositions = sitemapGraphPositions(data,graphDirection);
  const downward = graphDirection === "vertical";
  const wasEmpty = !routeGraph.nodes().length;
  const ids = new Set([...data.nodes,...data.edges].map(item => item.id));
  routeGraph.batch(() => {
    routeGraph.remove(routeGraph.elements().filter(element => !ids.has(element.id())));
    const kept = reflow ? [] : routeGraph.nodes().map(node => node.position());
    const pins = graphNarrowed ? new Map() : movedGraphNodes;
    const occupied = kept.concat(data.nodes.map(node => pins.get(node.id)).filter(Boolean));
    const checkOverlap = occupied.length > 0;
    for (const node of data.nodes) {
      const existing = routeGraph.getElementById(node.id);
      if (existing.length) existing.data(node);
      if (existing.length && !reflow) continue;
      const pinned = pins.get(node.id);
      const position = {...(pinned || graphPositions.get(node.id))};
      if (!pinned && checkOverlap) {
        while (occupied.some(other => Math.abs(other.x - position.x) < 192 && Math.abs(other.y - position.y) < 40)) {
          if (downward) position.x += 224;
          else position.y += 64;
        }
      }
      occupied.push(position);
      if (existing.length) existing.position(position);
      else routeGraph.add({group:"nodes",data:node,position,selectable:Boolean(node.routeId)});
    }
    for (const edge of data.edges) {
      if (!routeGraph.getElementById(edge.id).length) routeGraph.add({group:"edges",data:edge,selectable:false});
    }
    updateGraphDirection();
  });
  updateSelection();
  if (wasEmpty || reflow) fitGraph();
}

function readGraphDetailPlacement() {
  try {
    const saved = JSON.parse(localStorage.getItem(graphDetailStorageKey));
    if (saved && [saved.x,saved.y,saved.width,saved.height].every(Number.isFinite)) return saved;
  } catch {}
  return null;
}

function graphDetailLimits() {
  const right = Math.max(graphDetailMargin + 1,document.documentElement.clientWidth - graphDetailMargin);
  const bottom = Math.max(graphDetailMargin + 1,innerHeight - graphDetailMargin);
  return {right,bottom,width:right - graphDetailMargin,height:bottom - graphDetailMargin};
}

function fitGraphDetail(placement) {
  const limits = graphDetailLimits();
  const defaultWidth = Math.max(592,Math.min(840,limits.width * .66));
  const width = Math.min(limits.width,Math.max(280,placement?.width ?? defaultWidth));
  const height = Math.min(limits.height,Math.max(200,placement?.height ?? Math.min(580,limits.height * .88)));
  const preferredTop = Math.max(graphDetailMargin,el("graph").getBoundingClientRect().top + 8);
  return {width,height,
    x:Math.max(graphDetailMargin,Math.min(limits.right - width,placement?.x ?? limits.right - width)),
    y:Math.max(graphDetailMargin,Math.min(limits.bottom - height,placement?.y ?? preferredTop))};
}

function positionGraphDetail() {
  const panel = el("route-inspector");
  if (currentView !== "graph" || panel.hidden) return;
  for (const [name,value] of Object.entries(fitGraphDetail(graphDetailPlacement))) {
    panel.style.setProperty("--inspector-" + name,value + "px");
  }
}

function setGraphDetail(open, minimized = false) {
  const graph = el("route-inspector").parentElement === el("graph");
  el("route-inspector").hidden = graph && !open;
  el("graph-detail-close").hidden = !graph;
  el("graph-detail-minimize").hidden = !graph;
  el("graph-detail-width").hidden = !graph;
  el("graph-detail-resize").hidden = !graph;
  const restore = el("graph-detail-restore");
  restore.hidden = !graph || !minimized;
  if (minimized) restore.textContent = "상세 열기 · " + el("route-title").textContent;
  const header = el("graph-detail-header");
  if (graph) {
    header.tabIndex = 0;
    header.title = "드래그 또는 방향키로 상세창 이동";
  } else {
    header.removeAttribute("tabindex");
    header.removeAttribute("title");
  }
  positionGraphDetail();
}

function changeGraphDetail(start, dx, dy, action) {
  if (action === "width") {
    const right = start.x + start.width;
    const x = Math.max(graphDetailMargin,Math.min(right - 280,start.x + dx));
    graphDetailPlacement = {...start,x,width:right - x};
  } else if (action === "resize") {
    const {right,bottom} = graphDetailLimits();
    graphDetailPlacement = {...start,width:Math.min(right - start.x,Math.max(280,start.width + dx)),
      height:Math.min(bottom - start.y,Math.max(200,start.height + dy))};
  } else {
    graphDetailPlacement = fitGraphDetail({...start,x:start.x + dx,y:start.y + dy});
  }
  positionGraphDetail();
}

function saveGraphDetail() {
  localStorage.setItem(graphDetailStorageKey,JSON.stringify(graphDetailPlacement));
}

function graphDetailHandle(id, action) {
  const handle = el(id);
  let gesture;
  handle.addEventListener("pointerdown",event => {
    if (currentView !== "graph" || !event.isPrimary || event.button !== 0 ||
        action === "move" && event.target.closest("button")) return;
    event.preventDefault();
    handle.focus({preventScroll:true});
    gesture = {id:event.pointerId,x:event.clientX,y:event.clientY,start:fitGraphDetail(graphDetailPlacement),moved:false};
    handle.setPointerCapture(event.pointerId);
  });
  handle.addEventListener("pointermove",event => {
    if (!gesture || gesture.id !== event.pointerId) return;
    const dx = event.clientX - gesture.x;
    const dy = action === "width" ? 0 : event.clientY - gesture.y;
    if (dx === 0 && dy === 0 && !gesture.moved) return;
    gesture.moved = true;
    changeGraphDetail(gesture.start,dx,dy,action);
  });
  handle.addEventListener("lostpointercapture",event => {
    if (!gesture || gesture.id !== event.pointerId) return;
    if (gesture.moved) saveGraphDetail();
    gesture = null;
  });
  handle.addEventListener("keydown",event => {
    if (currentView !== "graph" || event.target !== handle) return;
    const steps = {ArrowLeft:[-16,0],ArrowRight:[16,0],ArrowUp:[0,-16],ArrowDown:[0,16]};
    const step = steps[event.key];
    if (!step || action === "width" && step[1] !== 0) return;
    event.preventDefault();
    changeGraphDetail(fitGraphDetail(graphDetailPlacement),...step,action);
    saveGraphDetail();
  });
}

function syncGraphFullscreen() {
  const workspace = el("workspace");
  const active = document.fullscreenElement === workspace || graphFullscreenFallback;
  workspace.classList.toggle("graph-fullscreen-fallback",graphFullscreenFallback);
  document.body.classList.toggle("graph-fullscreen-fallback",graphFullscreenFallback);
  el("graph-fullscreen").textContent = active ? "전체화면 닫기" : "전체화면";
  el("graph-fullscreen").setAttribute("aria-pressed",String(active));
  requestAnimationFrame(positionGraphDetail);
}

async function leaveGraphFullscreen() {
  graphFullscreenFallback = false;
  if (document.fullscreenElement === el("workspace")) await document.exitFullscreen();
  syncGraphFullscreen();
}

async function toggleGraphFullscreen() {
  const workspace = el("workspace");
  if (document.fullscreenElement === workspace || graphFullscreenFallback) {
    await leaveGraphFullscreen();
    return;
  }
  if (workspace.requestFullscreen) {
    try {
      await workspace.requestFullscreen();
      return;
    } catch {}
  }
  graphFullscreenFallback = true;
  syncGraphFullscreen();
}

function renderTree() {
  const query = searchQuery("route-query");
  const routes = treeRoutes();
  const hidden = showingHiddenRoutes();
  el("route-count").textContent = routes.length + "개";
  el("tree-route-source").disabled = hidden;
  el("route-export").disabled = !routes.length || hidden;
  const output = document.createDocumentFragment();
  const mode = treeMode();
  function writeTree(parent, branch, prefix = "") {
    const list = add(parent, "ul");
    for (const {name,route,child} of sortedChildren(branch)) {
      const line = add(list, "li");
      if (child) {
        const path = prefix + "/" + name;
        let open = mode.overrides.get(path) ?? mode.open;
        const branchButton = button(line,"",() => {
          open = !open;
          mode.overrides.set(path,open);
          updateBranch();
        },"segment");
        branchButton.dataset.branch = path;
        const contents = add(line,"div");
        function updateBranch() {
          branchButton.textContent = (open ? "▾ /" : "▸ /") + name;
          branchButton.setAttribute("aria-expanded",String(open));
          contents.hidden = !open;
        }
        writeTree(contents, child, path);
        updateBranch();
      } else {
        routeButton(line,route,"path-button");
      }
    }
  }
  if (routes.length) writeTree(output,routeHierarchy(routes));
  else add(output, "p", query ? "검색 결과가 없습니다." : hidden ? "숨긴 경로가 없습니다." : routeSource === "js-calls" ?
    "JS 호출식에서만 발견한 경로가 없습니다." : routeSource === "js" ?
    "JS에서만 발견한 경로가 없습니다." : "관찰한 요청이나 경로가 아직 없습니다.");
  el("route-tree").replaceChildren(output);
  updateSelection();
}

function renderRouteView() {
  if (currentView === "graph") renderGraph();
  if (currentView === "routes") renderTree();
}

function updateOptions(id, options, selected) {
  const old = el(id);
  if (old.value === selected && old.options.length === options.length &&
      options.every(([value,label], index) => old.options[index].value === value && old.options[index].text === label)) return;
  old.replaceChildren(...options.map(([value,label]) => new Option(label, value)));
  old.value = selected;
}

function messageHeaders(headers, excluded) {
  const result = [];
  for (const [name,value] of Object.entries(headers)) {
    if (!/^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/.test(name) || excluded.includes(name.toLowerCase())) continue;
    for (const line of value.split(/\r\n|\r|\n/)) {
      if (!/[\x00-\x08\x0a-\x1f\x7f]/.test(line)) result.push(name + ": " + line);
    }
  }
  return result;
}

function rawMessage(first, headers, text) {
  return [first, ...headers, "", text].join("\r\n");
}

function mountExchange(host, prefix) {
  const content = el("exchange-template").content.cloneNode(true);
  for (const part of content.querySelectorAll("[data-part]")) part.id = prefix + part.dataset.part;
  host.append(content);
  for (const side of ["request","response"]) {
    el(prefix + side + "-copy").addEventListener("click",() => void copyExchange(prefix,side));
  }
}

function loadExchange(prefix) {
  for (const side of ["request","response"]) {
    el(prefix + side + "-raw").textContent = "";
    el(prefix + side + "-meta").textContent = "불러오는 중";
    el(prefix + side + "-copy").disabled = true;
  }
  el(prefix + "copy-status").textContent = "";
}

function observedBodyState(body) {
  return body.state === "available" && body.text == null ? "unavailable" : body.state;
}

function formatJsonBody(text) {
  const trimmed = text.trim();
  if (!trimmed || (trimmed[0] !== "{" && trimmed[0] !== "[")) return null;
  try {
    return JSON.stringify(JSON.parse(trimmed), null, 2);
  } catch {
    return null;
  }
}

function formatFormBody(text) {
  if (!text || text.includes("\n") || !text.includes("=")) return null;
  return text.split("&").join("&\n");
}

function formatMarkupBody(text) {
  const trimmed = text.trim();
  if (!trimmed.startsWith("<") || !trimmed.endsWith(">")) return null;
  const tokens = trimmed.replace(/>\s+</g, "><").split(/(<[^>]+>)/g).filter(Boolean);
  const voidTags = /^(?:area|base|br|col|embed|hr|img|input|link|meta|param|source|track|wbr)$/i;
  const out = [];
  let depth = 0;
  for (let i = 0; i < tokens.length; i++) {
    const token = tokens[i];
    if (token.startsWith("</")) {
      depth = Math.max(0, depth - 1);
      out.push("  ".repeat(depth) + token);
    } else if (token.startsWith("<!") || token.startsWith("<?")) {
      out.push("  ".repeat(depth) + token);
    } else if (token.startsWith("<")) {
      const nameMatch = token.match(/^<([A-Za-z0-9:-]+)/);
      const tag = nameMatch ? nameMatch[1] : "";
      const selfClose = token.endsWith("/>") || voidTags.test(tag);
      const next = tokens[i + 1];
      const close = tokens[i + 2];
      if (!selfClose && next && !next.startsWith("<") && close === `</${tag}>` && next.length <= 120) {
        out.push("  ".repeat(depth) + token + next + close);
        i += 2;
      } else {
        out.push("  ".repeat(depth) + token);
        if (!selfClose) depth++;
      }
    } else {
      out.push("  ".repeat(depth) + token.trim());
    }
  }
  return out.join("\n");
}

function formatJavaScriptBody(text) {
  const limit = 1_500_000;
  const src = text.length > limit ? text.slice(0, limit) : text;
  const rest = text.length > limit ? "\n" + text.slice(limit) : "";
  const out = [];
  let depth = 0;
  let paren = 0;
  let lineStart = true;
  let lastSig = "";
  const pushIndent = () => {
    if (lineStart) {
      out.push("  ".repeat(depth));
      lineStart = false;
    }
  };
  const newline = () => {
    if (!lineStart) {
      out.push("\n");
      lineStart = true;
    }
  };
  const regexAllowed = () => !lastSig || "([{:;,=!?&|+-*%^~<>".includes(lastSig);
  for (let i = 0; i < src.length; i++) {
    const ch = src[i];
    const next = src[i + 1];
    if (ch === "'" || ch === '"' || ch === "`") {
      pushIndent();
      const quote = ch;
      let j = i + 1;
      while (j < src.length) {
        if (src[j] === "\\") { j += 2; continue; }
        if (src[j] === quote) { j++; break; }
        j++;
      }
      out.push(src.slice(i, j));
      lastSig = quote;
      i = j - 1;
      continue;
    }
    if (ch === "/" && next === "/") {
      pushIndent();
      const end = src.indexOf("\n", i);
      const j = end === -1 ? src.length : end;
      out.push(src.slice(i, j));
      newline();
      i = j;
      continue;
    }
    if (ch === "/" && next === "*") {
      pushIndent();
      const end = src.indexOf("*/", i + 2);
      const j = end === -1 ? src.length : end + 2;
      out.push(src.slice(i, j));
      if (src.slice(i, j).includes("\n")) newline();
      i = j - 1;
      continue;
    }
    if (ch === "/" && regexAllowed()) {
      pushIndent();
      let j = i + 1;
      let inClass = false;
      while (j < src.length) {
        const c = src[j];
        if (c === "\\") { j += 2; continue; }
        if (c === "[") inClass = true;
        else if (c === "]") inClass = false;
        else if (c === "/" && !inClass) { j++; break; }
        else if (c === "\n") break;
        j++;
      }
      while (j < src.length && /[a-z]/i.test(src[j])) j++;
      out.push(src.slice(i, j));
      lastSig = "/";
      i = j - 1;
      continue;
    }
    if (ch === " " || ch === "\t" || ch === "\r") {
      if (!lineStart && out[out.length - 1] !== " ") out.push(" ");
      continue;
    }
    if (ch === "\n") {
      newline();
      continue;
    }
    if (ch === "(") paren++;
    else if (ch === ")" && paren > 0) paren--;
    if (ch === "{") {
      pushIndent();
      if (out.length && out[out.length - 1] !== " " && !lineStart) out.push(" ");
      out.push("{");
      depth++;
      newline();
      lastSig = "{";
      continue;
    }
    if (ch === "}") {
      depth = Math.max(0, depth - 1);
      newline();
      pushIndent();
      out.push("}");
      if (next !== ";" && next !== "," && next !== ")" && next !== ".") newline();
      lastSig = "}";
      continue;
    }
    if (ch === ";" && paren === 0) {
      pushIndent();
      out.push(";");
      newline();
      lastSig = ";";
      continue;
    }
    pushIndent();
    out.push(ch);
    lastSig = ch;
  }
  return out.join("") + rest;
}

function formatPrettyBody(text, contentType = "", isScript = false) {
  if (!prettyPrint || !text) return text;
  const ct = contentType.toLowerCase();
  if (ct.includes("json")) return formatJsonBody(text) ?? text;
  if (ct.includes("x-www-form-urlencoded")) return formatFormBody(text) ?? text;
  if (ct.includes("html") || ct.includes("xml") || ct.includes("svg")) return formatMarkupBody(text) ?? text;
  if (isScript || ct.includes("javascript") || ct.includes("ecmascript")) return formatJavaScriptBody(text);
  return formatJsonBody(text) ?? formatMarkupBody(text) ?? text;
}

function remapRange(rawText, formattedText, range) {
  if (!range || rawText === formattedText) return range;
  if (range[0] < 0 || range[1] <= range[0] || range[1] > rawText.length) return null;
  const snippet = rawText.slice(range[0], range[1]);
  const direct = formattedText.indexOf(snippet);
  if (direct >= 0) return [direct, direct + snippet.length];
  const compact = snippet.replace(/\s+/g, "");
  if (!compact) return null;
  let fi = 0;
  let start = -1;
  let ci = 0;
  while (fi < formattedText.length) {
    const ch = formattedText[fi];
    if (/\s/.test(ch)) { fi++; continue; }
    if (ch === compact[ci]) {
      if (ci === 0) start = fi;
      ci++;
      if (ci === compact.length) return [start, fi + 1];
    } else if (ci > 0) {
      fi = start;
      ci = 0;
      start = -1;
    }
    fi++;
  }
  return null;
}

function sliceSourceWindow(text, range, full = false) {
  if (full || !text || text.length <= PREVIEW_CHAR_LIMIT) {
    return {text, range, truncated:false};
  }
  const hasRange = range && range[0] >= 0 && range[1] > range[0] && range[1] <= text.length;
  if (!hasRange) {
    return {
      text:text.slice(0,PREVIEW_CHAR_LIMIT) + "\n/* ... 이하 생략 (대형 파일 일부 표시) ... */",
      range:null,
      truncated:true,
    };
  }
  const center = Math.floor((range[0] + range[1]) / 2);
  const start = Math.max(0,center - Math.floor(PREVIEW_CHAR_LIMIT / 2));
  const end = Math.min(text.length,start + PREVIEW_CHAR_LIMIT);
  const prefix = start > 0 ? "/* ... 앞부분 생략 ... */\n" : "";
  const suffix = end < text.length ? "\n/* ... 뒷부분 생략 ... */" : "";
  return {
    text:prefix + text.slice(start,end) + suffix,
    range:[prefix.length + range[0] - start, prefix.length + range[1] - start],
    truncated:true,
  };
}

function renderExchange(record, prefix = "", range = null, highlightSide = "response") {
  const part = name => el(prefix + name);
  const url = new URL(record.url);
  url.username = url.password = "";
  const target = url.href.slice(url.origin.length).split("#",1)[0];
  const framing = ["transfer-encoding","content-length","trailer"];
  const requestHeaders = record.wire_request_headers ?? record.request_headers;
  const encoding = Object.entries(requestHeaders).find(([name]) => name.toLowerCase() === "content-encoding")?.[1];
  const contentType = Object.entries(requestHeaders).find(([name]) => name.toLowerCase() === "content-type")?.[1] || "";
  const request = record.request_body;
  const requestState = observedBodyState(request);
  const requestLines = ["Host: " + url.host, ...messageHeaders(requestHeaders,[...framing,"host"])];
  const requestText = request.text ?? "";
  if (requestState === "available" || requestState === "none" && Object.keys(requestHeaders).some(name => name.toLowerCase() === "content-length")) {
    requestLines.push("Content-Length: " + new TextEncoder().encode(requestText).length);
  }
  const encodable = !encoding || encoding.trim().toLowerCase() === "identity";
  const multipart = /^multipart\/form-data\b/i.test(contentType);
  part("request-meta").textContent = [url.host + (url.protocol === "https:" ? " · HTTPS" : " · HTTP"),
    record.archived ? "저장본" : "",
    record.wire_request_headers ? "실제 전송 헤더" : "Chrome 관찰 헤더",
    labels[requestState], encodable ? "" : "압축 요청 본문 · 복사 불가",
    multipart ? "파일 업로드 본문 미확인 · 복사 불가" : ""].filter(Boolean).join(" · ");
  const requestHead = rawMessage(record.method + " " + target + " HTTP/1.1",requestLines,"");
  const reqWindow = sliceSourceWindow(requestText,highlightSide === "request" ? range : null,forceFullSource);
  const displayRequest = formatPrettyBody(reqWindow.text, contentType, false);
  const requestRange = highlightSide === "request" ? remapRange(reqWindow.text, displayRequest, reqWindow.range) : null;
  const reqRawEl = part("request-raw");
  if (reqWindow.truncated) fullCopyTexts.set(reqRawEl,requestHead + requestText);
  else fullCopyTexts.delete(reqRawEl);
  const requestMark = renderHttpMessage(reqRawEl,requestHead,displayRequest,syntaxLanguage(contentType),requestRange);
  part("request-copy").disabled = !encodable || multipart || !["available","none"].includes(requestState);

  const body = record.response_body;
  const bodyState = observedBodyState(body);
  const status = record.status ?? record.wire_status;
  const wireMatches = record.wire_status == null || record.wire_status === status;
  const responseHeaders = (wireMatches && record.wire_response_headers) || record.response_headers;
  const responseType = Object.entries(responseHeaders).find(([name]) => name.toLowerCase() === "content-type")?.[1] || "";
  const responseLines = messageHeaders(responseHeaders,[...framing,"content-encoding"]);
  const hasBody = record.method !== "HEAD" && ![204,205,304].includes(status) && status >= 200;
  const responseText = hasBody ? body.text ?? "" : "";
  const complete = !hasBody || bodyState === "available" || bodyState === "none";
  if (hasBody && (complete || responseText)) {
    responseLines.push("Content-Length: " + new TextEncoder().encode(responseText).length);
  }
  part("response-meta").textContent = [record.archived ? "저장본" : "",responseStatus(record),
    status ? labels[bodyState] : "응답 미수집"].filter(Boolean).join(" · ");
  const head = status ? rawMessage(["HTTP/1.1",status,record.status_phrase || ""].join(" "),responseLines,"") : "";
  const responseCopy = part("response-copy");
  responseCopy.textContent = complete ? "복사" : responseText ? "부분 응답 복사" : "응답 헤더 복사";
  responseCopy.disabled = !status;
  const resWindow = status ? sliceSourceWindow(responseText,highlightSide === "response" ? range : null,forceFullSource) :
    {text:"",range:null,truncated:false};
  const displayResponse = status ? formatPrettyBody(resWindow.text, responseType, prefix === "js-") : "";
  const responseRange = highlightSide === "response" ? remapRange(resWindow.text, displayResponse, resWindow.range) : null;
  const resRawEl = part("response-raw");
  if (resWindow.truncated) fullCopyTexts.set(resRawEl,head + responseText);
  else fullCopyTexts.delete(resRawEl);
  const responseLanguage = syntaxLanguage(responseType || record.media, url.pathname) || (prefix === "js-" ? "javascript" : "");
  const responseMark = renderHttpMessage(resRawEl,head,displayResponse,responseLanguage,responseRange);
  return {mark:requestMark || responseMark, truncated:reqWindow.truncated || resWindow.truncated,
    fullLength:Math.max(requestText.length, responseText.length)};
}

function appendSyntax(parent, value, style) {
  if (style) add(parent,"span",value,style);
  else if (value) parent.append(value);
}

function renderHttpHead(output, head) {
  if (!head) return;
  const [first,...headers] = head.split("\r\n");
  const parts = first.match(/^(\S+) (\S+)(.*)$/);
  if (!parts) output.append(first);
  else if (parts[1].startsWith("HTTP/")) {
    appendSyntax(output,parts[1],"http-protocol");
    output.append(" ");
    appendSyntax(output,parts[2] + parts[3], /^[45]/.test(parts[2]) ? "http-response-error" : "http-status-code");
  } else {
    appendSyntax(output,parts[1],"http-method");
    output.append(" ");
    appendSyntax(output,parts[2],"http-target");
    appendSyntax(output,parts[3],"http-protocol");
  }
  for (const header of headers) {
    output.append("\r\n");
    const colon = header.indexOf(":");
    if (colon < 0) output.append(header);
    else {
      appendSyntax(output,header.slice(0,colon),"http-header-name");
      output.append(header.slice(colon));
    }
  }
}

function syntaxLanguage(contentType = "", path = "") {
  const media = (contentType || "").split(";",1)[0].trim().toLowerCase();
  if (/(?:\/|\+)json$/.test(media)) return "json";
  if (/(?:\/|\+)xml$/.test(media)) return "xml";
  if (media === "text/html") return "html";
  if (media === "text/css") return "css";
  if (/\/(?:x-)?(?:java|ecma)script$/.test(media)) return "javascript";
  if (media && media !== "text/plain" && media !== "application/octet-stream") return "";
  const extension = path.match(/\.(js|mjs|cjs|json|xml|svg|html?|css)$/i)?.[1].toLowerCase();
  return ({js:"javascript",mjs:"javascript",cjs:"javascript",json:"json",xml:"xml",
    svg:"xml",html:"html",htm:"html",css:"css"})[extension] || "";
}

function* syntaxPieces(tokens, style = "") {
  for (const token of tokens) {
    if (typeof token === "string") {
      yield [token.length,style];
    } else {
      const tokenStyle = ["token",token.type,...(Array.isArray(token.alias) ? token.alias : token.alias ? [token.alias] : [])].join(" ");
      if (typeof token.content === "string") yield [token.content.length,tokenStyle];
      else yield* syntaxPieces(token.content,tokenStyle);
    }
  }
}

function renderSyntaxBody(fragment, text, range, language) {
  const mark = sourceMark(text,range);
  let cursor = 0;

  function appendTo(end, style) {
    if (end <= cursor) return;
    if (mark && cursor <= range[0] && range[0] < end) {
      if (cursor < range[0]) appendSyntax(fragment,text.slice(cursor,range[0]),style);
      fragment.append(mark);
      cursor = range[1];
    }
    if (cursor < end) {
      appendSyntax(fragment,text.slice(cursor,end),style);
      cursor = end;
    }
  }

  const prism = globalThis.Prism;
  const grammar = language && prism?.languages?.[language];
  if (grammar && text) {
    // Bound tokenization and DOM cost for large bundles while centering around any highlighted range.
    const limit = language === "json" ? 192_000 : 64_000;
    let start = 0;
    if (mark && range[0] > 2048) {
      start = Math.max(0,range[0] - 2048);
      const newline = text.indexOf("\n",start);
      if (newline >= 0 && newline < range[0]) start = newline + 1;
    }
    const prefix = text.slice(start,start + limit);
    appendTo(start);
    let pieces;
    try {
      pieces = prism.tokenize(prefix,grammar);
    } catch {
      pieces = [];
    }
    let offset = start;
    let count = 0;
    for (const [length,style] of syntaxPieces(pieces)) {
      if (style && count++ === 12000) break;
      offset += length;
      appendTo(offset,style);
    }
  }
  appendTo(text.length);
  return mark;
}

function renderHttpMessage(output, head, text, language, range) {
  const fragment = document.createDocumentFragment();
  renderHttpHead(fragment,head);
  const mark = renderSyntaxBody(fragment,text,range,language);
  output.replaceChildren(fragment);
  return mark;
}

function sourceMark(text, range) {
  if (!(range && range[0] >= 0 && range[1] > range[0] && range[1] <= text.length)) return null;
  const mark = document.createElement("mark");
  mark.className = "source-mark";
  mark.textContent = text.slice(...range);
  return mark;
}

function renderSourceText(output, head, text, range, language) {
  if (language) {
    const fragment = document.createDocumentFragment();
    fragment.append(head);
    const mark = renderSyntaxBody(fragment,text,range,language);
    output.replaceChildren(fragment);
    return mark;
  }
  const mark = sourceMark(text,range);
  if (mark) output.replaceChildren(head + text.slice(0,range[0]),mark,text.slice(range[1]));
  else output.textContent = head + text;
  return mark;
}

async function copyExchange(prefix, side) {
  const raw = el(prefix + side + "-raw");
  const feedback = el(prefix + "copy-status");
  feedback.textContent = "";
  try {
    await navigator.clipboard.writeText(fullCopyTexts.get(raw) ?? raw.textContent);
    feedback.textContent = "복사했습니다.";
  } catch {
    const range = document.createRange();
    range.selectNodeContents(raw);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    feedback.textContent = "선택한 원문을 Ctrl+C로 복사하세요.";
  }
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
    const title = [labels[item.kind],location,item.function,original].filter(Boolean).join(" · ");
    const row = add(positions,"li");
    if (item.script) button(row,title,() => openJsOccurrence({...item.script,line:item.line,column:item.column,runtime:true}));
    else row.textContent = title;
  }
  if (!data.locations.length) add(positions,"li","저장된 JS 위치가 없습니다.");
}

function showReview(context) {
  el("review-state").value = context.draft?.state || context.value?.state || "UNREVIEWED";
  el("review-note").value = context.draft?.note ?? context.value?.note ?? "";
  el("review-result").textContent = context.message || "";
  for (const id of ["review-state","review-note","review-save"]) el(id).disabled = !context.value || context.saving;
}

async function reviewFor(route, showSaved) {
  const path = siteURL() + "/routes/" + route.saved_id;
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
  const revision = archiveRevision;
  if (context.data && showSaved) showSavedEvidence(context.data);
  if (context.loading || (context.data && context.revision === revision)) return;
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
      if (showSaved) showSavedEvidence(data);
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

function showExchangeUnavailable(message) {
  el("exchange").hidden = true;
  el("route-http-modes").hidden = true;
  el("exchange-empty").textContent = message;
  el("exchange-empty").hidden = false;
}

function bindInspectorTabs(id) {
  const tablist = el(id);
  const tabs = [...tablist.querySelectorAll("[data-detail-tab]")];
  function select(name) {
    for (const tab of tabs) {
      const selected = tab.dataset.detailTab === name;
      tab.setAttribute("aria-selected",String(selected));
      tab.tabIndex = selected ? 0 : -1;
      el(tab.getAttribute("aria-controls")).hidden = !selected;
    }
  }
  for (const tab of tabs) tab.addEventListener("click",() => select(tab.dataset.detailTab));
  tablist.addEventListener("keydown",event => {
    const focused = tabs.indexOf(event.target);
    if (focused < 0) return;
    const positions = {ArrowLeft:(focused + tabs.length - 1) % tabs.length,
      ArrowRight:(focused + 1) % tabs.length,Home:0,End:tabs.length - 1};
    const next = tabs[positions[event.key]];
    if (!next) return;
    event.preventDefault();
    select(next.dataset.detailTab);
    next.focus();
  });
  return select;
}

function bindExchangeModes(controlsId, exchangeId) {
  const toolbar = el(controlsId);
  const exchange = el(exchangeId);
  const [request,response] = exchange.querySelectorAll("section");
  const controls = toolbar.querySelectorAll("[data-message-mode]");
  const modes = new Map();
  let sourceOnly = false;
  function render(archived = sourceOnly) {
    sourceOnly = archived;
    const mode = archived ? "response" : modes.get(currentView) || "compare";
    toolbar.hidden = false;
    for (const control of controls) {
      control.hidden = archived;
      control.setAttribute("aria-pressed",String(control.dataset.messageMode === mode));
    }
    exchange.classList.toggle("single-exchange",mode !== "compare");
    request.hidden = mode === "response";
    response.hidden = mode === "request";
  }
  for (const control of controls) {
    control.addEventListener("click",() => {
      modes.set(currentView,control.dataset.messageMode);
      render();
    });
  }
  return {
    render,
    reset() {
      modes.delete(currentView);
    },
    revealResponse(view) {
      if (modes.get(view) === "request") modes.set(view,"response");
    },
  };
}

function showHttpStatus(id, code, phrase) {
  const status = el(id);
  status.hidden = code == null;
  status.textContent = [code,phrase].filter(Boolean).join(" ");
  status.classList.toggle("error",code >= 400);
}

function routeRecordLabel(row) {
  const at = new Date(row.at);
  const time = at.toDateString() === new Date().toDateString() ? at.toLocaleTimeString() : at.toLocaleString();
  const query = new URL(row.url).search.slice(1);
  return [
    time, row.failed ? "요청 실패" : row.wire_status ?? row.status ?? "응답 미확보",
    query.length > 52 ? query.slice(0,52) + "…" : query,
  ].filter(Boolean).join(" · ");
}

async function renderDetail() {
  const site = siteId;
  const generation = ++detailGeneration;
  const route = selectedRoute();
  const detail = el("route-detail");
  detail.hidden = !route;
  el("route-detail-tools").hidden = !route;
  el("tree-route-actions").hidden = currentView !== "routes";
  const title = el("route-title");
  title.textContent = route ? "" : "경로를 선택하세요";
  if (!route) {
    showHttpStatus("route-http-status",null);
    reviewContext = null;
    if (currentView === "graph") setGraphDetail(false);
    return;
  }
  const method = add(title,"span",route.method || "?","method-badge");
  method.dataset.method = route.method || "unknown";
  title.append(" " + route.path);
  el("route-toggle-hidden").textContent = isHiddenRoute(route) ? "경로 복원" : "경로 숨기기";
  if (!route.records.some(row => row.id === recordId)) recordId = route.records[0]?.id || "";
  const captured = route.records.find(row => row.id === recordId);
  const showSaved = (!captured || captured.archived) && route.archived;
  const archivedEvidence = showSaved && (Boolean(captured) || !route.captures.length);
  const showEvidence = archivedEvidence || Boolean(route.captures.length);
  const cached = captured && latestDetail?.id === captured.id &&
    Boolean(latestDetail.archived) === Boolean(captured.archived) ? latestDetail : null;
  showHttpStatus("route-http-status",captured?.status ?? captured?.wire_status,cached?.status_phrase);
  el("live-controls").hidden = !captured;
  el("saved-evidence").hidden = !showSaved;
  el("saved-positions").hidden = showEvidence;
  if (showSaved && reviewContext?.path !== siteURL() + "/routes/" + route.saved_id) {
    el("saved-positions").replaceChildren();
    el("saved-statuses").textContent = "불러오는 중";
  }
  void reviewFor(route,showSaved);
  const records = route.records.map(row => [row.id,routeRecordLabel(row)]);
  updateOptions("requests", records.length ? records : [["","선택할 HTTP 기록 없음"]], recordId);
  el("requests").disabled = !captured;
  el("evidence").hidden = !showEvidence;
  el("route-js-empty").hidden = showEvidence || showSaved;
  el("route-fields").replaceChildren();
  if (!captured) {
    showExchangeUnavailable(isObservedRoute(route) ?
      "이 경로에는 저장된 HTTP 요청·응답이 없습니다." :
      "요청 미관찰 · 이 경로의 실제 HTTP 요청이 수집되지 않았습니다.");
  } else {
    el("exchange-empty").hidden = true;
    el("exchange").hidden = false;
    routeMessages.render();
    if (!cached) loadExchange("");
    let record;
    try {
      const base = captured.archived ? siteURL() : sessionURL(captured.session);
      record = cached ?? await load(base + "/records/" + captured.id);
    } catch (error) {
      if (!isActive(site,generation,detailGeneration)) return;
      showExchangeUnavailable(error.status === 404 ? "원문 보관 종료 · 선택한 요청의 원문을 더 이상 조회할 수 없습니다." :
        "원문 조회 실패 · " + error.message);
      return;
    }
    if (!isActive(site,generation,detailGeneration)) return;
    latestDetail = {...record,archived:captured.archived};
    showHttpStatus("route-http-status",record.status ?? record.wire_status,record.status_phrase);
    renderExchange(record);
    for (const field of record.fields.filter(entry => entry.names.length)) {
      add(el("route-fields"), "p", field.kind + " · " + field.names.join(", ") + " · " + field.source);
    }
  }
  if (showEvidence) void renderEvidence(site,generation,route,captured,archivedEvidence).catch(error => {
    if (isActive(site,generation,detailGeneration)) statusError(error);
  });
}

function clearEvidence() {
  closePreview();
  evidenceSignature = "";
  el("evidence-list").replaceChildren();
}

async function renderEvidence(site,generation,route,captured,archived) {
  const host = el("evidence-list");
  const base = archived ? siteURL() : captured && sessionURL(captured.session);
  const candidates = captured ? [{session:captured.session,url:base + "/records/" + captured.id}] :
    archived ? [{url:base + "/routes/" + route.saved_id}] :
    route.captures.map(session => ({session,url:sessionURL(session) + "/routes/" + (route.liveId || route.id)}));
  const lists = await Promise.all(candidates.map(async ({session,url}) => {
    try {
      return (await load(url + "/references")).map(entry => ({session,...entry}));
    } catch (error) {
      if (error.status === 404) return [];
      throw error;
    }
  }));
  if (!isActive(site,generation,detailGeneration)) return;
  const references = lists.flat();
  const results = route.jsOnly ? references.filter(ref =>
    ref.path === route.path && (ref.method === route.method || ref.method == null)) : references;
  const frames = captured ? latestDetail?.initiator || [] : [];
  const pending = sessionData.assets.some(asset => asset.status === "PENDING");
  const fallback = archived && !results.length && !frames.length;
  el("saved-positions").hidden = !fallback;
  el("evidence").hidden = fallback;
  const signature = JSON.stringify([route.id,captured?.id,frames,results,pending]);
  if (signature === evidenceSignature) return;
  if (host.contains(el("source-preview"))) closePreview();
  host.replaceChildren();
  evidenceSignature = signature;
  for (const [index,frame] of frames.entries()) {
    const row = add(host,"div",undefined,"row");
    button(row,labels.RUNTIME + " · " + formatLocation(frame),
      () => void openRuntimeSource(frame,captured,index),"runtime-source");
    if (frame.function) add(row,"code",frame.function);
  }
  for (const result of results) {
    const row = renderPosition(host,result,labels[result.match || result.kind]);
    if (result.target && result.kind !== "COMMENT") {
      button(row, "문자열에서 찾기", () => openStrings(result.target, result.asset));
    }
    for (const field of result.fields || []) {
      add(row, "span", field.kind + " · " + field.names.join(", ") + " · " + field.source);
    }
  }
  if (pending) add(host,"p","JS 분석 대기");
  else if (!frames.length && !results.length) add(host, "p", "이 경로에 연결할 코드 근거를 찾지 못했습니다.");
  button(host, "JS 문자열에서 경로 검색", () => openStrings(route.path));
}

function openStrings(query, asset = "") {
  el("string-query").value = query;
  stringAsset = asset || null;
  updateStringAssets();
  resetStrings();
  setView("strings");
}

function updateStringAssets() {
  const assets = sessionData.assets.filter(asset => asset.status === "OK" && (!asset.archived || asset.indexed));
  const names = new Map();
  const labelsByPath = new Map();
  for (const {url} of assets) {
    const name = filename(url);
    names.set(name,(names.get(name) || 0) + 1);
  }
  const options = [["","모든 파일"]];
  for (const asset of assets.sort((a,b) => collator.compare(filename(a.url),filename(b.url)))) {
    const name = filename(asset.url);
    const full = names.get(name) > 1 ? new URL(asset.url).pathname : name;
    const number = (labelsByPath.get(full) || 0) + 1;
    labelsByPath.set(full,number);
    options.push([asset.id,number > 1 ? full + " (" + number + ")" : full]);
  }
  if (stringAsset && !assets.some(asset => asset.id === stringAsset)) {
    stringAsset = null;
    resetStrings();
  }
  updateOptions("string-asset",options,stringAsset || "");
}

function scriptPath(row) {
  return new URL(row.url).pathname;
}

function openJsOccurrence(item) {
  const captured = sessionData.scripts.find(row => row.id === item.asset && row.session === item.session);
  forceFullSource = false;
  jsPath = scriptPath(captured || item);
  jsRecord = item.asset;
  jsFocus = item;
  el("js-query").value = "";
  setJsDetailTab("http");
  jsMessages.revealResponse("scripts");
  setView("scripts");
}

async function openRuntimeSource(frame, captured, index) {
  const site = siteId;
  const generation = ++previewGeneration;
  const reading = () => isActive(site,generation,previewGeneration) && isRouteView() && recordId === captured.id;
  try {
    const base = captured.archived ? siteURL() : sessionURL(captured.session);
    const source = await load(base + "/records/" + captured.id + "/initiators/" + index);
    if (reading()) openJsOccurrence({...frame,...source,session:captured.session,runtime:true});
  } catch (error) {
    if (!reading()) return;
    if (error.status !== 404) {
      statusError(error);
      return;
    }
    openJsOccurrence({...frame,session:captured.session,runtime:true,expired:true});
  }
}

function renderJsTree() {
  const query = el("js-query").value.trim().toLocaleLowerCase();
  const paths = [...new Set(sessionData.scripts.map(scriptPath))]
    .filter(path => path.toLocaleLowerCase().includes(query)).sort(collator.compare);
  const root = {files:[],folders:new Map()};
  for (const path of paths) {
    const parts = path.slice(1).split("/");
    const file = parts.pop() || "/";
    let branch = root;
    for (const part of parts.slice(0,24)) {
      if (!branch.folders.has(part)) branch.folders.set(part,{files:[],folders:new Map()});
      branch = branch.folders.get(part);
    }
    branch.files.push({path,file});
  }
  const host = el("js-tree");
  host.replaceChildren();
  function write(parent, branch, prefix = "") {
    const list = add(parent,"ul");
    for (const [name,sub] of branch.folders) {
      const key = siteId + "\n" + prefix + "/" + name;
      const folder = add(add(list,"li"),"details");
      folder.open = !closedJsFolders.has(key) || Boolean(jsFocus && jsPath.startsWith(prefix + "/" + name + "/"));
      add(folder,"summary","/" + name);
      folder.addEventListener("toggle",() => {
        if (folder.open) closedJsFolders.delete(key);
        else closedJsFolders.add(key);
      });
      write(folder,sub,prefix + "/" + name);
    }
    for (const {path,file} of branch.files) {
      const node = button(add(list,"li"),file,() => {
        if (jsPath !== path) setJsDetailTab("http");
        forceFullSource = false;
        jsPath = path;
        jsRecord = "";
        jsFocus = null;
        renderJsTree();
        void renderJsDetail().catch(statusError);
      },"path-button");
      node.dataset.scriptPath = path;
      node.title = path;
      node.setAttribute("aria-current",String(jsPath === path));
    }
  }
  if (paths.length) write(host,root);
  else add(host,"p",query ? "검색 결과가 없습니다." : "보관 중인 JavaScript 요청이 없습니다.");
}

function renderJsReferences(entries, captured, observed) {
  const host = el("js-references");
  host.replaceChildren();
  if (!entries.length) add(host,"p","이 파일에서 확인한 경로가 없습니다.");
  for (const entry of entries) {
    const ref = {...entry,session:captured.session,archived:captured.archived};
    const row = renderPosition(host,ref,[labels[ref.kind],ref.method].filter(Boolean).join(" · "));
    const matches = ref.origin === siteOrigin ? (observed.get(ref.path) || []).filter(route =>
      !ref.method || ref.method === route.method) : [];
    for (const match of matches) {
      button(row,"HTTP 관찰 · " + match.method,() => {
        if (routeSource === "js" || routeSource === "js-calls") setRouteSource("http");
        setView("routes");
        pickRoute(match.id);
      });
    }
    if (!matches.length && ref.path && !ref.dynamic) add(row,"span","이 지도에서 HTTP 미관찰","tag");
    if (!matches.length && ref.dynamic) add(row,"span","실행 시 주소 확인 필요","tag");
  }
}

function clearJsEvidence() {
  if (el("js-evidence-panel").contains(el("source-preview"))) closePreview();
  jsEvidenceSignature = "";
  el("js-references").replaceChildren();
  el("js-sensitive").replaceChildren();
  el("js-candidates").hidden = true;
}

function renderJsEvidence(references, sensitive, captured) {
  const paths = new Set(references.map(ref => ref.path));
  const observed = new Map();
  for (const route of sessionData.routes.filter(isObservedRoute)) {
    const aliases = new Set([route.path,...route.records.map(record => new URL(record.url).pathname)]);
    for (const path of aliases) {
      if (!paths.has(path)) continue;
      if (!observed.has(path)) observed.set(path,[]);
      observed.get(path).push(route);
    }
  }
  const signature = JSON.stringify([captured.id,captured.session,references,sensitive,
    [...observed].map(([path,routes]) => [path,routes.map(route => [route.id,route.method])])]);
  if (signature === jsEvidenceSignature) return;
  if (el("js-evidence-panel").contains(el("source-preview"))) closePreview();
  jsEvidenceSignature = signature;
  renderJsReferences(references,captured,observed);
  el("js-candidates").hidden = !sensitive.length;
  el("js-sensitive").replaceChildren();
  for (const item of sensitive) {
    const row = renderPosition(el("js-sensitive"),item,labels[item.kind]);
    if (item.reason) add(row,"span",item.reason);
  }
}

function sourcePointRange(text, point) {
  if (!Number.isInteger(point.line) || point.line < 1 || !Number.isInteger(point.column) || point.column < 1) return null;
  const lineBreaks = /\r\n|[\n\r\u2028\u2029]/g;
  for (let line = 1; line < point.line; line++) {
    if (!lineBreaks.exec(text)) return null;
  }
  const offset = lineBreaks.lastIndex + point.column - 1;
  if (offset >= (lineBreaks.exec(text)?.index ?? text.length)) return null;
  return [offset,offset + (text.codePointAt(offset) > 0xffff ? 2 : 1)];
}

function sourceFocusRange(text, focus) {
  if (typeof text !== "string" || !focus) return null;
  const range = focus.range;
  if (Array.isArray(range) && range.length === 2 && range.every(Number.isInteger) &&
      range[0] >= 0 && range[1] > range[0] && range[1] <= text.length) return range;
  return sourcePointRange(text,focus);
}

function showJsExchange(record, captured, focus) {
  const range = sourceFocusRange(record.response_body.text,focus);
  let mark;
  let truncated = false;
  let fullLength = (record.response_body.text ?? "").length;
  if (captured.archived && !captured.has_http) {
    const body = record.response_body;
    const rawText = body.text ?? "";
    const win = sliceSourceWindow(rawText,range,forceFullSource);
    const displayText = formatPrettyBody(win.text, "application/javascript", true);
    const displayRange = remapRange(win.text, displayText, win.range);
    const rawEl = el("js-response-raw");
    if (win.truncated) fullCopyTexts.set(rawEl,rawText);
    else fullCopyTexts.delete(rawEl);
    el("js-response-meta").textContent = "저장된 JS 소스 · " + labels[observedBodyState(body)];
    el("js-response-copy").textContent = "JS 소스 복사";
    el("js-response-copy").disabled = body.text == null;
    mark = renderSourceText(rawEl,"",displayText,displayRange,"javascript");
    truncated = win.truncated;
  } else {
    showHttpStatus("js-http-status",record.status ?? record.wire_status,record.status_phrase);
    const res = renderExchange(record,"js-",range);
    mark = res.mark;
    truncated = res.truncated;
    fullLength = res.fullLength;
  }
  const message = el("js-position-message");
  const missingFocus = Boolean(focus && !mark);
  message.hidden = !missingFocus && !truncated;
  message.replaceChildren();
  if (missingFocus) message.append("캡처한 JS 응답 본문에서 이 위치를 확인할 수 없습니다.");
  if (truncated) {
    if (missingFocus) message.append(" · ");
    message.append("대형 파일(" + Math.round(fullLength / 1024) + " KB)이라 일부 구간(200 KB)만 표시합니다. ");
    button(message,"전체 보기",() => {
      forceFullSource = true;
      showJsExchange(record,captured,focus);
    });
  }
  if (mark) mark.scrollIntoView({block:"center",inline:"nearest"});
  jsLoaded = {id:captured.id,session:captured.session,archived:captured.archived,captured,record,focus};
}

async function renderJsDetail() {
  const site = siteId;
  const generation = ++jsGeneration;
  const records = sessionData.scripts.filter(row => scriptPath(row) === jsPath).sort((a,b) => b.at - a.at);
  const selected = records.find(row => row.id === jsRecord && (!jsFocus || row.session === jsFocus.session));
  const captured = selected || (!jsFocus ? records[0] : null);
  el("js-title").textContent = jsPath || "JS 파일을 선택하세요";
  el("js-detail").hidden = !captured;
  el("js-detail-tools").hidden = !captured;
  if (!captured) {
    if (jsRecord && jsFocus && !(jsFocus.runtime && !jsFocus.asset && !jsFocus.expired)) {
      const targetUrl = jsFocus.archived !== false || !jsFocus.session ?
        siteURL() + "/scripts/" + jsRecord : sessionURL(jsFocus.session) + "/records/" + jsRecord;
      try {
        loadExchange("js-");
        el("js-position-message").hidden = true;
        clearJsEvidence();
        let record;
        let isHttpRecord = false;
        try {
          record = await load(targetUrl);
        } catch (firstErr) {
          if (firstErr.status === 404 && (jsFocus.archived !== false || !jsFocus.session)) {
            record = await load(siteURL() + "/records/" + jsRecord);
            isHttpRecord = true;
          } else {
            throw firstErr;
          }
        }
        if (!isActive(site,generation,jsGeneration) || currentView !== "scripts") return;
        const fallback = {
          id:jsRecord, asset:jsRecord, session:jsFocus.session || "",
          archived:jsFocus.archived !== false || !jsFocus.session, has_http:isHttpRecord,
          url:jsFocus.url || record.url, method:record.method || "GET", at:record.at || 0,
        };
        el("js-detail").hidden = false;
        el("js-detail-tools").hidden = false;
        el("js-location").hidden = false;
        el("js-location").textContent = "위치 " + formatLocation(jsFocus) + (jsFocus.original ?
          " · 원본 " + [jsFocus.original.file,jsFocus.original.line,jsFocus.original.column].join(":") : "");
        el("js-status").textContent = isHttpRecord ? "연결된 HTML 문서 원문" : "연결된 외부 출처 JS";
        updateOptions("js-requests",[[jsRecord, fallback.url || jsPath]],jsRecord);
        el("js-open-strings").disabled = true;
        jsMessages.render(!isHttpRecord);
        showJsExchange(record,fallback,jsFocus);
        const sensitive = (record.sensitive || []).map(item => ({...item,session:fallback.session,archived:true}));
        renderJsEvidence(record.references || [],sensitive,fallback);
        return;
      } catch (error) {
        if (!isActive(site,generation,jsGeneration) || currentView !== "scripts") return;
        if (error.status !== 404) throw error;
      }
    }
    showHttpStatus("js-http-status",null);
    const missing = jsFocus?.runtime && !jsFocus.asset && !jsFocus.expired ?
      "이 요청에 연결되는 JS 캡처가 없습니다." : "원문 보관 시간이 지났습니다.";
    el("js-status").textContent = jsFocus ? formatLocation(jsFocus) + " · " + missing : jsPath ? "보관 중인 JS 요청이 없습니다." : "";
    return;
  }
  jsRecord = captured.id;
  const asset = sessionData.assets.find(item => item.session === captured.session && item.id === captured.asset);
  const focus = jsFocus;
  el("js-location").hidden = !focus;
  el("js-location").textContent = focus ? "번들 위치 " + formatLocation(focus) + (focus.original ?
    " · 원본 " + [focus.original.file,focus.original.line,focus.original.column].join(":") : "") : "";
  el("js-status").textContent = [labels[asset?.status],labels[asset?.map_status],asset?.limited ? "일부 항목만 분석" : ""].filter(Boolean).join(" · ");
  updateOptions("js-requests",records.map(row => [row.id, [row.method, row.wire_status ?? row.status ?? "응답 미확보",
    row.archived ? new Date(row.at).toLocaleString() : new Date(row.at).toLocaleTimeString(),
    row.archived ? "저장됨" : new URL(row.url).search].filter(Boolean).join(" · ")]),jsRecord);
  el("js-open-strings").disabled = asset?.status !== "OK" || Boolean(asset.archived && !asset.indexed);
  el("js-open-strings").onclick = () => openStrings("",captured.asset);
  jsMessages.render(Boolean(captured.archived && !captured.has_http));
  try {
    const cached = jsLoaded?.id === captured.id && jsLoaded?.session === captured.session && jsLoaded?.archived === captured.archived;
    if (!cached) {
      loadExchange("js-");
      el("js-position-message").hidden = true;
      clearJsEvidence();
    } else if (jsLoaded.focus !== focus) showJsExchange(jsLoaded.record,captured,focus);
    showHttpStatus("js-http-status",captured.archived && !captured.has_http ? null : captured.status ?? captured.wire_status,
      cached ? jsLoaded.record.status_phrase : null);
    const base = sessionURL(captured.session);
    const [record,refs] = await Promise.all([
      cached ? jsLoaded.record : load(captured.archived ? siteURL() + "/scripts/" + captured.id : base + "/records/" + captured.id),
      !captured.archived && asset?.status === "OK" ? load(base + "/scripts/" + captured.asset + "/references") : [],
    ]);
    if (!isActive(site,generation,jsGeneration) || currentView !== "scripts") return;
    if (!cached) showJsExchange(record,captured,focus);
    const sensitive = captured.archived ? record.sensitive.map(item => ({...item,session:captured.session,archived:true})) :
      sessionData.sensitive.filter(item => item.session === captured.session && item.asset === captured.asset);
    renderJsEvidence(captured.archived ? record.references : refs,sensitive,captured);
  } catch (error) {
    if (!isActive(site,generation,jsGeneration) || currentView !== "scripts") return;
    if (error.status !== 404) throw error;
    el("js-detail").hidden = true;
    el("js-detail-tools").hidden = true;
    showHttpStatus("js-http-status",null);
    el("js-status").textContent = (focus ? formatLocation(focus) + " · " : "") + "원문 보관 시간이 지났습니다.";
  }
}

function stringFilters() {
  return {query:el("string-query").value,asset:stringAsset,kind:el("string-paths-only").checked ? "URL" : ""};
}

function resetStrings() {
  positionGeneration++;
  stringGeneration++;
  selectedString = "";
  stringOffset = 0;
  stringLoading = false;
  stringTotal = null;
  positionOffset = 0;
  el("occurrences").hidden = true;
  el("string-empty").hidden = true;
  el("string-list").replaceChildren();
  el("string-count").textContent = "";
  el("string-scroll").scrollTop = 0;
}

async function renderStrings() {
  if (stringLoading || currentView !== "strings" || !stringIndexRevision) return;
  const site = siteId;
  const generation = ++stringGeneration;
  stringLoading = true;
  try {
    const data = await load(siteURL() + "/strings", {...stringFilters(),offset:stringOffset});
    if (!isActive(site,generation,stringGeneration) || currentView !== "strings") return;
    stringTotal = data.total;
    el("string-count").textContent = data.total + "개";
    el("string-empty").hidden = data.total > 0;
    for (const group of data.items) {
      const value = group.value.replaceAll("\n","\\n").replaceAll("\r","\\r").replaceAll("\t","\\t");
      const node = button(el("string-list"), value || "(빈 문자열)", () => {
        el("string-list").querySelector('[aria-current="true"]')?.removeAttribute("aria-current");
        node.setAttribute("aria-current","true");
        selectedString = group.id;
        positionOffset = 0;
        void renderOccurrences(true).catch(statusError);
      },"string-line");
    }
    stringOffset += data.items.length;
  } finally {
    if (generation === stringGeneration) stringLoading = false;
  }
}

async function renderOccurrences(reset) {
  const site = siteId;
  const generation = ++positionGeneration;
  const data = await load(siteURL() + "/strings", {
    ...stringFilters(),offset:positionOffset,selected:selectedString,
  });
  if (!isActive(site,generation,positionGeneration) || !data.items.length) return;
  if (reset) el("occurrence-list").replaceChildren();
  const group = data.items[0];
  el("occurrence-type").textContent = group.kind === "URL" ? (group.dynamic ? "경로 템플릿" : "URL·경로") : "일반 문자열";
  for (const item of group.positions) renderPosition(el("occurrence-list"),item,"문자열 위치",openJsOccurrence);
  el("occurrences").hidden = false;
  el("occurrences-more").hidden = positionOffset + pageSize >= data.total;
}

function privacyField(path) {
  return "$" + path.map(part => typeof part === "string" && /^[\p{L}_][\p{L}\p{N}_]*$/u.test(part)
    ? "." + part : "[" + JSON.stringify(part) + "]").join("");
}

function privacyRange(text, start, end) {
  let index = 0;
  let length = 0;
  let first;
  for (const char of text) {
    if (index === start) first = length;
    if (index === end) return [first,length];
    index++;
    length += char.length;
  }
  return index === end ? [first,length] : null;
}

function privacyPosition(finding, sectionLabel) {
  if (finding.section === "script") return finding.line + "행 " + finding.column + "열";
  return [sectionLabel,finding.path.length ? privacyField(finding.path) : ""].filter(Boolean).join(" · ");
}

function privacyTool(finding) {
  if (finding.engine) return finding.engine.split(" ",1)[0];
  if (finding.entity === "SECRET_CANDIDATE") return "Betterleaks";
  return ["HARDCODED_CREDENTIAL","PRIVATE_KEY_HEADER"].includes(finding.entity) ? "WebMap" : "Presidio";
}

function showPrivacyMatch(host, row, finding) {
  const value = finding.matched;
  if (typeof value !== "string") {
    add(host,"span","매칭값을 불러올 수 없습니다.","privacy-match-status");
    return;
  }
  const preview = value.match(/^[^\r\n]{0,96}/u)[0];
  add(host,"code",preview === value ? value : preview + "…");
  if (preview !== value) {
    const details = add(row,"details",undefined,"privacy-expand");
    add(details,"summary","전체 값");
    add(details,"pre",value,"privacy-match-full");
  }
  if (finding.exact === false) add(host,"span","규칙 일치 구간","privacy-match-status");
}

function describeSecretScanner(scanner) {
  if (!scanner) return "";
  const unavailable = {
    missing:"Betterleaks 미설치 · Presidio 분석 가능",
    unsupported:"Betterleaks 버전 확인 필요 · 1.10.1 이상 1.x",
    unavailable:"Betterleaks 실행 파일을 열 수 없음",
  };
  if (scanner.status !== "ready") return unavailable[scanner.status] || "Betterleaks 준비 상태 확인 필요";
  const labels = {complete:"완료",pending:"대기",partial:"일부 검사 또는 위치 확인 필요",error:"오류"};
  const details = Object.entries(scanner.coverage).map(([key,count]) => labels[key] + " " + count + "건");
  return ["Betterleaks " + scanner.version,...details].join(" · ");
}

async function openPrivacyRecord(item, finding, sectionLabel) {
  const state = privacyState;
  const detail = ++state.detail;
  const sourceOnly = finding.section === "script" || item.script_only;
  const method = el("privacy-method");
  method.hidden = sourceOnly;
  method.dataset.method = method.textContent = item.method || "?";
  el("privacy-title").textContent = new URL(item.url).pathname;
  el("privacy-position").textContent = privacyPosition(finding,sectionLabel);
  el("privacy-detection-info").textContent = [item.engine || privacyTool(finding),...(item.rules || []),
    item.exact === false ? "규칙 일치 구간" : "",item.partial ? privacyCoverage.partial : ""].filter(Boolean).join(" · ");
  el("privacy-detail").hidden = false;
  el("privacy-placeholder").hidden = true;
  const evidence = el("privacy-evidence");
  el("privacy-exchange").hidden = sourceOnly;
  el("privacy-http-modes").hidden = sourceOnly;
  if (!sourceOnly) privacyMessages.render(false);
  evidence.hidden = true;
  evidence.replaceChildren();
  loadExchange("privacy-");
  try {
    const record = await load(siteURL() + (item.script_only ? "/scripts/" : "/records/") + item.record);
    if (state !== privacyState || detail !== state.detail) return;
    const range = text => privacyRange(text,finding.start,finding.end);
    let mark;
    if (sourceOnly || finding.section === "request_query" || finding.source) {
      if (!sourceOnly) renderExchange(record,"privacy-");
      const header = finding.path[0];
      const text = finding.source ? record[finding.source]?.[header] ?? "" :
        finding.section === "request_query" ? item.url : record.response_body.text ?? "";
      evidence.hidden = false;
      const lang = sourceOnly ? "javascript" : "";
      mark = renderSourceText(evidence,finding.source ? header + ": " : "",text,range(text),lang);
    } else {
      const request = finding.section === "request_body";
      const text = (request ? record.request_body.text : record.response_body.text) ?? "";
      mark = renderExchange(record,"privacy-",range(text),request ? "request" : "response").mark;
      if (!mark && text) {
        evidence.hidden = false;
        const lang = syntaxLanguage(record.media || "",item.url || "");
        mark = renderSourceText(evidence,"",text,range(text),lang);
      }
    }
    const viewport = mark?.closest("pre");
    if (viewport) {
      const bounds = viewport.getBoundingClientRect();
      const focus = mark.getBoundingClientRect();
      viewport.scrollBy({top:focus.top - bounds.top - bounds.height / 2,
        left:focus.left - bounds.left - bounds.width / 3});
    }
    if (!mark) el("privacy-position").textContent += " · 원문 위치를 표시할 수 없습니다.";
  } catch (error) {
    if (state !== privacyState || detail !== state.detail) return;
    clearPrivacySelection();
    el("privacy-progress").textContent = error.message;
  }
}

function selectPrivacyFinding(finding, sectionLabel) {
  const select = el("privacy-record");
  privacyMessages.reset();
  select.hidden = finding.evidence.length < 2;
  el("privacy-detection").open = false;
  updateOptions("privacy-record",finding.evidence.map(item => {
    const url = new URL(item.url);
    return [item.record,[item.method,url.pathname,new Date(item.at).toLocaleString()].filter(Boolean).join(" · ")];
  }),finding.evidence[0].record);
  const open = () => {
    const evidence = finding.evidence.find(item => item.record === select.value);
    if (evidence) void openPrivacyRecord(evidence,{...finding,...evidence},sectionLabel);
  };
  select.onchange = open;
  open();
}

function renderPrivacyCategories(summary, labels, selected) {
  const categories = el("privacy-categories");
  const total = Object.values(summary).reduce((sum,count) => sum + count,0);
  categories.replaceChildren();
  const all = button(categories,"전체 " + total + "건",() => {
    selected.clear();
    pagePrivacy(0);
  });
  all.setAttribute("aria-pressed",String(!selected.size));
  for (const [entity,label] of Object.entries(labels)) {
    if (!summary[entity] && !selected.has(entity)) continue;
    const control = button(categories,label + " " + (summary[entity] ?? 0),() => {
      if (!selected.delete(entity)) selected.add(entity);
      pagePrivacy(0);
    });
    control.dataset.entity = entity;
    control.setAttribute("aria-pressed",String(selected.has(entity)));
  }
}

async function installBetterleaks() {
  if (installingBetterleaks) return;
  const settings = el("privacy-install-result");
  installingBetterleaks = true;
  el("privacy-install").disabled = true;
  settings.hidden = false;
  settings.textContent = "Betterleaks 다운로드 중";
  try {
    const result = await load("/api/v1/chrome/settings/betterleaks",{});
    settings.textContent = "Betterleaks " + result.version + " 설치 완료. 저장 기록 분석으로 시작하세요.";
  } catch (error) {
    settings.textContent = error.message;
  } finally {
    installingBetterleaks = false;
    el("privacy-install").disabled = false;
    void renderPrivacy();
  }
}

async function renderPrivacy() {
  if (!siteId) return;
  const state = privacyState;
  const query = ++state.query;
  const entity = [...state.entities].join(",");
  const filters = {entity,scope:el("privacy-scope").value,offset:state.offset};
  const term = el("privacy-query").value.trim();
  const endpoint = siteURL() + "/privacy";
  let data;
  try {
    data = term ? await load(endpoint + "/search",{...filters,query:term}) : await load(endpoint + "?" + new URLSearchParams(filters));
  } catch (error) {
    if (state !== privacyState || query !== state.query) return;
    if (error.status !== 404) {
      el("privacy-progress").textContent = error.message;
      return;
    }
    data = {coverage:{},summary:{},items:[],more:false,sections:{},entities:{}};
  }
  if (state !== privacyState || query !== state.query) return;
  renderPrivacyCategories(data.summary,data.entities,state.entities);
  const counts = data.coverage.pending ? ["미분석 " + data.coverage.pending + "건"] : [];
  for (const [section, statuses] of Object.entries(data.coverage)) {
    if (section === "pending") continue;
    const states = Object.entries(statuses).map(([key,count]) => privacyCoverage[key] + " " + count + "건");
    counts.push([data.sections[section],states.join(", ")].filter(Boolean).join(" · "));
  }
  el("privacy-coverage").textContent = counts.join(" / ") || "분석할 저장 기록이 없습니다.";
  el("privacy-secret-status").textContent = describeSecretScanner(data.betterleaks);
  el("privacy-install").hidden = !data.betterleaks?.installable || data.betterleaks.status === "ready";
  el("privacy-install").disabled = installingBetterleaks;
  const list = el("privacy-results");
  const scrollTop = list.scrollTop;
  list.replaceChildren();
  if (!data.items.length) add(list,"p",term ? "조건에 맞는 결과가 없습니다." : "현재 보기에서 발견된 후보가 없습니다.");
  for (const item of data.items) {
    const group = add(list,"section",undefined,"privacy-group");
    add(group,"h3",[item.method,item.path].filter(Boolean).join(" "));
    for (const finding of item.findings) {
      const row = add(group,"div",undefined,"privacy-row");
      row.dataset.entity = finding.entity;
      const sectionLabel = data.sections[finding.section];
      const label = data.entities[finding.entity];
      const position = privacyPosition(finding,sectionLabel);
      const key = JSON.stringify([finding.evidence[0].record,finding.entity,finding.section,finding.source,finding.path,finding.start,finding.end]);
      const control = button(row,undefined,() => {
        list.querySelector('.privacy-open[aria-pressed="true"]')?.setAttribute("aria-pressed","false");
        control.setAttribute("aria-pressed","true");
        state.selected = key;
        selectPrivacyFinding(finding,sectionLabel);
      },"privacy-open");
      control.setAttribute("aria-pressed",String(state.selected === key));
      showPrivacyMatch(add(control,"span",undefined,"privacy-match"),row,finding);
      const meta = add(control,"span",label + " · ","privacy-meta");
      add(meta,"span",privacyTool(finding),"privacy-tool");
      add(control,"span",position,"privacy-location");
    }
  }
  list.scrollTop = scrollTop;
  if (state.selected && !list.querySelector('.privacy-open[aria-pressed="true"]')) clearPrivacySelection();
  el("privacy-prev").disabled = state.offset === 0;
  el("privacy-next").disabled = !data.more;
}

function clearPrivacySelection() {
  privacyState.detail++;
  privacyState.selected = "";
  el("privacy-placeholder").hidden = false;
  el("privacy-detail").hidden = true;
  el("privacy-results").querySelector('.privacy-open[aria-pressed="true"]')?.setAttribute("aria-pressed","false");
}

function pagePrivacy(offset) {
  privacyState.offset = offset;
  clearPrivacySelection();
  el("privacy-results").scrollTop = 0;
  void renderPrivacy();
}

async function scanPrivacy() {
  const state = privacyState;
  if (!siteId || state.busy) return;
  const url = siteURL() + "/privacy";
  state.busy = el("privacy-scan").disabled = true;
  let through = null;
  let after = null;
  let total = null;
  el("privacy-progress").textContent = "저장 기록 분석 중";
  try {
    while (state === privacyState) {
      const result = await load(url,{through,after});
      if (state !== privacyState) return;
      ({through,after} = result);
      total ??= result.groups_before;
      el("privacy-progress").textContent = `경로·파일 ${total - result.groups_remaining}/${total}개 확인`;
      if (!result.more) {
        if (!total) el("privacy-progress").textContent = "새로 분석할 저장 기록이 없습니다.";
        pagePrivacy(0);
        return;
      }
    }
  } catch (error) {
    if (state === privacyState) {
      el("privacy-progress").textContent = error.status === 404 ? "분석할 저장 기록이 없습니다." : error.message;
    }
  } finally {
    state.busy = false;
    if (state === privacyState) el("privacy-scan").disabled = false;
  }
}

function isRouteView() {
  return currentView === "routes" || currentView === "graph";
}

function setView(view) {
  currentView = view;
  for (const node of viewButtons) {
    node.setAttribute("aria-pressed", String(node.dataset.view === view));
    el(node.dataset.view).hidden = node.dataset.view !== view;
  }
  if (view !== "graph") void leaveGraphFullscreen().catch(statusError);
  closePreview();
  if (view === "strings" && stringOffset === 0) void renderStrings().catch(statusError);
  if (view === "privacy") void renderPrivacy();
  if (view === "capture-requests") void renderCaptureList().catch(statusError);
  if (view === "scripts") {
    renderJsTree();
    void renderJsDetail().catch(statusError);
  }
  if (isRouteView()) {
    const inspector = el("route-inspector");
    if (inspector.parentElement !== el(view)) {
      el(view).append(inspector);
      setGraphDetail(false);
    }
    renderRouteView();
    if (view === "graph") {
      routeGraph?.resize();
      updateSelection();
      positionGraphDetail();
    }
    void renderDetail().catch(statusError);
  }
}

function changeSite(id, origin = "") {
  siteId = id;
  siteOrigin = origin;
  let savedHidden;
  try {
    savedHidden = id && JSON.parse(localStorage.getItem(hiddenRoutesKey()));
  } catch {
    savedHidden = null;
  }
  hiddenRoutes = new Set(Array.isArray(savedHidden) ? savedHidden.filter(key => typeof key === "string") : []);
  el("tree-show-hidden").checked = false;
  el("route-action-status").textContent = "";
  routeListStatus("");
  el("reanalyze-js-status").textContent = "";
  privacyState = {offset:0,query:0,detail:0,busy:false,entities:new Set(),selected:""};
  clearTimeout(privacySearchTimer);
  el("privacy-query").value = "";
  el("privacy-progress").textContent = "";
  el("privacy-coverage").textContent = "";
  el("privacy-secret-status").textContent = "";
  el("privacy-install").hidden = true;
  el("privacy-categories").replaceChildren();
  el("privacy-results").replaceChildren();
  clearPrivacySelection();
  el("privacy-scan").disabled = false;
  el("privacy-prev").disabled = el("privacy-next").disabled = true;
  const savedSource = id && localStorage.getItem(routeSourceStorageKey());
  setRouteSource(savedSource === "true" || savedSource === "all" ? "all" :
    savedSource === "js-calls" ? "js-calls" : savedSource === "js" ? "js" : "http");
  stringIndexRevision = "";
  sessionData = {routes:[],jsRoutes:[],assets:[],scripts:[],sensitive:[]};
  reviewContext = null;
  mapRevision = -1;
  archiveRevision = null;
  routeId = "";
  graphTraceActive = false;
  el("graph-query").value = "";
  setGraphDetail(false);
  recordId = "";
  latestDetail = null;
  jsPath = jsRecord = "";
  jsFocus = jsLoaded = null;
  jsGeneration++;
  el("js-query").value = "";
  setRouteDetailTab("http");
  setJsDetailTab("http");
  clearEvidence();
  clearJsEvidence();
  stringAsset = null;
  el("string-query").value = "";
  el("string-paths-only").checked = false;
  resetStrings();
  el("workspace").hidden = true;
}

function jsOnlyRoutes(archived, captures) {
  const references = new Map();
  const observed = new Set();
  const observedPaths = new Set();
  const key = (method,path) => JSON.stringify([method,path]);

  function addHttp(method,path) {
    observed.add(key(method,path));
    observedPaths.add(path);
  }

  function addReference(route, path, sources, session) {
    if (!sources.some(source => source === "CALL" || source === "NAVIGATION" || source === "TEMPLATE")) return;
    const target = key(route.method,path);
    if (!references.has(target)) references.set(target,{
      id:"js-route:" + target, path, method:route.method, sources:[], records:[], captures:[],
      saved_id:route.saved_id, saved_path:route.saved_path, archived:false, jsOnly:true,
    });
    const reference = references.get(target);
    reference.sources = [...new Set([...reference.sources,...sources])];
    if (session) {
      reference.captures.push(session);
      reference.liveId = route.id;
    } else reference.archived = true;
  }
  for (const route of archived.routes) {
    for (const path of route.http_paths) addHttp(route.method,path);
    const paths = Object.entries(route.js_paths);
    for (const [path,sources] of paths) addReference(route,path,sources);
    if (!paths.length && !isObservedRoute(route)) addReference(route,route.path,route.sources);
  }
  for (const [session,map] of captures) {
    for (const route of map.routes) {
      if (isObservedRoute(route)) addHttp(route.method,route.path);
      else addReference(route,route.path,route.sources,session);
    }
  }
  return [...references.values()].filter(route => route.method ?
    !observed.has(key(route.method,route.path)) : !observedPaths.has(route.path));
}

function combineMaps(archived, captures) {
  const savedRoutes = new Map(archived.routes.map(route => [route.id,route]));
  const covered = new Set();
  const routes = new Map();
  const data = {routes:[],jsRoutes:jsOnlyRoutes(archived,captures),assets:[],scripts:[],sensitive:[]};
  const live = new Set(captures.map(([sid]) => sid));
  const liveRecords = new Set();
  for (const key of ["assets","scripts"]) {
    data[key] = (archived[key] || []).filter(item => !live.has(item.session));
  }
  for (const [sid,map] of captures) {
    for (const key of ["assets","scripts","sensitive"]) {
      for (const item of map[key] || []) data[key].push({...item,session:sid});
    }
    for (const route of map.routes) {
      if (!routes.has(route.id)) {
        routes.set(route.id,{
          ...route, records:[], sources:[], captures:[], archived:savedRoutes.has(route.saved_id),
        });
      }
      const combined = routes.get(route.id);
      const stored = savedRoutes.get(route.saved_id);
      combined.captures.push(sid);
      combined.records.push(...route.records.map(row => ({...row,session:sid})));
      for (const row of route.records) liveRecords.add(row.id);
      const savedSources = (stored?.sources || []).filter(source => source !== "HTTP" || stored.http_paths.includes(route.path));
      combined.sources = [...new Set([...combined.sources,...route.sources,...savedSources])];
      covered.add(route.saved_id);
    }
  }
  const byPath = new Map([...routes.values()].map(route => [JSON.stringify([route.path,route.method]),route]));
  for (const route of archived.routes) {
    const records = route.records.filter(row => !liveRecords.has(row.id));
    if (!covered.has(route.id) || records.length) {
      const related = byPath.get(JSON.stringify([route.path,route.method]));
      if (related) related.records.push(...records);
      else data.routes.push({...route,records,captures:[],archived:true});
    }
  }
  for (const route of routes.values()) {
    route.records.sort((a,b) => b.at - a.at);
    data.routes.push(route);
  }
  return data;
}

function showCaptureStatus(capture) {
  const status = el("capture-status");
  const state = capture?.state || "";
  const collecting = state === "active" || state === "paused";
  const details = [
    state && state !== "user" ? labels[state] : "",
    collecting ? "수집 " + capture.record_count + "건" : "",
    capture?.omitted ? "누락 " + capture.omitted + "건" : "",
    capture?.analyzing ? "JS 분석 중" : "",
    capture?.archive_error ? "JS 근거 저장 실패" : "",
  ].filter(Boolean).join(" · ");
  status.dataset.state = state;
  status.textContent = details;
  status.hidden = !details;
}

function captureMessage(id, text) {
  el(id).textContent = text;
  el(id).hidden = !text;
}

async function renderCaptureList() {
  const state = captureList;
  const session = state.sessions.find(item => item.id === state.chosen) ||
    state.sessions.find(item => item.state === "active") || state.sessions[0];
  const id = session?.id || "";
  const select = el("capture-list-session");
  select.disabled = !session;
  updateOptions("capture-list-session", session ? state.sessions.map(item => [
    item.id, item.origin + " · " + (labels[item.state] || item.state) + " · " + item.id.slice(0,8),
  ]) : [["","캡처 세션 없음"]],id);
  if (id !== state.session) {
    Object.assign(state,{session:id, revision:null, pending:null, selected:""});
    el("capture-detail").hidden = true;
    el("capture-list-scroll").hidden = true;
    el("capture-list-rows").replaceChildren();
    el("capture-list-count").textContent = "";
  }
  if (!session) {
    captureMessage("capture-list-state","이 프로젝트의 캡처 세션이 없습니다.");
    return;
  }
  if (state.pending || state.revision === session.revision) return;
  if (state.revision === null) captureMessage("capture-list-state","요청 목록을 불러오는 중…");
  const pending = {};
  state.pending = pending;
  try {
    const rows = await load(sessionURL(id) + "/records");
    if (state !== captureList || state.session !== id || state.pending !== pending) return;
    const body = el("capture-list-rows");
    const output = document.createDocumentFragment();
    for (const row of rows) {
      const url = new URL(row.url);
      const line = add(output,"tr");
      const at = new Date(row.at);
      add(line,"td",Number.isNaN(at.getTime()) ? "미확인" : captureTime.format(at));
      add(line,"td",row.method);
      add(line,"td",url.host);
      const open = button(add(line,"td"),url.pathname,() => void openCaptureRequest(row));
      open.dataset.captureRecord = row.id;
      open.setAttribute("aria-current",String(row.id === state.selected));
      const code = row.status ?? row.wire_status;
      add(line,"td",code != null ? String(code) : row.failed ? "실패" : row.interrupted ? "중단" : "미확인");
      add(line,"td",row.resource);
    }
    const focused = body.contains(document.activeElement) ? document.activeElement.dataset.captureRecord : "";
    body.replaceChildren(output);
    if (focused) body.querySelector('[data-capture-record="' + focused + '"]')?.focus({preventScroll:true});
    el("capture-list-count").textContent = rows.length + "건";
    el("capture-list-scroll").hidden = !rows.length;
    captureMessage("capture-list-state",rows.length ? "" : "받은 요청이 아직 없습니다.");
    state.revision = session.revision;
  } catch (error) {
    if (state === captureList && state.pending === pending) captureMessage("capture-list-state",error.message);
  } finally {
    if (state.pending === pending) state.pending = null;
  }
}

async function openCaptureRequest(row) {
  const state = captureList;
  const id = state.session;
  state.selected = row.id;
  el("capture-list-rows").querySelectorAll("[data-capture-record]").forEach(node =>
    node.setAttribute("aria-current",String(node.dataset.captureRecord === row.id)));
  el("capture-detail-title").textContent = row.method + " " + row.url;
  el("capture-detail").hidden = false;
  el("capture-http-modes").hidden = true;
  el("capture-exchange").hidden = true;
  captureMessage("capture-detail-state","요청·응답을 불러오는 중…");
  const selectionMatches = () => state === captureList && state.session === id && state.selected === row.id;
  try {
    const record = await load(sessionURL(id) + "/records/" + row.id);
    if (!selectionMatches()) return;
    captureMessage("capture-detail-state","");
    el("capture-exchange").hidden = false;
    captureMessages.render();
    renderExchange(record,"capture-");
  } catch (error) {
    if (selectionMatches()) captureMessage("capture-detail-state",error.message);
  }
}

let refreshQueued = false;
async function refresh() {
  if (refreshRunning) {
    refreshQueued = true;
    return;
  }
  refreshRunning = true;
  const generation = projectGeneration;
  try {
    const optional = url => load(url).catch(error => ({error,items:[]}));
    const [live, saved, projectList] = await Promise.all([load(api),optional(savedApi),optional(projectsApi)]);
    if (generation !== projectGeneration) return;
    const projects = projectList.items ?? projectList;
    const sites = saved.items ?? saved;
    if (!projectList.error) {
      if (!projects.some(project => project.id === projectId)) projectId = projects[0]?.id || "";
      updateOptions("projects",projects.map(project => [project.id,project.name]),projectId);
    }
    el("project-delete").disabled = deletingProject || !el("projects").value;
    captureList.sessions = live.filter(item => item.project === projectId);
    if (currentView === "capture-requests") void renderCaptureList().catch(statusError);
    const choices = new Map();
    for (const item of captureList.sessions) {
      if (!choices.has(item.site)) choices.set(item.site,{id:item.site,origin:item.origin,live:[]});
      choices.get(item.site).live.push(item);
    }
    for (const item of sites.filter(item => item.project === projectId)) {
      if (!choices.has(item.id)) choices.set(item.id,{id:item.id,origin:item.origin,live:[]});
      choices.get(item.id).saved = item;
    }
    const options = [...choices.values()].sort((a,b) => collator.compare(a.origin,b.origin));
    const selection = choices.get(siteId) || choices.get(localStorage.getItem("chrome-map-site:" + projectId)) ||
      options.find(item => item.live.some(row => row.state === "active")) || options[0];
    if (siteId !== (selection?.id || "")) changeSite(selection?.id || "",selection?.origin);
    updateOptions("sites",options.map(item => [item.id,item.origin]),siteId);
    el("site-choice").hidden = options.length < 2;
    el("site-label").hidden = options.length !== 1;
    el("site-label").textContent = selection?.origin || "";
    el("empty").hidden = Boolean(selection);
    el("capture-list-open").disabled = !selection;
    el("empty-project").hidden = !!projectId;
    el("empty-capture").hidden = !projectId;
    const capture = selection?.live.find(item => item.state === "active") || selection?.live[0];
    showCaptureStatus(capture);
    el("status").textContent = [saved.error?.message,projectList.error?.message].filter(Boolean).join(" · ");
    if (!selection) return;
    const revision = JSON.stringify([selection.saved?.revision,
      selection.live.map(row => [row.id,row.revision,row.analysis_version,row.analyzing])]);
    if (revision === mapRevision) return;
    const sid = siteId;
    const map = url => load(url + "/map").catch(error => {
      if (error.status === 404) return null;
      throw error;
    });
    const [archived, ...captures] = await Promise.all([
      selection.saved ? map(siteURL()) : null,
      ...selection.live.map(async row => [row.id,await map(sessionURL(row.id))]),
    ]);
    if (generation !== projectGeneration || siteId !== sid) return;
    const previousRoute = selectedRoute();
    const retained = captures.filter(([,data]) => data);
    sessionData = combineMaps(archived || {routes:[]},retained);
    if (!localStorage.getItem(routeSourceStorageKey())) {
      const onlyJs = sessionData.jsRoutes.length > 0 && !sessionData.routes.some(isObservedRoute);
      const hasLinked = archived?.linked_fragments?.length || retained.some(([,data]) => data.linked_fragments?.length);
      setRouteSource(onlyJs || hasLinked ? "all" : "http");
    }
    const stringAssets = sessionData.assets.filter(row => row.status === "OK" && (!row.archived || row.indexed));
    const index = stringAssets.map(row => row.id).sort().join();
    if (stringIndexRevision !== index) resetStrings();
    stringIndexRevision = index;
    if (previousRoute && !selectedRoute()) {
      const replacement = visibleRoutes().find(route => route.saved_id === previousRoute.saved_id &&
        route.path === previousRoute.path && route.method === previousRoute.method);
      routeId = replacement?.id || "";
    }
    archiveRevision = selection.saved?.revision ?? null;
    mapRevision = revision;
    el("workspace").hidden = false;
    el("live-strings").hidden = !stringIndexRevision;
    el("saved-strings-info").hidden = Boolean(stringIndexRevision);
    updateStringAssets();
    renderRouteView();
    if (currentView === "scripts") {
      renderJsTree();
      void renderJsDetail().catch(statusError);
    }
    if (currentView === "strings" && (stringOffset === 0 || nearStringEnd())) void renderStrings().catch(statusError);
    if (currentView === "privacy" && !privacyState.busy) void renderPrivacy();
    if (isRouteView()) void renderDetail().catch(statusError);
  } catch (error) {
    if (generation === projectGeneration) statusError(error);
  } finally {
    refreshRunning = false;
    if (refreshQueued) {
      refreshQueued = false;
      void refresh();
    }
  }
}

function chooseProject(id) {
  projectGeneration++;
  projectId = id;
  captureList = {sessions:[], session:null, chosen:"", revision:null, pending:null, selected:""};
  localStorage.setItem("chrome-map-project",id);
  const url = new URL(location.href);
  url.searchParams.set("project",id);
  history.replaceState(null,"",url);
  changeSite("");
  void refresh();
}

const createProjectDialog = el("project-create-dialog");
const deleteProjectDialog = el("project-delete-dialog");
const settingsDialog = el("settings-dialog");
let projectToDelete = null;

function setDialogBusy(dialog, busy) {
  dialog.setAttribute("aria-busy",String(busy));
  for (const control of dialog.querySelectorAll("button,input")) control.disabled = busy;
}

for (const [dialog,cancel] of [[createProjectDialog,"project-create-cancel"],
  [deleteProjectDialog,"project-delete-cancel"],[settingsDialog,"settings-close"]]) {
  el(cancel).addEventListener("click",() => dialog.close());
  dialog.addEventListener("cancel",event => {
    if (dialog.getAttribute("aria-busy") === "true") event.preventDefault();
  });
}

el("projects").addEventListener("change",() => {
  el("project-feedback").textContent = "";
  chooseProject(el("projects").value);
});
el("project-create").addEventListener("click",() => {
  el("project-feedback").textContent = "";
  el("project-create-error").textContent = "";
  el("project-form").reset();
  createProjectDialog.showModal();
});
el("project-form").addEventListener("submit",async event => {
  event.preventDefault();
  if (!createProjectDialog.open || createProjectDialog.getAttribute("aria-busy") === "true") return;
  const name = el("project-name").value;
  el("project-create-error").textContent = "";
  setDialogBusy(createProjectDialog,true);
  try {
    const created = await load(projectsApi,{name});
    createProjectDialog.close();
    el("project-feedback").textContent = created.name + " 프로젝트를 만들었어요.";
    chooseProject(created.id);
  } catch (error) {
    el("project-create-error").textContent = error.message;
  } finally {
    setDialogBusy(createProjectDialog,false);
    if (createProjectDialog.open) el("project-name").focus();
  }
});

el("project-delete").addEventListener("click",() => {
  const option = el("projects").selectedOptions[0];
  if (!option || deletingProject) return;
  projectToDelete = {id:option.value,name:option.text};
  el("project-feedback").textContent = "";
  el("project-delete-error").textContent = "";
  el("project-delete-description").textContent = "‘" + projectToDelete.name + "’ 프로젝트의 저장 지도, 검토 메모, 캡처 세션을 삭제할까요?";
  deleteProjectDialog.showModal();
});
deleteProjectDialog.addEventListener("close",() => {
  if (!deleteProjectDialog.open) projectToDelete = null;
});
el("project-delete-form").addEventListener("submit",async event => {
  event.preventDefault();
  const project = projectToDelete;
  if (!deleteProjectDialog.open || !project || deletingProject) return;
  deletingProject = true;
  el("project-delete").disabled = true;
  el("project-delete-error").textContent = "";
  setDialogBusy(deleteProjectDialog,true);
  try {
    await load(projectsApi + "/" + encodeURIComponent(project.id),undefined,"DELETE");
    deleteProjectDialog.close();
    el("project-feedback").textContent = project.name + " 프로젝트를 삭제했어요.";
    if (projectId === project.id) {
      const next = [...el("projects").options].find(item => item.value !== project.id);
      chooseProject(next?.value || "");
    }
  } catch (error) {
    el("project-delete-error").textContent = error.message;
  } finally {
    deletingProject = false;
    setDialogBusy(deleteProjectDialog,false);
    if (deleteProjectDialog.open) el("project-delete-cancel").focus();
    void refresh();
  }
});

function settingsMessage(text, error = false) {
  const message = el("settings-message");
  message.textContent = text;
  message.dataset.error = String(error);
}

function displayCurrentKey(key = "") {
  const output = el("settings-current-key");
  output.textContent = key;
  output.hidden = !key;
}

function showSettings(settings) {
  el("settings-host").textContent = settings.host;
  el("settings-port").textContent = settings.port;
  el("settings-config").textContent = settings.config_file;
  el("settings-file").textContent = settings.settings_file;
  el("settings-key-state").textContent = settings.browser_key_override ? "환경 변수로 지정됨" :
    settings.browser_key_set ? "설정됨" : "비어 있음";
  displayCurrentKey(settings.browser_token);
  el("settings-info").hidden = false;
  el("settings-key-controls").hidden = settings.browser_key_override;
  el("settings-save").hidden = settings.browser_key_override;
  el("settings-clear").hidden = settings.browser_key_override || !settings.browser_key_set;
}

el("settings-open").addEventListener("click",async () => {
  el("settings-form").reset();
  displayCurrentKey();
  for (const id of ["settings-info","settings-key-controls","settings-save","settings-clear"]) el(id).hidden = true;
  settingsMessage("설정 불러오는 중…");
  settingsDialog.showModal();
  setDialogBusy(settingsDialog,true);
  try {
    showSettings(await load(settingsApi));
    settingsMessage("");
  } catch (error) {
    settingsMessage(error.message,true);
  } finally {
    setDialogBusy(settingsDialog,false);
    el("settings-close").focus();
  }
});
settingsDialog.addEventListener("close",() => {
  displayCurrentKey();
  el("settings-key").value = "";
});

async function updateBrowserKey(key) {
  if (!settingsDialog.open || settingsDialog.getAttribute("aria-busy") === "true") return;
  setDialogBusy(settingsDialog,true);
  settingsMessage("");
  try {
    showSettings(await load(settingsApi,{browser_token:key}));
    el("settings-key").value = "";
    settingsMessage(key ? "키를 저장했어요. 확장에서 새 키로 연결하세요." : "키를 비웠어요. 확장에서 빈칸으로 연결하세요.");
  } catch (error) {
    settingsMessage(error.message,true);
  } finally {
    setDialogBusy(settingsDialog,false);
  }
}

el("settings-form").addEventListener("submit",event => {
  event.preventDefault();
  void updateBrowserKey(el("settings-key").value);
});
el("settings-clear").addEventListener("click",() => void updateBrowserKey(""));

el("sites").addEventListener("change", () => {
  const option = el("sites").selectedOptions[0];
  if (!option) return;
  localStorage.setItem("chrome-map-site:" + projectId,option.value);
  changeSite(option.value,option.text);
  void refresh();
});
el("graph-detail-close").addEventListener("click",() => setGraphDetail(false));
el("graph-detail-minimize").addEventListener("click",() => {
  setGraphDetail(false,true);
  el("graph-detail-restore").focus();
});
el("graph-detail-restore").addEventListener("click",() => {
  setGraphDetail(true);
  el("graph-detail-header").focus({preventScroll:true});
});
graphDetailHandle("graph-detail-header","move");
graphDetailHandle("graph-detail-width","width");
graphDetailHandle("graph-detail-resize","resize");
window.addEventListener("resize",positionGraphDetail);
for (const [id,factor] of [["graph-zoom-out",.8],["graph-zoom-in",1.25]]) {
  el(id).addEventListener("click",() => {
    if (!routeGraph) return;
    routeGraph.zoom({level:routeGraph.zoom() * factor,
      renderedPosition:{x:routeGraph.width() / 2,y:routeGraph.height() / 2}});
  });
}
el("graph-fit").addEventListener("click",fitGraph);
el("graph-sort-horizontal").addEventListener("click",() => sortGraph("horizontal"));
el("graph-sort-vertical").addEventListener("click",() => sortGraph("vertical"));
el("graph-fullscreen").addEventListener("click",() => void toggleGraphFullscreen().catch(statusError));
document.addEventListener("fullscreenchange",syncGraphFullscreen);
document.addEventListener("keydown",event => {
  if (event.key === "Escape" && graphFullscreenFallback) void leaveGraphFullscreen().catch(statusError);
});
new ResizeObserver(() => {
  if (currentView === "graph") routeGraph?.resize();
}).observe(el("route-graph"));
el("route-query").addEventListener("input",renderTree);
el("route-copy-url").addEventListener("click",() => void copyRouteURL());
el("route-export").addEventListener("click",exportTreeRoutes);
el("route-toggle-hidden").addEventListener("click",toggleRouteHidden);
el("tree-show-hidden").addEventListener("change",() => {
  routeId = recordId = "";
  routeListStatus("");
  clearEvidence();
  renderTree();
  void renderDetail().catch(statusError);
});
el("graph-query").addEventListener("input",() => {
  renderGraph();
  void renderDetail().catch(statusError);
});
for (const id of ["tree-route-source","graph-route-source"]) {
  el(id).addEventListener("change",event => {
    setRouteSource(event.currentTarget.value);
    if (siteId) localStorage.setItem(routeSourceStorageKey(),routeSource);
    renderRouteView();
    void renderDetail().catch(statusError);
  });
}
el("js-query").addEventListener("input",renderJsTree);
el("js-requests").addEventListener("change",() => {
  jsRecord = el("js-requests").value;
  jsFocus = null;
  void renderJsDetail().catch(statusError);
});
el("tree-expand").addEventListener("click",() => setBranches(true));
el("tree-collapse").addEventListener("click",() => setBranches(false));
el("requests").addEventListener("change", () => {
  recordId = el("requests").value;
  el("route-action-status").textContent = "";
  clearEvidence();
  void renderDetail().catch(statusError);
});
el("route-review").addEventListener("submit",event => void saveReview(event));
el("review-note").addEventListener("input",editReview);
el("review-state").addEventListener("change",editReview);
el("source-close").addEventListener("click", closePreview);
viewButtons.forEach(entry =>
  entry.addEventListener("click", () => setView(entry.dataset.view)));
el("string-query").addEventListener("input", () => {
  clearTimeout(stringTimer);
  resetStrings();
  stringTimer = setTimeout(() => void renderStrings().catch(statusError),120);
});
el("string-asset").addEventListener("change", () => {
  stringAsset = el("string-asset").value || null;
  resetStrings();
  void renderStrings().catch(statusError);
});
el("string-paths-only").addEventListener("change", () => {
  resetStrings();
  void renderStrings().catch(statusError);
});
function nearStringEnd() {
  const scroller = el("string-scroll");
  return scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop < 100;
}
el("string-scroll").addEventListener("scroll",() => {
  if (nearStringEnd() && (stringTotal === null || stringOffset < stringTotal)) void renderStrings().catch(statusError);
});
el("occurrences-more").addEventListener("click", () => {
  positionOffset += pageSize;
  void renderOccurrences(false).catch(statusError);
});
el("privacy-scan").addEventListener("click",() => void scanPrivacy());
el("privacy-install").addEventListener("click",() => void installBetterleaks());
el("privacy-status-toggle").addEventListener("click",event => {
  const status = el("privacy-status");
  status.hidden = !status.hidden;
  event.currentTarget.setAttribute("aria-expanded",String(!status.hidden));
});
el("privacy-query").addEventListener("input",() => {
  clearTimeout(privacySearchTimer);
  privacySearchTimer = setTimeout(() => pagePrivacy(0),140);
});
el("privacy-scope").addEventListener("change",() => pagePrivacy(0));
el("privacy-prev").addEventListener("click",() => pagePrivacy(Math.max(0,privacyState.offset - pageSize)));
el("privacy-next").addEventListener("click",() => pagePrivacy(privacyState.offset + pageSize));

function bindSplitDivider(id, storageKey) {
  const divider = el(id);
  const split = divider.parentElement;
  const min = Number(divider.getAttribute("aria-valuemin"));
  const max = Number(divider.getAttribute("aria-valuemax"));
  function setWidth(value) {
    const width = Math.max(min,Math.min(max,Math.round(value)));
    split.style.setProperty("--tree-width",width + "%");
    divider.setAttribute("aria-valuenow",String(width));
  }
  function saveWidth() {
    localStorage.setItem(storageKey,divider.getAttribute("aria-valuenow"));
  }
  setWidth(Number(localStorage.getItem(storageKey)) || Number(divider.getAttribute("aria-valuenow")));
  divider.addEventListener("pointerdown",event => {
    if (event.button !== 0) return;
    divider.setPointerCapture(event.pointerId);
    document.body.classList.add("resizing-routes");
  });
  divider.addEventListener("pointermove",event => {
    if (!divider.hasPointerCapture(event.pointerId)) return;
    const bounds = split.getBoundingClientRect();
    setWidth((event.clientX - bounds.left) / bounds.width * 100);
  });
  divider.addEventListener("lostpointercapture",() => {
    document.body.classList.remove("resizing-routes");
    saveWidth();
  });
  divider.addEventListener("keydown",event => {
    const width = Number(divider.getAttribute("aria-valuenow"));
    const values = {ArrowLeft:width - 2,ArrowRight:width + 2,Home:min,End:max};
    if (values[event.key] === undefined) return;
    event.preventDefault();
    setWidth(values[event.key]);
    saveWidth();
  });
}
bindSplitDivider("route-divider","chrome-map-route-width");
bindSplitDivider("js-divider","chrome-map-js-width");
bindSplitDivider("privacy-divider","chrome-map-privacy-width");
mountExchange(el("exchange"),"");
mountExchange(el("js-exchange"),"js-");
mountExchange(el("privacy-exchange"),"privacy-");
mountExchange(el("capture-exchange"),"capture-");
const setRouteDetailTab = bindInspectorTabs("route-detail-tabs");
const setJsDetailTab = bindInspectorTabs("js-detail-tabs");
const routeMessages = bindExchangeModes("route-http-modes","exchange");
const jsMessages = bindExchangeModes("js-http-modes","js-exchange");
const captureMessages = bindExchangeModes("capture-http-modes","capture-exchange");
el("capture-list-session").addEventListener("change",event => {
  captureList.chosen = event.currentTarget.value;
  void renderCaptureList().catch(statusError);
});
for (const toggle of document.querySelectorAll("[data-pretty-toggle]")) {
  toggle.addEventListener("click",() => {
    prettyPrint = !prettyPrint;
    for (const button of document.querySelectorAll("[data-pretty-toggle]")) {
      button.setAttribute("aria-pressed",String(prettyPrint));
    }
    if (currentView === "scripts" && jsLoaded) showJsExchange(jsLoaded.record,jsLoaded.captured,jsLoaded.focus);
    else if (isRouteView() && latestDetail) renderExchange(latestDetail);
  });
}
const privacyMessages = bindExchangeModes("privacy-http-modes","privacy-exchange");
el("reanalyze-js").addEventListener("click", async () => {
  const site = siteId;
  if (!site) return;
  const control = el("reanalyze-js");
  const status = el("reanalyze-js-status");
  control.disabled = true;
  status.textContent = "저장된 JS 분석 중";
  try {
    const result = await load(siteURL() + "/js/reanalyze",{});
    if (site !== siteId) return;
    status.textContent = "JS 호출 " + result.resolved + "건 확인" +
      (result.skipped ? " · 분석 대기 또는 실패한 캡처 " + result.skipped + "건" : "");
    void refresh();
  } catch (error) {
    if (site === siteId) status.textContent = "JS 재분석 실패 · " + error.message;
  } finally {
    control.disabled = false;
    if (site !== siteId) status.textContent = "";
  }
});
void refresh();
setInterval(refresh,2000);
