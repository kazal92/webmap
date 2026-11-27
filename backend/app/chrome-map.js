"use strict";

const el = id => document.getElementById(id);
const api = "/api/v1/chrome/sessions";
const savedApi = "/api/v1/chrome/sites";
const projectsApi = "/api/v1/chrome/projects";
const pageSize = 80;
const collator = new Intl.Collator("ko", {numeric:true});
const labels = {
  active:"캡처 중", paused:"일시 중지", user:"캡처 종료", detached:"Chrome 연결 해제",
  outside_scope:"다른 출처로 이동해 종료", error:"캡처 연결 오류", saved:"저장된 지도",
  HTTP:"HTTP 관찰", CALL:"JS 호출식", STRING:"문자열 참조",
  COMMENT:"주석", NAVIGATION:"화면 이동", DYNAMIC:"동적 주소 미해결",
  EXACT:"전체 경로 일치", TEMPLATE:"템플릿 일치",
  CALL_METHOD_UNKNOWN:"코드상 호출식 · Method 미확인",
  PENDING:"분석 대기", INCOMPLETE:"분석 완료 전 캡처 종료",
  RUNTIME:"실제 요청 시작 위치 · Chrome",
  OK:"분석 완료", PARSE_ERROR:"파싱 실패", ANALYZER_ERROR:"분석기 오류",
  ANALYSIS_LIMIT:"분석 파일 한도 초과", available:"본문 확보", none:"본문 없음",
  unavailable:"본문 미수집", truncated:"본문 일부만 확보", binary:"바이너리 본문",
  interrupted:"캡처 종료로 본문 미완료",
  CAPTURED_MAP:"원본 위치 있음", NO_MAP:"소스맵 참조 없음", MAP_UNAVAILABLE:"소스맵 미확보",
  MAP_AMBIGUOUS:"소스맵 버전 불명확", MAP_INVALID:"소스맵 해석 실패",
  HARDCODED_CREDENTIAL:"하드코딩된 인증정보 후보", PRIVATE_KEY_HEADER:"개인 키 헤더 후보",
};

let siteId = "";
let siteOrigin = "";
let siteSessions = [];
let projectGeneration = 0;
let projectId = new URLSearchParams(location.search).get("project") || localStorage.getItem("chrome-map-project") || "legacy";
let currentView = "routes";
let graphView = false;
let routeGraph;
let graphStorageKey = "";
let graphSignature = "";
let graphLayoutData;
let graphDirection = "horizontal";
let movedGraphNodes = new Map();
let graphFullscreenFallback = false;
const graphDetailStorageKey = "chrome-map-graph-detail";
const graphDetailMargin = 12;
let graphDetailPlacement = readGraphDetailPlacement();
let mapRevision = -1;
let archiveRevision = null;
let sessionData = {routes:[],assets:[],scripts:[],sensitive:[]};
let routeId = "";
let recordId = "";
let jsPath = "";
let jsRecord = "";
let jsFocus = null;
let jsGeneration = 0;
let jsLoaded = null;
let detailGeneration = 0;
let latestDetail = null;
let evidenceOpen = false;
let stringOffset = 0;
let stringAsset = null;
let stringLoading = false;
let stringTotal = null;
let selectedString = "";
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
  el("source-preview").hidden = true;
}

async function showPosition(item) {
  const site = siteId;
  const generation = ++previewGeneration;
  const entry = sessionData.assets.find(asset => asset.url === item.url && asset.status === "OK" &&
    (!item.session || asset.session === item.session));
  const asset = item.asset || entry?.id;
  const sid = item.session || entry?.session;
  el("source-title").textContent = formatLocation(item);
  el("source-code").textContent = item.original
    ? "원본 위치 " + item.original.file + ":" + item.original.line + ":" + item.original.column + "\n"
    : "";
  el("source-preview").hidden = false;
  el("source-preview").scrollIntoView({block:"nearest"});
  if (!asset || !sid) {
    el("source-code").textContent += "해당 위치의 JS 본문을 확보하지 못했습니다.";
    return;
  }
  try {
    const path = entry?.archived || item.archived ? siteURL() + "/scripts/" + asset : sessionURL(sid) + "/records/" + asset;
    const row = await load(path);
    if (!isActive(site, generation, previewGeneration)) return;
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
    if (isActive(site, generation, previewGeneration)) el("source-code").textContent = error.message;
  }
}

function renderPosition(parent, item, title, select = showPosition) {
  const row = add(parent, "div", undefined, "row");
  add(row, "strong", title);
  if (item.target) add(row, "code", item.target);
  button(row, formatLocation(item), () => void select(item));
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
  return sessionData.routes.find(route => route.id === routeId && routeVisible(route));
}

function pickRoute(id) {
  const changed = routeId !== id;
  routeId = id;
  if (changed) {
    recordId = "";
    evidenceOpen = true;
    closePreview();
    el("evidence-list").replaceChildren();
  }
  if (graphView && currentView === "routes") setGraphDetail(true);
  updateSelection();
  void renderDetail().catch(statusError);
}

function updateSelection() {
  el("route-panel").querySelectorAll("[data-route]").forEach(node =>
    node.setAttribute("aria-current", String(node.dataset.route === routeId)));
  if (routeGraph && graphView) {
    routeGraph.nodes(":selected").unselect();
    routeGraph.nodes().filter(node => node.data("routeId") === routeId).select();
  }
}

function isObservedRoute(route) {
  return route.sources.includes("HTTP");
}

function routeVisible(route) {
  return isObservedRoute(route) || el("show-js-routes").checked;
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

function graphData(root, hasRoutes) {
  const nodes = [], edges = [];
  function writeGraph(branch, id, label, parts) {
    const level = parts.length;
    nodes.push({id,label,level,kind:"group"});
    for (const item of sortedChildren(branch)) {
      const target = JSON.stringify(item.child ? ["group",...parts,item.name] : ["route",item.route.path,item.route.method]);
      edges.push({id:"edge:" + target,source:id,target});
      if (item.child) {
        writeGraph(item.child,target,"/" + item.name,[...parts,item.name]);
      } else {
        const route = item.route;
        nodes.push({id:target,label:(route.method || "?") + " " + route.path,caption:route.path,method:route.method || "?",level:level + 1,
          kind:isObservedRoute(route) ? "http" : "js",routeId:route.id});
      }
    }
  }
  if (hasRoutes) writeGraph(root,"site",siteOrigin,[]);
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
  {selector:"edge",style:{width:1.6,"line-color":"#779397","target-arrow-color":"#779397",
    "target-arrow-shape":"triangle","curve-style":"bezier"}},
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

function updateGraphSortButtons() {
  el("graph-sort-horizontal").setAttribute("aria-pressed",String(graphDirection === "horizontal"));
  el("graph-sort-vertical").setAttribute("aria-pressed",String(graphDirection === "vertical"));
}

function sortGraph(direction) {
  if (!routeGraph?.nodes().length) return;
  graphDirection = direction;
  localStorage.setItem(graphStorageKey + ":direction",direction);
  movedGraphNodes.clear();
  localStorage.removeItem(graphPositionsKey());
  const positions = sitemapGraphPositions(graphLayoutData,direction);
  routeGraph.nodes().positions(node => positions.get(node.id()));
  updateGraphSortButtons();
  fitGraph();
}

function renderGraph(root, hasRoutes) {
  const ready = typeof cytoscape === "function" && typeof sitemapGraphPositions === "function";
  el("graph-message").textContent = ready ? "표시할 경로가 없습니다." : "그래프 라이브러리를 불러올 수 없습니다. npm --prefix backend ci 실행 후 다시 열어 주세요.";
  el("graph-message").hidden = ready && hasRoutes;
  el("graph-legend").hidden = !el("show-js-routes").checked;
  for (const id of ["graph-zoom-in","graph-zoom-out","graph-fit","graph-sort-horizontal","graph-sort-vertical"]) el(id).disabled = !ready || !hasRoutes;
  if (!ready) return;
  const key = "chrome-map-graph-layout:" + projectId + ":" + siteId;
  if (key !== graphStorageKey) {
    routeGraph?.destroy();
    routeGraph = cytoscape({container:el("route-graph"),style:graphStyles,selectionType:"single",
      layout:{name:"preset",fit:false},minZoom:.005,maxZoom:2.5,boxSelectionEnabled:false});
    graphStorageKey = key;
    graphSignature = "";
    graphDirection = localStorage.getItem(key + ":direction") === "vertical" ? "vertical" : "horizontal";
    movedGraphNodes = loadGraphPositions(graphPositionsKey());
    updateGraphSortButtons();
    routeGraph.on("tap","node[routeId]",event => pickRoute(event.target.data("routeId")));
    routeGraph.on("tap",event => {
      if (event.target === routeGraph && !el("route-inspector").hidden) setGraphDetail(false);
    });
    routeGraph.on("dragfree","node",event => {
      const {x,y} = event.target.position();
      movedGraphNodes.set(event.target.id(),{x,y});
      localStorage.setItem(graphPositionsKey(),JSON.stringify([...movedGraphNodes]));
    });
  }

  const data = graphData(root,hasRoutes);
  const signature = JSON.stringify(data);
  if (signature === graphSignature) return;
  graphSignature = signature;
  graphLayoutData = data;
  const graphPositions = sitemapGraphPositions(data,graphDirection);
  const downward = graphDirection === "vertical";
  const wasEmpty = !routeGraph.nodes().length;
  const ids = new Set([...data.nodes,...data.edges].map(item => item.id));
  routeGraph.batch(() => {
    routeGraph.remove(routeGraph.elements().filter(element => !ids.has(element.id())));
    const occupied = routeGraph.nodes().map(node => node.position());
    for (const node of data.nodes) {
      const existing = routeGraph.getElementById(node.id);
      if (existing.length) {
        existing.data(node);
        continue;
      }
      const pinned = movedGraphNodes.get(node.id);
      const position = {...(pinned || graphPositions.get(node.id))};
      if (!pinned) {
        while (occupied.some(other => Math.abs(other.x - position.x) < 192 && Math.abs(other.y - position.y) < 40)) {
          if (downward) position.x += 224;
          else position.y += 64;
        }
      }
      occupied.push(position);
      routeGraph.add({group:"nodes",data:node,position,selectable:Boolean(node.routeId)});
    }
    for (const edge of data.edges) {
      if (!routeGraph.getElementById(edge.id).length) routeGraph.add({group:"edges",data:edge,selectable:false});
    }
  });
  if (wasEmpty && data.nodes.length) fitGraph();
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
  const width = Math.min(limits.width,Math.max(280,placement?.width ?? 592));
  const height = Math.min(limits.height,Math.max(200,placement?.height ?? Math.min(580,limits.height * .88)));
  const preferredTop = Math.max(graphDetailMargin,el("routes").getBoundingClientRect().top + 8);
  return {width,height,
    x:Math.max(graphDetailMargin,Math.min(limits.right - width,placement?.x ?? limits.right - width)),
    y:Math.max(graphDetailMargin,Math.min(limits.bottom - height,placement?.y ?? preferredTop))};
}

function positionGraphDetail() {
  const panel = el("route-inspector");
  if (!graphView || currentView !== "routes" || panel.hidden) return;
  for (const [name,value] of Object.entries(fitGraphDetail(graphDetailPlacement))) {
    panel.style.setProperty("--inspector-" + name,value + "px");
  }
}

function setGraphDetail(open, minimized = false) {
  el("route-inspector").hidden = graphView && !open;
  el("graph-detail-close").hidden = !graphView;
  el("graph-detail-minimize").hidden = !graphView;
  el("graph-detail-resize").hidden = !graphView;
  const restore = el("graph-detail-restore");
  restore.hidden = !graphView || !minimized;
  if (minimized) restore.textContent = "상세 열기 · " + el("route-title").textContent;
  const header = el("graph-detail-header");
  if (graphView) {
    header.tabIndex = 0;
    header.title = "드래그 또는 방향키로 상세창 이동";
  } else {
    header.removeAttribute("tabindex");
    header.removeAttribute("title");
  }
  positionGraphDetail();
}

function changeGraphDetail(start, dx, dy, resize) {
  if (resize) {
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

function graphDetailHandle(id, resize) {
  const handle = el(id);
  let gesture;
  handle.addEventListener("pointerdown",event => {
    if (!graphView || !event.isPrimary || event.button !== 0 || !resize && event.target.closest("button")) return;
    event.preventDefault();
    handle.focus({preventScroll:true});
    gesture = {id:event.pointerId,x:event.clientX,y:event.clientY,start:fitGraphDetail(graphDetailPlacement),moved:false};
    handle.setPointerCapture(event.pointerId);
  });
  handle.addEventListener("pointermove",event => {
    if (!gesture || gesture.id !== event.pointerId) return;
    const dx = event.clientX - gesture.x, dy = event.clientY - gesture.y;
    if (dx === 0 && dy === 0 && !gesture.moved) return;
    gesture.moved = true;
    changeGraphDetail(gesture.start,dx,dy,resize);
  });
  handle.addEventListener("lostpointercapture",event => {
    if (!gesture || gesture.id !== event.pointerId) return;
    if (gesture.moved) saveGraphDetail();
    gesture = null;
  });
  handle.addEventListener("keydown",event => {
    if (!graphView || event.target !== handle) return;
    const steps = {ArrowLeft:[-16,0],ArrowRight:[16,0],ArrowUp:[0,-16],ArrowDown:[0,16]};
    const step = steps[event.key];
    if (!step) return;
    event.preventDefault();
    changeGraphDetail(fitGraphDetail(graphDetailPlacement),...step,resize);
    saveGraphDetail();
  });
}

function syncGraphMode() {
  document.body.classList.toggle("route-graph-wide",graphView && currentView === "routes");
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
  const query = el("route-query").value.trim().toLocaleLowerCase();
  const routes = sessionData.routes.filter(route => routeVisible(route) &&
    ((route.method || "미확인") + " " + route.path).toLocaleLowerCase().includes(query));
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
  if (graphView) {
    if (currentView === "routes") {
      renderGraph(root,Boolean(routes.length));
      updateSelection();
    }
    return;
  }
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
  if (routes.length) writeTree(output, root);
  else add(output, "p", query ? "검색 결과가 없습니다." : "관찰한 요청이나 경로가 아직 없습니다.");
  el("route-tree").replaceChildren(output);
  updateSelection();
}

function setPathView(graph) {
  graphView = graph;
  el("path-tree-view").setAttribute("aria-pressed",String(!graph));
  el("path-graph-view").setAttribute("aria-pressed",String(graph));
  el("route-tree").hidden = graph;
  el("route-graph").hidden = !graph;
  el("graph-controls").hidden = !graph;
  if (!graph) {
    el("graph-message").hidden = true;
    void leaveGraphFullscreen().catch(statusError);
  }
  el("tree-expand").hidden = el("tree-collapse").hidden = graph;
  el("routes").classList.toggle("graph-mode",graph);
  setGraphDetail(false);
  syncGraphMode();
  renderTree();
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

function renderExchange(record, prefix = "", range = null) {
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
    record.wire_request_headers ? "실제 전송 헤더" : "Chrome 관찰 헤더",
    labels[requestState], encodable ? "" : "압축 요청 본문 · 복사 불가",
    multipart ? "파일 업로드 본문 미확인 · 복사 불가" : ""].filter(Boolean).join(" · ");
  part("request-raw").textContent = rawMessage(record.method + " " + target + " HTTP/1.1",requestLines,requestText);
  part("request-copy").disabled = !encodable || multipart || !["available","none"].includes(requestState);

  const body = record.response_body;
  const bodyState = observedBodyState(body);
  const status = record.status ?? record.wire_status;
  const wireMatches = record.wire_status == null || record.wire_status === status;
  const responseHeaders = (wireMatches && record.wire_response_headers) || record.response_headers;
  const responseLines = messageHeaders(responseHeaders,[...framing,"content-encoding"]);
  const hasBody = record.method !== "HEAD" && ![204,205,304].includes(status) && status >= 200;
  const responseText = hasBody ? body.text ?? "" : "";
  if (hasBody && bodyState === "available") responseLines.push("Content-Length: " + new TextEncoder().encode(responseText).length);
  part("response-meta").textContent = [responseStatus(record),status ? labels[bodyState] : "응답 미수집"].join(" · ");
  const head = status ? rawMessage(["HTTP/1.1",status,record.status_phrase || ""].join(" "),responseLines,"") : "";
  part("response-copy").disabled = !status;
  return renderSourceText(part("response-raw"),head,status ? responseText : "",range);
}

function renderSourceText(output, head, text, range) {
  if (range && range[0] >= 0 && range[1] > range[0] && range[1] <= text.length) {
    const mark = document.createElement("mark");
    mark.className = "source-mark";
    mark.textContent = text.slice(...range);
    output.replaceChildren(head + text.slice(0,range[0]),mark,text.slice(range[1]));
    return mark;
  }
  output.textContent = head + text;
  return null;
}

async function copyExchange(prefix, side) {
  const raw = el(prefix + side + "-raw");
  const feedback = el(prefix + "copy-status");
  feedback.textContent = "";
  try {
    await navigator.clipboard.writeText(raw.textContent);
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
  el("exchange-empty").textContent = message;
  el("exchange-empty").hidden = false;
}

async function renderDetail() {
  const site = siteId;
  const generation = ++detailGeneration;
  const route = selectedRoute();
  const detail = el("route-detail");
  detail.hidden = !route;
  el("route-title").textContent = route ? (route.method || "미확인") + " " + route.path : "경로를 선택하세요";
  if (!route) {
    reviewContext = null;
    if (graphView) setGraphDetail(false);
    return;
  }
  if (!route.records.some(row => row.id === recordId)) recordId = route.records[0]?.id || "";
  const captured = route.records.find(row => row.id === recordId);
  const showSaved = !captured && route.archived;
  el("live-controls").hidden = !route.captures.length;
  el("saved-evidence").hidden = !showSaved;
  if (showSaved && reviewContext?.path !== siteURL() + "/routes/" + route.saved_id) {
    el("saved-positions").replaceChildren();
    el("saved-statuses").textContent = "불러오는 중";
  }
  void reviewFor(route,showSaved);
  const records = route.records.map(row => [row.id, [
    row.failed ? "요청 실패" : row.wire_status != null ? "HTTP " + row.wire_status : observedStatus(row),
    new Date(row.at).toLocaleTimeString(), row.url,
  ].join(" · ")]);
  updateOptions("requests", records.length ? records : [["","선택할 HTTP 기록 없음"]], recordId);
  el("requests").disabled = !captured;
  el("evidence").hidden = !evidenceOpen || !route.captures.length;
  el("find-js").textContent = evidenceOpen ? "JS 근거 접기" : "JS 근거 펼치기";
  el("find-js").setAttribute("aria-expanded",String(evidenceOpen));
  el("route-fields").replaceChildren();
  if (!captured) {
    showExchangeUnavailable(isObservedRoute(route) ?
      "원문 보관 종료 · 저장된 경로와 관찰 상태를 확인할 수 있습니다." :
      "요청 미관찰 · 이 경로의 실제 HTTP 요청이 수집되지 않았습니다.");
  } else {
    el("exchange-empty").hidden = true;
    el("exchange").hidden = false;
    if (latestDetail?.id !== captured.id) loadExchange("");
    let record;
    try {
      record = latestDetail?.id === captured.id ? latestDetail :
        await load(sessionURL(captured.session) + "/records/" + captured.id);
    } catch (error) {
      if (!isActive(site,generation,detailGeneration)) return;
      showExchangeUnavailable(error.status === 404 ? "원문 보관 종료 · 선택한 요청의 원문을 더 이상 조회할 수 없습니다." :
        "원문 조회 실패 · " + error.message);
      return;
    }
    if (!isActive(site,generation,detailGeneration)) return;
    latestDetail = record;
    renderExchange(record);
    for (const field of record.fields.filter(entry => entry.names.length)) {
      add(el("route-fields"), "p", field.kind + " · " + field.names.join(", ") + " · " + field.source);
    }
  }
  if (evidenceOpen && route.captures.length) void renderEvidence(site,generation,route,captured).catch(error => {
    if (isActive(site,generation,detailGeneration)) statusError(error);
  });
}

async function renderEvidence(site,generation,route,captured) {
  const host = el("evidence-list");
  const candidates = captured ? [{session:captured.session,path:"/records/" + captured.id}] :
    route.captures.map(session => ({session,path:"/routes/" + route.id}));
  const lists = await Promise.all(candidates.map(async ({session,path}) => {
    try {
      return (await load(sessionURL(session) + path + "/references")).map(entry => ({...entry,session}));
    } catch (error) {
      if (error.status === 404) return [];
      throw error;
    }
  }));
  if (!isActive(site,generation,detailGeneration)) return;
  const results = lists.flat();
  host.replaceChildren();
  const frames = captured ? latestDetail?.initiator || [] : [];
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
  if (sessionData.assets.some(asset => asset.status === "PENDING")) add(host,"p","JS 분석 대기");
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
  const assets = sessionData.assets.filter(asset => asset.status === "OK" && !asset.archived);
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
  jsPath = scriptPath(captured || item);
  jsRecord = item.asset;
  jsFocus = item;
  el("js-query").value = "";
  setView("scripts");
}

async function openRuntimeSource(frame, captured, index) {
  const site = siteId;
  const generation = ++previewGeneration;
  const reading = () => isActive(site,generation,previewGeneration) && currentView === "routes" && recordId === captured.id;
  try {
    const source = await load(sessionURL(captured.session) + "/records/" + captured.id + "/initiators/" + index);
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

function renderJsReferences(entries, captured) {
  const host = el("js-references");
  host.replaceChildren();
  if (!entries.length) add(host,"p","이 파일에서 확인한 경로가 없습니다.");
  const observed = new Map();
  for (const route of sessionData.routes.filter(isObservedRoute)) {
    if (!observed.has(route.path)) observed.set(route.path,[]);
    observed.get(route.path).push(route);
  }
  for (const entry of entries) {
    const ref = {...entry,session:captured.session,archived:captured.archived};
    const row = renderPosition(host,ref,[labels[ref.kind],ref.method].filter(Boolean).join(" · "));
    const matches = ref.origin === siteOrigin ? (observed.get(ref.path) || []).filter(route =>
      !ref.method || ref.method === route.method) : [];
    for (const match of matches) {
      button(row,"HTTP 관찰 · " + match.method,() => {
        setView("routes");
        pickRoute(match.id);
      });
    }
    if (!matches.length && ref.path && !ref.dynamic) add(row,"span","이 지도에서 HTTP 미관찰","tag");
    if (!matches.length && ref.dynamic) add(row,"span","실행 시 주소 확인 필요","tag");
  }
}

function sourcePointRange(text, point) {
  if (typeof text !== "string") return null;
  const lineBreaks = /\r\n|[\n\r\u2028\u2029]/g;
  for (let line = 1; line < point.line; line++) {
    if (!lineBreaks.exec(text)) return null;
  }
  const offset = lineBreaks.lastIndex + point.column - 1;
  if (offset >= (lineBreaks.exec(text)?.index ?? text.length)) return null;
  return [offset,offset + (text.codePointAt(offset) > 0xffff ? 2 : 1)];
}

function showJsExchange(record, captured, focus) {
  const range = focus?.runtime ? sourcePointRange(record.response_body.text,focus) : focus?.range;
  let mark;
  if (captured.archived) {
    const body = record.response_body;
    el("js-response-meta").textContent = "저장된 JS 소스 · " + labels[observedBodyState(body)];
    el("js-response-copy").disabled = body.text == null;
    mark = renderSourceText(el("js-response-raw"),"",body.text ?? "",range);
  } else {
    mark = renderExchange(record,"js-",range);
  }
  const message = el("js-position-message");
  message.hidden = !focus?.runtime || Boolean(mark);
  message.textContent = message.hidden ? "" : "캡처한 JS 응답 본문에서 이 위치를 확인할 수 없습니다.";
  if (mark) mark.scrollIntoView({block:"center",inline:"nearest"});
  jsLoaded = {id:captured.id,session:captured.session,archived:captured.archived,record,focus};
}

async function renderJsDetail() {
  const site = siteId;
  const generation = ++jsGeneration;
  const records = sessionData.scripts.filter(row => scriptPath(row) === jsPath).sort((a,b) => b.at - a.at);
  const selected = records.find(row => row.id === jsRecord && (!jsFocus || row.session === jsFocus.session));
  const captured = selected || (!jsFocus ? records[0] : null);
  el("js-title").textContent = jsPath || "JS 파일을 선택하세요";
  el("js-detail").hidden = !captured;
  if (!captured) {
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
  el("js-open-strings").disabled = captured.archived || asset?.status !== "OK";
  el("js-open-strings").onclick = () => openStrings("",captured.asset);
  el("js-request-raw").closest("section").hidden = Boolean(captured.archived);
  try {
    const cached = jsLoaded?.id === captured.id && jsLoaded?.session === captured.session && jsLoaded?.archived === captured.archived;
    if (!cached) {
      loadExchange("js-");
      el("js-position-message").hidden = true;
      el("js-references").replaceChildren();
      el("js-candidates").hidden = true;
    } else if (jsLoaded.focus !== focus) showJsExchange(jsLoaded.record,captured,focus);
    const base = sessionURL(captured.session);
    const [record,refs] = await Promise.all([
      cached ? jsLoaded.record : load(captured.archived ? siteURL() + "/scripts/" + captured.id : base + "/records/" + captured.id),
      !captured.archived && asset?.status === "OK" ? load(base + "/scripts/" + captured.asset + "/references") : [],
    ]);
    if (!isActive(site,generation,jsGeneration) || currentView !== "scripts") return;
    if (!cached) showJsExchange(record,captured,focus);
    renderJsReferences(captured.archived ? record.references : refs,captured);
    const sensitive = captured.archived ? record.sensitive.map(item => ({...item,session:captured.session,archived:true})) :
      sessionData.sensitive.filter(item => item.session === captured.session && item.asset === captured.asset);
    el("js-candidates").hidden = !sensitive.length;
    el("js-sensitive").replaceChildren();
    for (const item of sensitive) {
      const row = renderPosition(el("js-sensitive"),item,labels[item.kind]);
      if (item.reason) add(row,"span",item.reason);
    }
  } catch (error) {
    if (!isActive(site,generation,jsGeneration) || currentView !== "scripts") return;
    if (error.status !== 404) throw error;
    el("js-detail").hidden = true;
    el("js-status").textContent = (focus ? formatLocation(focus) + " · " : "") + "원문 보관 시간이 지났습니다.";
  }
}

function stringFilters() {
  return {query:el("string-query").value,asset:stringAsset};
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
  if (stringLoading || currentView !== "strings" || !siteSessions.length) return;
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

function setView(view) {
  currentView = view;
  for (const node of el("views").querySelectorAll("[data-view]")) {
    node.setAttribute("aria-pressed", String(node.dataset.view === view));
    el(node.dataset.view).hidden = node.dataset.view !== view;
  }
  syncGraphMode();
  positionGraphDetail();
  if (view !== "routes") void leaveGraphFullscreen().catch(statusError);
  closePreview();
  if (view === "strings" && stringOffset === 0) void renderStrings().catch(statusError);
  if (view === "scripts") {
    renderJsTree();
    void renderJsDetail().catch(statusError);
  }
  if (view === "routes") {
    if (graphView) renderTree();
    void renderDetail().catch(statusError);
  }
}

function changeSite(id, origin = "") {
  siteId = id;
  siteOrigin = origin;
  siteSessions = [];
  sessionData = {routes:[],assets:[],scripts:[],sensitive:[]};
  reviewContext = null;
  mapRevision = -1;
  archiveRevision = null;
  routeId = "";
  setGraphDetail(false);
  recordId = "";
  latestDetail = null;
  jsPath = jsRecord = "";
  jsFocus = jsLoaded = null;
  jsGeneration++;
  el("js-query").value = "";
  evidenceOpen = false;
  closePreview();
  stringAsset = null;
  el("string-query").value = "";
  resetStrings();
  el("workspace").hidden = true;
}

function combineMaps(archived, captures) {
  const savedRoutes = new Map(archived.routes.map(route => [route.id,route]));
  const covered = new Set();
  const routes = new Map();
  const data = {routes:[],assets:[],scripts:[],sensitive:[]};
  const live = new Set(captures.map(([sid]) => sid));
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
      combined.sources = [...new Set([...combined.sources,...route.sources,...(stored?.sources || [])])];
      covered.add(route.saved_id);
    }
  }
  for (const route of routes.values()) {
    route.records.sort((a,b) => b.at - a.at);
    data.routes.push(route);
  }
  for (const route of archived.routes) {
    if (!covered.has(route.id)) data.routes.push({...route,captures:[],archived:true});
  }
  return data;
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
    const choices = new Map();
    for (const item of live.filter(item => item.project === projectId)) {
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
    el("empty-project").hidden = !!projectId;
    el("empty-capture").hidden = !projectId;
    const capture = selection?.live.find(item => item.state === "active") || selection?.live[0];
    const captureStatus = capture ? labels[capture.state] + " · 수집 " + capture.record_count + "건"
      + (capture.omitted ? " · 누락 " + capture.omitted + "건" : "")
      + (capture.analyzing ? " · JS 분석 중" : "")
      + (capture.archive_error ? " · JS 근거 저장 실패" : "")
      : selection ? "보관된 경로와 검토 근거" : "";
    el("status").textContent = [captureStatus,saved.error?.message,projectList.error?.message].filter(Boolean).join(" · ");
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
    const retainedIds = retained.map(([id]) => id);
    if (siteSessions.join() !== retainedIds.join()) resetStrings();
    siteSessions = retainedIds;
    sessionData = combineMaps(archived || {routes:[]},retained);
    if (previousRoute && !selectedRoute()) {
      const replacement = sessionData.routes.find(route => route.saved_id === previousRoute.saved_id && routeVisible(route));
      routeId = replacement?.id || "";
    }
    archiveRevision = selection.saved?.revision ?? null;
    mapRevision = revision;
    el("workspace").hidden = false;
    el("live-strings").hidden = !siteSessions.length;
    el("saved-strings-info").hidden = Boolean(siteSessions.length);
    updateStringAssets();
    renderTree();
    if (currentView === "scripts") {
      renderJsTree();
      void renderJsDetail().catch(statusError);
    }
    if (currentView === "strings" && (stringOffset === 0 || nearStringEnd())) void renderStrings().catch(statusError);
    if (currentView === "routes") void renderDetail().catch(statusError);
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
  localStorage.setItem("chrome-map-project",id);
  const url = new URL(location.href);
  url.searchParams.set("project",id);
  history.replaceState(null,"",url);
  changeSite("");
  void refresh();
}

el("projects").addEventListener("change",() => chooseProject(el("projects").value));
el("project-form").addEventListener("submit",async event => {
  event.preventDefault();
  const input = el("project-name");
  try {
    const created = await load(projectsApi,{name:input.value});
    input.value = "";
    el("project-feedback").textContent = created.name + " 프로젝트를 만들었어요.";
    chooseProject(created.id);
  } catch (error) {
    el("project-feedback").textContent = error.message;
  }
});

el("project-delete").addEventListener("click",async () => {
  const project = el("projects").selectedOptions[0];
  if (!project || deletingProject) return;
  if (!window.confirm(project.text + " 프로젝트의 저장 지도, 검토 메모, 캡처 세션을 삭제할까요?")) return;
  deletingProject = true;
  el("project-delete").disabled = true;
  try {
    await load(projectsApi + "/" + encodeURIComponent(project.value),undefined,"DELETE");
    el("project-feedback").textContent = project.text + " 프로젝트를 삭제했어요.";
    if (projectId === project.value) {
      const next = [...el("projects").options].find(item => item.value !== project.value);
      chooseProject(next?.value || "");
    }
  } catch (error) {
    el("project-feedback").textContent = error.message;
  } finally {
    deletingProject = false;
    void refresh();
  }
});

el("sites").addEventListener("change", () => {
  const option = el("sites").selectedOptions[0];
  if (!option) return;
  localStorage.setItem("chrome-map-site:" + projectId,option.value);
  changeSite(option.value,option.text);
  void refresh();
});
el("path-tree-view").addEventListener("click",() => setPathView(false));
el("path-graph-view").addEventListener("click",() => setPathView(true));
el("graph-detail-close").addEventListener("click",() => setGraphDetail(false));
el("graph-detail-minimize").addEventListener("click",() => {
  setGraphDetail(false,true);
  el("graph-detail-restore").focus();
});
el("graph-detail-restore").addEventListener("click",() => {
  setGraphDetail(true);
  el("graph-detail-header").focus({preventScroll:true});
});
graphDetailHandle("graph-detail-header",false);
graphDetailHandle("graph-detail-resize",true);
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
  if (graphView && currentView === "routes") routeGraph?.resize();
}).observe(el("route-graph"));
el("route-query").addEventListener("input",renderTree);
el("show-js-routes").addEventListener("change",() => {
  renderTree();
  void renderDetail().catch(statusError);
});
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
  el("evidence-list").replaceChildren();
  void renderDetail().catch(statusError);
});
el("find-js").addEventListener("click", () => {
  evidenceOpen = !evidenceOpen;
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
el("string-asset").addEventListener("change", () => {
  stringAsset = el("string-asset").value || null;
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

const divider = el("route-divider");
const dividerMin = Number(divider.getAttribute("aria-valuemin"));
const dividerMax = Number(divider.getAttribute("aria-valuemax"));
function setRouteWidth(value) {
  const width = Math.max(dividerMin,Math.min(dividerMax,Math.round(value)));
  el("workspace").style.setProperty("--route-width",width + "%");
  divider.setAttribute("aria-valuenow",String(width));
}
function saveRouteWidth() {
  localStorage.setItem("chrome-map-route-width",divider.getAttribute("aria-valuenow"));
}
setRouteWidth(Number(localStorage.getItem("chrome-map-route-width")) || 34);
divider.addEventListener("pointerdown",event => {
  if (event.button !== 0) return;
  divider.setPointerCapture(event.pointerId);
  document.body.classList.add("resizing-routes");
});
divider.addEventListener("pointermove",event => {
  if (!divider.hasPointerCapture(event.pointerId)) return;
  const bounds = el("routes").getBoundingClientRect();
  setRouteWidth((event.clientX - bounds.left) / bounds.width * 100);
});
divider.addEventListener("lostpointercapture",() => {
  document.body.classList.remove("resizing-routes");
  saveRouteWidth();
});
divider.addEventListener("keydown",event => {
  const direction = {ArrowLeft:-2,ArrowRight:2};
  if (!(event.key in direction)) return;
  event.preventDefault();
  setRouteWidth(Number(divider.getAttribute("aria-valuenow")) + direction[event.key]);
  saveRouteWidth();
});
mountExchange(el("exchange"),"");
mountExchange(el("js-exchange"),"js-");
void refresh();
setInterval(refresh,2000);
