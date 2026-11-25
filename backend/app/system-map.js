"use strict";
const el=id=>document.getElementById(id);
const roleNames={guest:"비로그인",member:"일반 사용자",admin:"관리자"};
let roleOffset=0;
const kindLabels={PROJECT:"프로젝트",ORIGIN:"Origin",FEATURE:"기능",PAGE:"화면",UI_ACTION:"동작",
  BROWSER_REQUEST:"브라우저 요청",FLOW_OBSERVATION:"HTTP 관찰",FLOW_CANDIDATE:"Flow 후보",
  ENDPOINT:"API",PARAMETER:"파라미터",JS_ASSET:"JS 파일",JS_FUNCTION:"JS 함수",PATH_CANDIDATE:"경로 후보"};
const stateLabels={OBSERVED:"관찰",STATIC:"코드상 참조",SUGGESTED:"후보·시간 연관",
  MANUAL_VERIFIED:"사용자 확인",MATCHED:"자동 연결",AMBIGUOUS:"확인 필요",REJECTED:"거부",STALE:"과거·원본 부재",
  UNMATCHED:"미연결",STALE_REVIEW:"이전 판단",UNPROCESSED:"연결 계산 대기"};
const edgeLabels={FEATURE_HAS_PAGE:"기능의 화면",PAGE_HAS_ACTION:"화면의 동작",VIEW_HAS_OBSERVED_REQUEST:"세션 요청 관찰",
  ACTION_TO_API:"동작과 시간상 연관된 API",VIEW_TO_API:"화면에서 관찰한 API",
  BROWSER_REQUEST_MATCHES_GORI_FLOW:"브라우저 → Gori",ACTION_TEMPORALLY_ASSOCIATED_WITH_REQUEST:"클릭과 시간상 연관",
  MANUAL_VERIFIED_LINK:"사용자 확인 연결",BROWSER_REQUEST_HAS_CANDIDATE:"Gori 후보",
  FLOW_OBSERVES_ENDPOINT:"Flow가 관찰한 API",JS_ASSET_CONTAINS_FUNCTION:"JS 파일의 함수",
  FUNCTION_CALLS_FUNCTION:"함수 호출",FUNCTION_REFERENCES_PATH:"함수가 참조한 경로",
  JS_REFERENCES_PATH:"JS가 참조한 경로",CANDIDATE_MATCHES_ENDPOINT:"경로와 API 대조",ENDPOINT_HAS_PARAMETER:"API 파라미터"};
const fieldLabels={browser_event_id:"브라우저 이벤트 ID",browser_event:"브라우저 이벤트 ID",click:"클릭 이벤트 ID",
  request:"요청 이벤트 ID",fid:"Flow ID",flow_id:"Flow ID",gen:"세대",generation:"세대",source:"출처",
  file:"번들 파일",line:"줄",column:"열",original:"원본 위치",sha256:"JS SHA-256",map_flow_id:"소스맵 Flow ID",
  status:"HTTP 상태",score:"비교 점수",delta_ms:"시간 차이(ms)",compared:"비교 조건",origin:"Origin",
  id:"근거 ID",flow:"Gori Flow",state:"상태",path:"경로",endpoint_id:"Endpoint ID",at:"기록 시각",
  observations:"HTTP 관찰 건수",parameters:"파라미터",responses:"최근 HTTP 상태",gori_flows:"최근 Gori Flow ID",resource:"리소스 유형"};
const layer={PROJECT:0,ORIGIN:1,FEATURE:2,PAGE:3,UI_ACTION:4,BROWSER_REQUEST:5,FLOW_OBSERVATION:6,
  FLOW_CANDIDATE:6,ENDPOINT:7,PARAMETER:8,JS_ASSET:2,JS_FUNCTION:3,PATH_CANDIDATE:5};
let graph,dataset={nodes:[],edges:[],tree:[]},display=dataset,offset=0,revision=0;
let activitySignature, activityRows, activityBusy=false, selectedRequest, refreshSelected, focusedEndpoint;
const base=()=>"/api/v1/projects/"+encodeURIComponent(el("project").value);
function add(parent,tag,text){
  const node=document.createElement(tag);
  if(text!==undefined) node.textContent=text;
  parent.append(node);
  return node;
}
async function request(url,options){
  const response=await fetch(url,options);
  if(!response.ok) throw Error("요청 실패 "+response.status);
  return response.json();
}
async function show(work){
  try{await work()}catch(error){el("status").textContent=error.message;}
}
function value(v){
  if(v===null || v===undefined) return "—";
  if(Array.isArray(v)) return v.join(", ");
  if(typeof v==="object"){
    if(v.type==="gori_flow") return "#"+v.id+" · 세대 "+v.gen+" · "+v.source;
    if(v.file && v.line) return v.file+":"+v.line+":"+v.column;
    return Object.entries(v).map(([k,x])=>(fieldLabels[k]||k)+" "+value(x)).join(" · ");
  }
  return String(v);
}
function facts(parent, fields){
  const dl=add(parent,"dl");
  for(const [key,v] of Object.entries(fields)){
    if(key==="type") continue;
    add(dl,"dt",fieldLabels[key]||key);
    add(dl,"dd",value(v));
  }
}
function evidence(edge){
  const target=el("evidence");
  refreshSelected=null;
  target.replaceChildren();
  add(target,"strong",edgeLabels[edge.kind]||edge.kind);
  if(edge.observations>1) add(target,"p","표시 범위에서 "+edge.observations+"건 관찰");
  add(target,"p",(stateLabels[edge.verification_state]||edge.verification_state)+" · "+edge.provenance);
  facts(target, edge.evidence_ref);
  if(edge.first_seen) add(target,"p","관찰 "+value(edge.first_seen)+" · 버전 "+edge.source_version);
  const file=edge.evidence_ref.flow || (edge.evidence_ref.type==="gori_flow"?edge.evidence_ref:null);
  if(file) {
    const btn=add(target,"button","Flow ID 복사");
    btn.onclick=()=>show(async()=>{await navigator.clipboard.writeText(String(file.id));btn.textContent="복사됨";});
    add(target,"code",`gori run show ${file.id} --project <Gori 프로젝트명> --headers-only`);
  }
  if(edge.endpoint) add(target,"button","API 근거 보기").onclick=()=>focus(edge.endpoint);
}
function evidenceButton(parent, edge, label){
  const button=add(parent,"button",label);
  button.className="edge";
  button.onclick=()=>selectEdge(edge);
}
const referenceKinds={STATIC_REFERENCE:"코드상 API 호출",COMMENT_ONLY:"주석 참조",GORI_REFERENCE:"Gori 경로 참조",
  NAVIGATION:"화면 이동 링크",DYNAMIC_UNRESOLVED:"동적 주소 미해결",UNANALYZED:"분석 대기",PARSE_ERROR:"파싱 실패",
  TRUNCATED:"크기 제한",SOURCE_CHANGED:"Gori 원본 변경",ANALYZER_ERROR:"분석기 오류",UNAVAILABLE:"본문 미확보"};
const reviewStates={UNREVIEWED:"미검토",IN_REVIEW:"검토 중",REVIEWED:"검토 완료"};
function referenceLocation(item){
  const file=item.raw_file_unavailable?"Gori 경로 미확보 · Flow #"+item.flow:item.file;
  const location=file+(item.line?":"+item.line+":"+item.column:"");
  return [referenceKinds[item.kind]||item.kind,location,item.function?item.function+"()":"",
    item.library,item.path,item.original?value(item.original):""].filter(Boolean).join(" · ");
}
function showReference(panel, ref){
  if(!ref){
    add(panel,"p","대조된 JS 근거가 없습니다.");
    return;
  }
  add(panel,"p",ref.last_seen?"프로젝트 HTTP 관찰 · 최근 "+ref.last_seen:"프로젝트 HTTP 미관찰");
  if(ref.session_observed!==null) add(panel,"p",ref.session_observed?"선택 세션 요청 관찰":"선택 세션 요청 미관찰");
  for(const item of ref.evidence){
    add(panel,"p",referenceLocation(item));
    if(item.sensitive_count && item.source){
      const link=add(panel,"a","이 JS 파일의 민감정보 노출 후보 "+item.sensitive_count+"건");
      link.href="/javascript?"+new URLSearchParams({project:el("project").value,source:item.source,fid:item.flow});
    }
  }
  if(ref.evidence.some(item=>item.kind==="STATIC_REFERENCE")) add(panel,"p","코드상 참조 · 이번 탐색의 함수 실행 미확인");
  if(ref.evidence_changed){
    const previous=add(panel,"details");
    add(previous,"summary","검토 이후 근거 변경 · 이전 근거");
    for(const item of ref.previous_evidence) add(previous,"p",referenceLocation(item));
  }
  const label=add(panel,"label","API 검토 상태");
  const field=add(label,"select");
  field.replaceChildren(...Object.entries(reviewStates).map(([key,name])=>new Option(name,key)));
  field.value=ref.review;
  const noteLabel=add(panel,"label","점검 메모");
  const input=add(noteLabel,"textarea");
  input.maxLength=1000;
  input.value=ref.note||"";
  const save=add(panel,"button","메모 저장");
  const notice=add(panel,"p");
  function persist(includeNote){
    return show(async()=>{
      const root=base(),previous=ref.review;
      field.disabled=save.disabled=true;
      const body={state:field.value};
      if(includeNote) body.note=input.value;
      try{
        const saved=await request(root+"/map/references/"+ref.key,{method:"PATCH",headers:{"Content-Type":"application/json",
          "X-Webmap-Action":"review"},body:JSON.stringify(body)});
        ref.review=saved.state;
        if(includeNote) ref.note=input.value=saved.note;
        notice.textContent="저장됨";
      }catch(error){
        field.value=previous;
        throw error;
      }finally{field.disabled=save.disabled=false;}
    });
  }
  field.onchange=()=>persist(false);
  save.onclick=()=>persist(true);
}
function inspectAction(node, side){
  const panel=add(side,"div");
  let rendered;
  refreshSelected=async()=>{
    const root=base(),session=el("session").value;
    const action=await request(root+"/map/actions/"+encodeURIComponent(session)+"/"+encodeURIComponent(node.facts.browser_event_id));
    if(!panel.isConnected) return;
    const state=JSON.stringify(action);
    if(rendered===state) return;
    rendered=state;
    panel.replaceChildren();
    if(!action.requests.length) add(panel,"p","시간상 연관된 요청이 없습니다.");
    for(const item of action.requests){
      const section=add(panel,"section");
      add(section,"h3",(item.method||"?")+" "+item.path);
      add(section,"p","클릭과 시간상 연관 · "+(stateLabels[item.state]||item.state));
      if(item.flow) add(section,"p","Gori Flow #"+item.flow.id+" · HTTP "+(item.flow.status??"미완료")+(item.flow.stale?" · 원본 과거·부재":""));
      else add(section,"p","연결된 Gori Flow 없음");
      showReference(section,item.ref);
    }
  };
  show(refreshSelected);
}
function inspect(node){
  const side=el("evidence");
  refreshSelected=null;
  side.replaceChildren();
  add(side,"strong",kindLabels[node.kind]+" · "+node.label);
  facts(side,node.facts);
  if(node.kind==="UI_ACTION") inspectAction(node,side);
  if(node.facts.review_key){
    const panel=add(side,"div");
    show(async()=>{
      const session=el("session").value,params=new URLSearchParams();
      if(session) params.set("session",session);
      const data=await request(base()+"/map/references/"+node.facts.review_key+"?"+params);
      if(panel.isConnected) showReference(panel,data);
    });
  }
  const links=dataset.edges.filter(e=>e.source===node.id||e.target===node.id);
  const summary=add(side,"div");
  if(node.facts.endpoint_id) {
    refreshSelected=async()=>{
      const root=base(),data=await request(root+"/endpoints/"+node.facts.endpoint_id);
      if(root!==base()||!summary.isConnected) return;
      const flows=data.recent_evidence.filter(x=>!x.missing && x.gen===data.generation);
      summary.replaceChildren();
      facts(summary,{observations:data.observations,parameters:data.parameters.map(x=>x.location+"."+x.name),
        responses:[...new Set(flows.map(x=>x.status).filter(x=>x!==null))],gori_flows:flows.slice(0,10).map(x=>"#"+x.fid)});
      if(data.openapi_sample){
        const schema=add(summary,"details");
        add(schema,"summary","OpenAPI 관찰 기반 스키마");
        add(schema,"p",data.openapi_sample.match==="TEMPLATE"?"템플릿 경로 후보":"경로·Method 일치");
        add(schema,"pre",JSON.stringify(data.openapi_sample.payload,null,2));
      }
    };
    show(refreshSelected);
  }
  for(const edge of links){
    const ref=edge.evidence_ref;
    const label=edgeLabels[edge.kind]||edge.kind;
    const detail=ref.file?ref.file+":"+ref.line:ref.type==="gori_flow"?"Gori Flow #"+ref.id:stateLabels[edge.verification_state]||edge.verification_state;
    evidenceButton(side,edge,label+" · "+detail);
  }
}
function selectEdge(edge){
  if(graph){graph.elements().unselect();graph.getElementById(edge.id).select();}
  evidence(edge);
}
function focus(id){
  const node=dataset.nodes.find(n=>n.id===id);
  if(!node) return;
  if(graph){const selected=graph.getElementById(id);graph.elements().unselect();if(selected.length){selected.select();graph.center(selected);}}
  inspect(node);
}
function featureRows(){
  const nodes=new Map(dataset.nodes.map(node=>[node.id,node]));
  const filtered=dataset.tree.filter(row=>{
    const resource=nodes.get(row.request_node)?.facts.resource;
    return !["script","stylesheet","image","font","media"].includes(resource);
  });
  return el("graph-mode").value==="feature"?filtered:dataset.tree;
}
function featureGraph(rows){
  const nodes=new Map(),edges=new Map();
  const byId=new Map(dataset.nodes.map(node=>[node.id,node]));
  const representatives=new Map();
  function keep(id,key=id){
    if(!id) return null;
    if(!representatives.has(key)) representatives.set(key,id);
    const representative=representatives.get(key);
    nodes.set(representative,byId.get(representative));
    return representative;
  }
  function connect(source,target,kind,state,ref,endpoint){
    if(!source||!target) return;
    const id=JSON.stringify([source,target,kind]);
    if(!edges.has(id)) edges.set(id,{id,source,target,kind,verification_state:state,
      provenance:"선택한 세션",evidence_ref:ref,endpoint,observations:0});
    if(endpoint) edges.get(id).observations++;
  }
  for(const row of rows){
    const feature=keep(row.feature_node);
    const page=keep(row.page_node,JSON.stringify([feature,row.page]));
    const action=keep(row.action_node,JSON.stringify([page||feature,row.action==="클릭"?row.action_node:row.action]));
    const target=keep(row.endpoint_node||row.request_node);
    const req=byId.get(row.request_node);
    const connection=dataset.edges.find(edge=>edge.target===row.request_node &&
      ["ACTION_TEMPORALLY_ASSOCIATED_WITH_REQUEST","VIEW_HAS_OBSERVED_REQUEST"].includes(edge.kind));
    connect(feature,page,"FEATURE_HAS_PAGE","OBSERVED",byId.get(page)?.facts);
    connect(page||feature,action,"PAGE_HAS_ACTION","OBSERVED",byId.get(action)?.facts);
    const state=action?"SUGGESTED":row.endpoint_node && req.facts.state!=="MANUAL_VERIFIED" ? req.facts.state:"OBSERVED";
    const kind=action?(row.endpoint_node?"ACTION_TO_API":"ACTION_TEMPORALLY_ASSOCIATED_WITH_REQUEST")
      :row.endpoint_node?"VIEW_TO_API":"VIEW_HAS_OBSERVED_REQUEST";
    connect(action||page||feature,target,kind,
      state,connection?.evidence_ref||req.facts,row.endpoint_node);
  }
  return {nodes:[...nodes.values()],edges:[...edges.values()]};
}
function drawGraph(preserve=false){
  const viewport=preserve&&graph?{pan:{...graph.pan()},zoom:graph.zoom(),
    selected:graph.$(":selected").map(x=>x.id()),positions:new Map(graph.nodes().map(n=>[n.id(),{...n.position()}]))}:null;
  graph?.destroy();graph=null;
  el("graph").replaceChildren();
  if(typeof cytoscape!=="function"){
    add(el("graph"),"p","그래프 라이브러리가 없습니다. npm --prefix backend ci 실행 후 다시 여세요.");
    return;
  }
  const compact=Boolean(el("session").value && dataset.tree.length && el("graph-mode").value==="feature");
  display=compact?featureGraph(featureRows()):dataset;
  if(!display.nodes.length){
    add(el("graph"),"p","현재 범위에 표시할 기능 흐름이 없습니다.");
    return;
  }
  const compactLayers={FEATURE:0,PAGE:1,UI_ACTION:2,ENDPOINT:3,BROWSER_REQUEST:3};
  const offsets=new Map();
  const occupied=new Set(display.nodes.map(n=>viewport?.positions.get(n.id)).filter(Boolean)
    .map(pos=>pos.x+":"+pos.y));
  graph=cytoscape({
    container:el("graph"),minZoom:.15,maxZoom:2,
    elements:[
      ...display.nodes.map(n=>{
        const row=(compact?compactLayers:layer)[n.kind]??0;
        let position=viewport?.positions.get(n.id);
        if(!position){
          let column=offsets.get(row)||0;
          while(occupied.has(column*235+":"+row*100)) column++;
          offsets.set(row,column+1);
          position={x:column*235,y:row*100};
        }
        return {group:"nodes",data:{id:n.id,label:n.label,kind:n.kind},position};
      }),
      ...display.edges.map(e=>({group:"edges",data:{...e,label:edgeLabels[e.kind]||""}}))
    ],
    layout:{name:"preset",fit:!viewport,padding:28},
    style:[
      {selector:"node",style:{"label":"data(label)","text-valign":"center","text-halign":"center","text-wrap":"ellipsis","text-max-width":174,
        "background-color":"#e4eff3","border-width":1,"border-color":"#658899","width":190,"height":38,"shape":"round-rectangle","font-size":13,"color":"#173044"}},
      {selector:'node[kind="ENDPOINT"]',style:{"background-color":"#dbf0df","border-color":"#4e8761"}},
      {selector:'node[kind="JS_ASSET"],node[kind="JS_FUNCTION"],node[kind="PATH_CANDIDATE"]',style:{"background-color":"#eee9f9","border-color":"#7e68a8"}},
      {selector:'node[kind="FLOW_CANDIDATE"]',style:{"background-color":"#fff3db","border-color":"#ba8a37"}},
      {selector:"edge",style:{"width":1.8,"line-color":"#557b8a","target-arrow-color":"#557b8a","target-arrow-shape":"triangle","curve-style":"bezier"}},
      {selector:'edge[verification_state="STATIC"]',style:{"line-style":"dotted","line-color":"#6651a1"}},
      {selector:'edge[verification_state="SUGGESTED"],edge[verification_state="MATCHED"],edge[verification_state="AMBIGUOUS"],edge[verification_state="STALE"],edge[verification_state="REJECTED"]',style:{"line-style":"dashed","line-color":"#996714"}},
      {selector:"node:selected",style:{"border-width":3,"border-color":"#005d7c"}},
      {selector:"edge:selected",style:{"width":4,"line-color":"#005d7c","label":"data(label)","font-size":12,"text-background-color":"white","text-background-opacity":1,"text-background-padding":"4px"}}
    ]
  });
  if(viewport){
    graph.viewport({zoom:viewport.zoom,pan:viewport.pan});
    for(const id of viewport.selected) graph.getElementById(id).select();
  }
  graph.on("tap","node",e=>inspect(dataset.nodes.find(n=>n.id===e.target.id())));
  graph.on("tap","edge",e=>evidence(display.edges.find(x=>x.id===e.target.id())));
}
function drawTree(){
  const tree=el("tree");
  tree.replaceChildren();
  if(!dataset.tree.length){
    const rows=dataset.nodes.filter(n=>["ENDPOINT","PATH_CANDIDATE","BROWSER_REQUEST"].includes(n.kind));
    if(!rows.length) add(tree,"p","표시할 항목이 없습니다.");
    for(const row of rows) add(tree,"button",row.label).onclick=()=>focus(row.id);
    return;
  }
  const folders=new Map();
  function group(parent, key, label){
    if(!folders.has(key)){
      const folder=add(parent,"details");
      folder.open=true;
      add(folder,"summary",label);
      folders.set(key,folder);
    }
    return folders.get(key);
  }
  const entries=new Set();
  for(const row of featureRows()){
    const feature=group(tree,JSON.stringify([row.feature]),row.feature);
    const page=group(feature,JSON.stringify([row.feature,row.page]),row.page||"화면 미확인");
    const action=group(page,JSON.stringify([row.feature,row.page,row.action]),row.action||"동작 미연결");
    if(row.action_node && !action.querySelector(".action-evidence")){
      const open=add(action,"button","동작 근거 보기");
      open.className="action-evidence";
      open.onclick=()=>focus(row.action_node);
    }
    const target=row.endpoint_node||row.request_node;
    const key=JSON.stringify([row.feature,row.page,row.action,target]);
    if(!entries.has(key)) add(action,"button",row.request).onclick=()=>focus(target);
    entries.add(key);
  }
  if(!entries.size) add(tree,"p","현재 범위에 표시할 기능 흐름이 없습니다.");
}
async function refresh(preserve=false){
  const token=++revision, root=base();
  const query=new URLSearchParams({category:el("category").value,q:el("search").value.trim(),offset});
  if(el("session").value) query.set("session",el("session").value);
  const graphQuery=new URLSearchParams(query);
  if(focusedEndpoint) graphQuery.set("focus",focusedEndpoint);
  const [data,overview,settings,changes]=await Promise.all([
    request(root+"/map/graph?"+graphQuery),request(root+"/map/overview?"+query),request(root+"/map/settings"),request(root+"/changes")
  ]);
  if(token!==revision) return;
  dataset=data;
  drawTree();drawGraph(preserve);
  if(!preserve) clearEvidence();
  el("clear-focus").hidden=!focusedEndpoint;
  el("prev").disabled=Boolean(focusedEndpoint)||offset===0;
  el("next").disabled=Boolean(focusedEndpoint)||!data.more;
  el("page").textContent=focusedEndpoint?"선택한 API":String(Math.floor(offset/data.page_size)+1)+" 페이지";
  el("status").textContent=[overview.sync.error,overview.sync.last_success?"최근 동기화 "+new Date(overview.sync.last_success).toLocaleString():"",
    data.js_more?"현재 범위의 JS 참조 일부를 표시합니다.":"",overview.sync.inventory_note].filter(Boolean).join(" · ");
  const coverage=el("coverage"),scope=overview.scope;
  coverage.replaceChildren();
  add(coverage,"p",scope.session?scope.session.origin+" · "+scope.session.started+" ~ "+(scope.session.ended||"진행 중"):"프로젝트 전체 · "+scope.origins.join(", "));
  add(coverage,"p","캡처한 JS "+scope.captured+"개 · 분석 대기 "+scope.pending+"개 · 완료 "+scope.analyzed+"개 · 실패 "+scope.failures+"개");
  add(coverage,"p","탐색에서 로드되지 않은 번들은 조사 범위에 포함되지 않습니다.");
  const gaps=add(coverage,"ul");
  for(const gap of scope.gaps) add(gaps,"li",referenceLocation(gap));
  if(scope.gap_count>scope.gaps.length) add(coverage,"p","최근 분석 공백 50건 표시");
  el("metrics").replaceChildren();
  for(const [label,count] of [["HTTP API",overview.http_endpoints],["JS 참조만",overview.js_only],["HTTP 확인 비율",overview.http_ratio+"%"],
    ["탐색 세션",overview.sessions],["관찰한 화면",overview.browser_pages],["검토 필요",overview.needs_review]]){
    const card=add(el("metrics"),"div");
    card.className="metric";
    add(card,"span",label).className="muted";
    add(card,"strong",count);
  }
  el("settings").textContent=JSON.stringify(settings,null,2);
  el("changes").replaceChildren();
  for(const change of changes) add(el("changes"),"li",[change.at,change.kind,change.subject,change.detail].join(" · "));
  el("csv").href=root+"/map/inventory.csv";
  el("review-csv").href=root+"/map/review.csv";
}
function clearEvidence(){
  refreshSelected=null;
  selectedRequest=null;
  el("evidence").textContent="노드나 연결을 선택하세요.";
}
function drawActivity(requests){
  const list=el("activity-list");
  const scroll=list.scrollTop;
  list.replaceChildren();
  if(!requests.length) add(list,"p","이 프로젝트에 들어온 HTTP 요청이 없습니다.");
  for(const row of requests){
    const button=add(list,"button");
    button.dataset.flow=String(row.fid);
    const key=row.source+":"+row.fid;
    button.setAttribute("aria-current",String(selectedRequest===key));
    add(button,"strong",row.method+" "+row.path);
    add(button,"small",[new Date(row.stamp).toLocaleTimeString(),row.first?"신규 API":"재호출",
      row.observations+"건",row.pending?"응답 대기":"HTTP "+(row.status??"없음")].join(" · "));
    button.title=row.origin+row.path;
    button.onclick=()=>show(async()=>{
      selectedRequest=key;
      for(const item of list.querySelectorAll("button")) item.setAttribute("aria-current",String(item===button));
      const root=base();
      const id="ENDPOINT:"+row.endpoint_id;
      if(!dataset.nodes.some(node=>node.id===id)){
        focusedEndpoint=row.endpoint_id;
        await refresh(true);
        if(root!==base()||selectedRequest!==key) return;
        graph?.fit(undefined,28);
      }
      focus(id);
      const badge=document.createElement("p");
      badge.textContent="선택한 요청 · Gori Flow #"+row.fid+" · "+(row.pending?"응답 대기":"HTTP "+(row.status??"없음"));
      el("evidence").prepend(badge);
      const context=add(el("evidence"),"div");
      const refreshEndpoint=refreshSelected;
      async function refreshContext(){
        if(refreshEndpoint) await refreshEndpoint();
        const data=await request(root+"/activity/"+encodeURIComponent(row.source)+"/"+row.fid);
        if(!context.isConnected) return;
        context.replaceChildren();
        if(!data.matches.length) add(context,"p","연결된 탐색 세션 없음 · 확장 수집 또는 자동 연결 대기");
        if(data.matches.length>1) add(context,"p","여러 탐색 세션에서 관찰됨");
        for(const match of data.matches){
          const label=[match.feature||"탐색",match.action||"동작 미연결",stateLabels[match.state]].filter(Boolean).join(" · ");
          const link=add(context,"a",label);
          link.href="/map?project="+encodeURIComponent(el("project").value)+"&session="+encodeURIComponent(match.session);
          add(context,"br");
        }
        if(data.more) add(context,"p","최근 연결 10개 표시");
      }
      refreshSelected=refreshContext;
      void show(refreshContext);
    });
  }
  list.scrollTop=scroll;
}
function drawSyncStatus(sync, hasRequests){
  const cycle=sync.last_cycle;
  const read=Object.values(cycle).reduce((sum,count)=>sum+count,0);
  const observed=read?cycle:sync.last_nonempty_cycle||{};
  const total=Object.values(observed).reduce((sum,count)=>sum+count,0);
  const excluded=[["범위 밖",observed.out_of_scope],["다른 출처",observed.other_source],["정적 파일",observed.static],
    ["주소 오류",observed.invalid_url],["미지원 Method",observed.other_method]].filter(([,n])=>n).map(([label,n])=>label+" "+n+"건");
  const labels=[sync.error||(!sync.last_success?"첫 동기화 대기":hasRequests?"수집 정상":"이 프로젝트에 수집된 요청 없음"),
    sync.last_success?"최근 성공 "+new Date(sync.last_success).toLocaleTimeString():"",
    sync.anchor?"마지막으로 읽은 Flow #"+sync.anchor:"",
    "수집 주기 "+sync.interval_seconds+"초"];
  if(total) labels.push("최근 처리 "+total+"건 · 신규 API "+(observed.new||0)+"건 · 재호출 "+(observed.repeat||0)
    +"건 · 기존 기록 확인 "+(observed.existing||0)+"건",...excluded);
  el("activity-summary").textContent=labels.filter(Boolean).join(" · ");
}
async function liveTick(){
  if(activityBusy||document.hidden||!el("project").value) return;
  activityBusy=true;
  const root=base();
  try{
    const data=await request(root+"/activity");
    if(root!==base()) return;
    const rows=JSON.stringify(data.requests);
    const signature=rows+":"+data.browser_revision+":"+data.map_revision;
    drawSyncStatus(data.sync, data.requests.length>0);
    if(data.analysis_error) el("activity-summary").textContent+=" · "+data.analysis_error;
    if(rows!==activityRows){
      activityRows=rows;
      drawActivity(data.requests);
    }
    if(activitySignature!==signature){
      const update=activitySignature!==undefined;
      activitySignature=signature;
      if(update){
        await loadSessions(root);
        if(root!==base()) return;
        await refresh(true);
        if(refreshSelected) await refreshSelected();
      }
    }
  }catch(error){
    if(root===base()) el("activity-summary").textContent=error.message;
  }finally{activityBusy=false;}
}
function fillRoleSessions(sessions, reset){
  const available=sessions.filter(s=>roleNames[s.role]);
  for(const [id,index] of [["role-left",0],["role-right",1]]){
    const select=el(id),current=select.value;
    select.replaceChildren(new Option("선택",""),...available.map(s=>new Option(
      roleNames[s.role]+" · "+(s.feature||s.origin)+" · "+new Date(s.started).toLocaleString(),s.id)));
    select.value=!reset&&available.some(s=>s.id===current)?current:available[index]?.id||"";
  }
}
async function compareRoles(){
  const left=el("role-left").value,right=el("role-right").value,root=base();
  const status=el("role-status"),target=el("role-results");
  if(!left||!right||left===right){
    status.textContent="역할을 지정한 서로 다른 두 세션을 선택하세요.";
    return;
  }
  try{
    const params=new URLSearchParams({left,right,offset:roleOffset});
    const data=await request(root+"/map/roles?"+params);
    if(root!==base()||left!==el("role-left").value||right!==el("role-right").value) return;
    target.replaceChildren();
    status.textContent=[data.left.origin,data.total+"개 경로",
      "비교 미확인 "+(data.left.unresolved+data.right.unresolved)+"건",data.left.truncated||data.right.truncated?"일부 이벤트만 비교":""].filter(Boolean).join(" · ");
    const table=add(target,"table");
    const header=add(table,"thead").insertRow();
    for(const value of ["요청",roleNames[data.left.role],roleNames[data.right.role]]) add(header,"th",value);
    const body=add(table,"tbody");
    const counts=side=>Object.entries(side).map(([code,n])=>(code==="unknown"?"응답 미확인":code)+" × "+n).join(", ")||"이 세션에서 미관찰";
    for(const row of data.observations){
      const tr=body.insertRow();
      for(const value of [row.method+" "+row.path,counts(row.left),counts(row.right)]) add(tr,"td",value);
    }
    el("role-prev").hidden=roleOffset===0;
    el("role-next").hidden=!data.more;
  }catch(error){if(root===base()) status.textContent=error.message;}
}
async function loadSessions(root, initial=false){
  const current=el("session").value;
  const sessions=await request(root+"/browser/sessions");
  if(root!==base()) return;
  el("session").replaceChildren(new Option("프로젝트 전체",""),...sessions.map(s=>new Option(
    (s.feature||"탐색")+" · "+new Date(s.started).toLocaleString(),s.id)));
  const fromLink=new URLSearchParams(location.search).get("session");
  el("session").value=initial?(sessions.some(s=>s.id===fromLink)?fromLink:sessions[0]?.id||""):current;
  fillRoleSessions(sessions,initial);
}
async function projectChanged(){
  const root=base();
  offset=0;
  activitySignature=activityRows=focusedEndpoint=undefined;
  clearEvidence();
  roleOffset=0;
  el("role-results").replaceChildren();
  el("role-status").textContent="확장에서 역할을 지정한 탐색 세션 두 개를 선택하세요.";
  el("role-prev").hidden=el("role-next").hidden=true;
  el("activity-list").replaceChildren();
  await loadSessions(root,true);
  if(root!==base()) return;
  await refresh();
  await liveTick();
}
el("project").onchange=()=>show(projectChanged);
el("graph-mode").onchange=()=>{drawTree();drawGraph();el("evidence").textContent="노드나 연결을 선택하세요.";};
for(const field of ["session","category","search"]) el(field).onchange=()=>{focusedEndpoint=null;offset=0;show(refresh)};
el("clear-focus").onclick=()=>{focusedEndpoint=null;show(refresh);};
el("refresh").onclick=()=>show(refresh);
el("compare-roles").onclick=()=>{roleOffset=0;compareRoles();};
el("role-prev").onclick=()=>{roleOffset=Math.max(0,roleOffset-100);compareRoles();};
el("role-next").onclick=()=>{roleOffset+=100;compareRoles();};
el("prev").onclick=()=>{offset=Math.max(0,offset-dataset.page_size);show(refresh)};
el("next").onclick=()=>{offset+=dataset.page_size;show(refresh)};
el("fit").onclick=()=>graph?.fit(undefined,28);
el("sync").onclick=()=>show(async()=>{
  const root=base(), button=el("sync");
  button.disabled=true;
  try{await request(root+"/sync",{method:"POST",headers:{"X-Webmap-Action":"sync"}});}
  finally{button.disabled=false;if(root===base()){await refresh(true);await liveTick();}}
});
show(async()=>{
  const projects=await request("/api/v1/projects");
  el("project").replaceChildren(...projects.map(id=>new Option(id,id)));
  const linked=new URLSearchParams(location.search).get("project");
  if(projects.includes(linked)) el("project").value=linked;
  await projectChanged();
  setInterval(liveTick,2000);
});
