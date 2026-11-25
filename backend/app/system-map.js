"use strict";
const el=id=>document.getElementById(id);
const roleNames={guest:"비로그인",member:"일반 사용자",admin:"관리자"};
let roleOffset=0;
const kindLabels={PROJECT:"프로젝트",ORIGIN:"Origin",FEATURE:"기능",PAGE:"화면",UI_ACTION:"동작",
  BROWSER_REQUEST:"브라우저 요청",FLOW_OBSERVATION:"HTTP 관찰",FLOW_CANDIDATE:"Flow 후보",
  ENDPOINT:"API",PARAMETER:"파라미터",JS_ASSET:"JS 파일",JS_FUNCTION:"JS 함수",PATH_CANDIDATE:"경로 후보",PATH_GROUP:"경로 그룹"};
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
let mapSignature, sitemapSignature, pathGraphSignature, activityRows, activityBusy=false, mapBusy=false;
let selectedRequest, refreshSelected, focusedEndpoint;
let sessionCards, lastCardSession="";
const base=()=>"/api/v1/projects/"+encodeURIComponent(el("project").value);
let projectOptions=[], projectReady="", projectChoice=0, targetUrl="";
let selectionMode=false, sitemapOffset=0, searchTimer, lastSummaryHasRequests=false;
let pathSearchLimit=50;
const SITE_PAGE_SIZE=100;
const summaryOnly=()=>selectionMode&&!targetUrl&&!el("session").value;

function withTarget(path){
  return targetUrl ? path+(path.includes("?")?"&":"?")+new URLSearchParams({target:targetUrl}) : path;
}
function add(parent,tag,text){
  const node=document.createElement(tag);
  if(text!==undefined) node.textContent=text;
  parent.append(node);
  return node;
}
const sitemap=new SitemapView(el("sitemap-tree"), openSitemapGroup, id=>show(()=>openSitemapEndpoint(id)),
  key=>show(()=>loadSitemapBranch(key)));
const cards=new CardMapView(el("card-viewport"), inspectCard, inspectCardConnection);
const parameterLocations={path:"경로",query:"쿼리",json:"본문(JSON)",form:"본문(폼)",multipart:"본문(멀티파트)",
  headers:"헤더",cookies:"쿠키"};
const parameterSources={HTTP_REQUEST:"Gori 요청",GORI_PARAMS:"Gori Params",OPENAPI:"OpenAPI 표본",LEGACY:"이전 수집 기록"};
const exclusionLabels={out_of_scope:"프로젝트 Origin 범위 밖",other_source:"설정한 수집 출처와 다름",
  static:"정적 파일",invalid_url:"원본 URL 확인 불가",other_method:"지원하지 않는 HTTP 메서드"};

async function request(url,options){
  const response=await fetch(url,options);
  if(!response.ok){
    const data=await response.json().catch(()=>null);
    const error=Error(typeof data?.detail==="string"?data.detail:"요청 실패 "+response.status);
    error.status=response.status;
    throw error;
  }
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
function showPreviousEvidence(panel, ref){
  if(!ref.evidence_changed) return;
  const previous=add(panel,"details");
  add(previous,"summary","검토 이후 근거 변경 · 이전 근거");
  for(const item of ref.previous_evidence) add(previous,"p",referenceLocation(item));
}
function showReference(panel, ref, includeEvidence=true){
  if(!ref){
    add(panel,"p","대조된 JS 근거가 없습니다.");
    return;
  }
  if(includeEvidence){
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
    showPreviousEvidence(panel,ref);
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
function section(parent, key, title, open=false){
  const details=add(parent,"details");
  details.dataset.section=key;
  details.open=open;
  add(details,"summary",title);
  return add(details,"div");
}
function table(parent, headings, rows){
  const element=add(add(parent,"div"),"table");
  element.parentElement.className="detail-table";
  const heading=add(element,"thead").insertRow();
  for(const value of headings) add(heading,"th",value);
  const body=add(element,"tbody");
  for(const values of rows){
    const row=body.insertRow();
    for(const value of values) add(row,"td",value);
  }
}
function drawCallers(panel, method, data){
  panel.replaceChildren();
  if(!data.javascript.length) add(panel,"p","연결된 JS 근거 없음").className="muted";
  for(const item of data.javascript){
    const reference=add(panel,"div");
    reference.className="call-reference";
    add(reference,"p",referenceLocation(item));
    if(item.kind==="STATIC_REFERENCE"){
      add(reference,"code",[item.function?item.function+"()":null,item.library,method+" "+item.target].filter(Boolean).join(" → "));
    }
    if(item.sensitive_count && item.source){
      const link=add(reference,"a","JS 노출 후보 "+item.sensitive_count+"건");
      link.href="/javascript?"+new URLSearchParams({project:el("project").value,source:item.source,fid:item.flow});
    }
  }
  if(data.javascript.some(item=>item.kind==="STATIC_REFERENCE")){
    add(panel,"p","코드상 참조 · 이번 탐색의 함수 실행 미확인").className="muted";
  }
  if(data.javascript_more) add(panel,"p","JS 근거 일부를 표시합니다.").className="muted";
  if(!data.browser.length) add(panel,"p","연결된 브라우저 동작 없음").className="muted";
  for(const item of data.browser){
    const link=add(panel,"a",[item.feature||"탐색",item.action||"동작 미연결"].join(" · "));
    link.href="/map?"+new URLSearchParams({project:el("project").value,session:item.session});
    add(panel,"p","Flow #"+item.fid+" · "+(item.action?"클릭과 시간상 연관 · ":"")+(stateLabels[item.state]||item.state));
  }
  if(data.browser_more) add(panel,"p","최근 브라우저 근거 일부를 표시합니다.").className="muted";
}
function drawHttp(panel, data){
  panel.replaceChildren();
  if(!data.recent_evidence.length){
    add(panel,"p","연결된 Gori Flow가 없습니다.").className="muted";
    return;
  }
  table(panel,["Flow","실제 요청 경로","응답","시각"],data.recent_evidence.map(flow=>[
    "#"+flow.fid,flow.path,(flow.pending?"대기":flow.status??"미확인")+
      (flow.missing||flow.gen!==data.generation?" · 원본 과거·부재":""),
    new Date(flow.stamp).toLocaleTimeString(),
  ]));
  if(data.observations>data.recent_evidence.length) add(panel,"p","최신 100개 관찰을 표시합니다.").className="muted";
}
function drawParameters(panel, data){
  const schemaOpen=panel.querySelector('[data-section="schema"]')?.open;
  panel.replaceChildren();
  if(data.parameters.length){
    table(panel,["위치","이름","출처"],data.parameters.map(item=>[
      parameterLocations[item.location]||item.location,item.name,
      item.sources.map(source=>parameterSources[source]||source).join(" · "),
    ]));
  }else{
    add(panel,"p","수집된 파라미터 이름이 없습니다.").className="muted";
  }
  if(data.openapi_sample){
    const schema=section(panel,"schema","OpenAPI 관찰 기반 스키마",schemaOpen);
    add(schema,"p",data.openapi_sample.match==="TEMPLATE"?"템플릿 경로 후보":"경로·Method 일치");
    add(schema,"pre",JSON.stringify(data.openapi_sample.payload,null,2));
  }
}
function inspectEndpoint(node, side, links){
  const id=node.facts.endpoint_id;
  const heading=add(side,"strong","API · "+node.label);
  const identity=add(side,"p");
  const summary=add(side,"div");
  const calls=section(side,"calls","호출 구조",true);
  const http=section(side,"http","HTTP 관찰");
  const params=section(side,"parameters","파라미터");
  const review=section(side,"review","검토 상태·메모");
  const history=add(review,"div");
  const reviewForm=add(review,"div");
  if(links.length){
    const relation=section(side,"edges","그래프 연결 근거");
    for(const edge of links){
      const ref=edge.evidence_ref;
      const label=edgeLabels[edge.kind]||edge.kind;
      const description=ref.file?ref.file+":"+ref.line:ref.type==="gori_flow"?"Gori Flow #"+ref.id:stateLabels[edge.verification_state]||edge.verification_state;
      evidenceButton(relation,edge,label+" · "+description);
    }
  }
  let renderedCalls,renderedHttp,renderedParams,reviewKey;
  const root=base();
  const session=el("session").value;
  const query=new URLSearchParams();
  if(session) query.set("session",session);
  refreshSelected=async()=>{
    const [data,callers]=await Promise.all([
      request(withTarget(root+"/endpoints/"+id)), request(withTarget(root+"/map/sitemap/"+id+"/calls?"+query)),
    ]);
    if(root!==base()||!heading.isConnected) return;
    if(sitemap.endpoints.get(id)?.label) heading.textContent="API · "+sitemap.endpoints.get(id).label;
    identity.replaceChildren();
    const path=data.canonical.startsWith("/") ? data.origin+data.canonical : data.canonical;
    add(identity,"code",data.method+" "+path);
    summary.replaceChildren();
    facts(summary,{observations:data.observations,responses:data.statuses.map(item=>(item.status??"미확인")+" × "+item.observations)});
    const nextHttp=JSON.stringify(data.recent_evidence);
    if(renderedHttp!==nextHttp){
      renderedHttp=nextHttp;
      drawHttp(http,data);
    }
    const nextParams=JSON.stringify([data.parameters,data.parameter_filters,data.openapi_sample]);
    if(renderedParams!==nextParams){
      renderedParams=nextParams;
      drawParameters(params,data);
    }
    const nextCalls=JSON.stringify([callers.javascript,callers.browser,callers.javascript_more,callers.browser_more]);
    const changed=renderedCalls!==nextCalls;
    if(changed){
      renderedCalls=nextCalls;
      drawCallers(calls,data.method,callers);
    }
    if(callers.review_key && (reviewKey!==callers.review_key||changed)){
      const ref=await request(root+"/map/references/"+callers.review_key+"?"+query);
      if(!review.isConnected) return;
      history.replaceChildren();
      showPreviousEvidence(history,ref);
      if(reviewKey!==callers.review_key){
        reviewKey=callers.review_key;
        reviewForm.replaceChildren();
        showReference(reviewForm,ref,false);
      }
    }
  };
  show(refreshSelected);
}
function cardTime(stamp){
  return new Date(stamp).toLocaleTimeString("ko-KR",{
    hour:"2-digit",minute:"2-digit",second:"2-digit",fractionalSecondDigits:3,hourCycle:"h23",
  });
}
function cardTimeline(panel, action, requests, active){
  const rows=[];
  if(action.at) rows.push({at:action.at,label:action.label,id:action.id});
  for(const request of requests){
    rows.push({at:request.at,label:"요청 · "+cardApiLabel(request),id:request.id,active:request.id===active});
    if(request.response){
      const response=request.response;
      const status=response.status==null?"상태 미확인":"HTTP "+response.status;
      rows.push({at:response.at,label:"응답 · "+status,id:response.event_id,active:request.id===active});
    }
  }
  if(!rows.length){
    add(panel,"p","연결된 관찰 기록 없음").className="muted";
    return;
  }
  rows.sort((a,b)=>a.at.localeCompare(b.at));
  const result=add(add(panel,"div"),"table");
  result.parentElement.className="detail-table";
  const header=add(result,"thead").insertRow();
  for(const label of ["시각","관찰"]) add(header,"th",label);
  const body=add(result,"tbody");
  for(const item of rows){
    const row=body.insertRow();
    if(item.active) row.className="card-evidence-current";
    add(row,"td",cardTime(item.at)).className="card-evidence-time";
    const data=add(row,"td",item.label);
    add(add(data,"div"),"small",item.id).className="muted";
  }
}
function drawCardLinks(target, related){
  target.replaceChildren();
  if(!related.length) return;
  const list=add(target,"ul");
  for(const item of related.slice(0,40)){
    const label=item.group.label+" → "+item.action.label;
    const button=add(add(list,"li"),"button",label);
    button.className="card-evidence-link";
    button.onclick=()=>cards.selectConnection({kind:"request",...item});
  }
  if(related.length>40) add(target,"p","최근 연결 40곳 표시").className="muted";
}
function inspectCard(kind,item){
  const side=el("evidence");
  refreshSelected=null;
  side.replaceChildren();
  const {group,action,request:entry}=item;
  if(kind==="api" && entry.endpoint_id!=null){
    inspectEndpoint({label:cardApiLabel(entry),facts:{endpoint_id:entry.endpoint_id}},side,[]);
    if(el("session").value){
      const links=section(side,"card-paths","지도 연결 경로",true);
      const refreshDetails=refreshSelected;
      const showLinks=()=>drawCardLinks(links,cards.byApi.get(cardApiKey(entry))||[]);
      showLinks();
      refreshSelected=async()=>{await refreshDetails();if(links.isConnected) showLinks();};
    }
    return;
  }
  if(kind==="api"){
    inspectCardConnection({kind:"request",...item});
    return;
  }
  if(kind==="action"){
    add(side,"strong",group.label+" · "+action.label);
    cardTimeline(side,action,action.requests);
    return;
  }
  add(side,"strong",group.label);
  add(side,"p",[group.origin,group.path].filter(Boolean).join(" · "));
  const entries=group.actions.flatMap(item=>item.requests);
  for(const entry of entries.slice(0,40)){
    const button=add(add(side,"div"),"button",cardApiLabel(entry));
    button.className="card-evidence-link";
    button.onclick=()=>cards.pick("api",cardApiKey(entry),cards.byApi.get(cardApiKey(entry))[0]);
  }
  if(entries.length>40) add(side,"p","최근 요청 40개 표시").className="muted";
}
function inspectCardConnection(connection){
  const side=el("evidence");
  side.replaceChildren();
  const panel=add(side,"div");
  refreshSelected=async()=>{
    if(!panel.isConnected) return;
    panel.replaceChildren();
    if(connection.kind==="move"){
      const {move}=connection;
      const from=cards.groups.find(group=>group.id===move.from), to=cards.groups.find(group=>group.id===move.to);
      add(panel,"strong","관찰된 화면 이동");
      add(panel,"p",(from?.path||from?.label||"화면")+" → "+(to?.path||to?.label||"화면"));
      add(panel,"p",cardTime(move.at)+" · 확장 탐색");
      facts(panel,{browser_event_id:move.from_event,browser_event:move.id});
      return;
    }
    const {group,action,request:entry}=connection;
    const current=cards.groups.find(item=>item.id===group.id)?.actions.find(item=>item.id===action.id);
    const observed=current?.requests.find(item=>item.id===entry.id) || entry;
    add(panel,"strong",action.kind==="CLICK"?"클릭과 요청의 시간상 연관":"브라우저 요청 관찰");
    add(panel,"p",group.label+" · "+action.label);
    add(add(panel,"p"),"code",cardApiLabel(observed));
    const capture=observed.flow;
    const state=stateLabels[observed.state]||observed.state;
    add(panel,"p",[state,capture?"Gori Flow #"+capture.id:"연결된 Gori Flow 없음",
      capture?.status!=null?"HTTP "+capture.status:"",capture?.stale?"현재 원본 없음":""].filter(Boolean).join(" · "));
    cardTimeline(panel,current||action,current?.requests||action.requests,observed.id);
    if(observed.endpoint_id!=null){
      add(panel,"button","API 상세 보기").onclick=()=>cards.openEndpoint(observed.endpoint_id);
    }
  };
  void refreshSelected();
}
function inspect(node){
  const side=el("evidence");
  refreshSelected=null;
  side.replaceChildren();
  const links=usingSitemap()?[]:dataset.edges.filter(e=>e.source===node.id||e.target===node.id);
  if(node.facts.endpoint_id){
    inspectEndpoint(node,side,links);
    return;
  }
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
  for(const edge of links) evidenceButton(side,edge,edgeLabels[edge.kind]||edge.kind);
}
function selectEdge(edge){
  if(graph){graph.elements().unselect();graph.getElementById(edge.id).select();}
  evidence(edge);
}
function focus(id){
  const node=display.nodes.find(n=>n.id===id)||dataset.nodes.find(n=>n.id===id);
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
function usingSitemap(){
  return !el("session").value && el("graph-mode").value==="feature" &&
    ["all","observed"].includes(el("category").value);
}
function usingRemoteSitemap(){
  return usingSitemap() && (selectionMode || el("sitemap-js").checked);
}
function loadSitemapBranch(key){
  const group=sitemap.groups.get(key);
  if(!group || !sitemap.remote) return;
  const visible=group.groups.length+group.endpoints.length;
  sitemap.branchLimits.set(key,Math.max(visible,sitemap.branchLimits.get(key)||0)+SITEMAP_DRAW_LIMIT);
  sitemap.revealGraphSelection(group);
  return refresh(true);
}
function inspectSitemapReference(item){
  clearEvidence();
  const panel=el("evidence");
  panel.replaceChildren();
  add(panel,"strong",item.method+" "+item.path);
  const details=add(panel,"div");
  let last;
  refreshSelected=async()=>{
    const ref=await request(withTarget(base()+"/map/references/"+encodeURIComponent(item.reference_key)));
    if(!details.isConnected) return;
    const stamp=JSON.stringify(ref);
    if(stamp===last) return;
    last=stamp;
    details.replaceChildren();
    const hasCall=ref.evidence.some(entry=>entry.kind==="STATIC_REFERENCE");
    add(details,"p",hasCall?"JS 호출식 확인":"경로 참조 · 호출식 미확인");
    showReference(details,ref);
  };
  return refreshSelected();
}
function usingCards(){
  return el("graph-mode").value==="cards" && !focusedEndpoint &&
    ["all","observed"].includes(el("category").value);
}
async function showCardSource(session){
  if(el("session").value===session && usingCards()) return true;
  el("session").value=session;
  el("graph-mode").value="cards";
  if(!["all","observed"].includes(el("category").value)) el("category").value="all";
  focusedEndpoint=null;
  offset=0;
  return refresh();
}
function switchToSitemap(){
  if(usingSitemap()) return false;
  el("session").value="";
  el("category").value="all";
  el("graph-mode").value="feature";
  focusedEndpoint=null;
  offset=0;
  return true;
}
function markSitemapItem(item, changed){
  const id=sitemapGraphId(item);
  const visible=el("category").value!=="observed" || item.observations>0;
  if(visible) sitemap.revealGraphSelection(item);
  if(changed){
    drawTree();
    drawGraph();
  }else if(visible && !graph?.getElementById(id).length){
    drawGraph(true);
  }
  graph?.elements().unselect();
  const selected=graph?.getElementById(id);
  if(item.key && sitemap.remote && !sitemap.isNew(item)) selected?.data({caption:item.label,multiline:false});
  selected?.select();
}
function openSitemapGroup(key){
  const group=sitemap.groups.get(key);
  if(!group) return;
  if(usingCards()){
    sitemap.selectGroup(key);
    el("search").value=group.parent?group.path:group.origin;
    if(el("session").value) void show(()=>showCardSource(""));
    else cards.search(el("search").value);
    return;
  }
  const changed=switchToSitemap();
  sitemap.selectGroup(key);
  clearEvidence();
  markSitemapItem(group,changed);
  if(changed) void show(()=>refresh(true));
}
async function openSitemapEndpoint(id){
  let endpoint=sitemap.endpoints.get(id);
  if(!endpoint && usingRemoteSitemap()){
    if(!await refresh(true,id)) return;
    id=sitemap.resolvedSelection??id;
    endpoint=sitemap.endpoints.get(id);
  }
  if(!endpoint) return;
  if(usingCards()){
    const root=base();
    if(!cards.byApi.has("api:"+id)){
      if(el("category").value==="observed") el("category").value="all";
      el("session").value="";
      if(!(await refresh(true))||root!==base()) return;
    }
    sitemap.selectEndpoint(id);
    cards.openEndpoint(id);
    return;
  }
  const changed=switchToSitemap();
  sitemap.selectEndpoint(id);
  markSitemapItem(endpoint,changed);
  if(endpoint.reference_key) await inspectSitemapReference(endpoint);
  else inspect(sitemapEndpointNode(endpoint));
  if(changed) void show(()=>refresh(true));
}
function drawGraph(preserve=false){
  el("sitemap-js-option").hidden=!usingSitemap()||el("category").value!=="all";
  el("path-search-results").hidden=!usingRemoteSitemap()||!el("search").value.trim();
  const cardMode=usingCards();
  el("card-controls").hidden=el("card-viewport").hidden=!cardMode;
  el("graph").hidden=el("graph-paging").hidden=cardMode;
  el("card-legend").hidden=!cardMode||!el("session").value;
  el("graph-mode").options[1].textContent=el("session").value?"기능 흐름":"경로 그래프";
  if(cardMode){
    graph?.destroy();
    graph=null;
    const session=el("session").value;
    if(session) lastCardSession=session;
    el("cards-gori").setAttribute("aria-pressed",String(!session));
    el("cards-session").setAttribute("aria-pressed",String(Boolean(session)));
    el("cards-session").disabled=el("session").options.length<2;
    el("cards-session").title=el("cards-session").disabled?"수집된 탐색 세션 없음":"";
    el("graph-legend").hidden=true;
    const observed=el("category").value==="observed";
    const groups=session?(sessionCards?.groups||[]).map(group=>observed?{
      ...group,actions:group.actions.map(action=>({...action,requests:action.requests.filter(item=>item.endpoint_id!=null)}))
        .filter(action=>action.requests.length),
    }:group).filter(group=>!observed||group.actions.length):inventoryCardGroups(sitemap.endpoints,observed);
    cards.update(base()+":"+session+":"+observed,groups,sessionCards?.moves||[],sitemap.newEndpoints);
    cards.search(el("search").value);
    const count=groups.length+(session?"개 화면":"개 경로 그룹")+" · "+cards.byApi.size+"개 API·요청";
    el("graph-scope").textContent=count+(sessionCards?.truncated?" · 첫 20,000개 세션 이벤트 표시":"");
    return;
  }
  const inventory=usingSitemap();
  const compact=Boolean(el("session").value && dataset.tree.length && el("graph-mode").value==="feature");
  const nextDisplay=inventory?sitemap.graphData(el("category").value==="observed"):compact?featureGraph(featureRows()):dataset;
  const signature=inventory?JSON.stringify(nextDisplay):null;
  if(preserve && graph && inventory && pathGraphSignature===signature) return;
  pathGraphSignature=signature;
  const viewport=preserve&&graph?{pan:{...graph.pan()},zoom:graph.zoom(),
    selected:graph.$(":selected").map(x=>x.id()),positions:new Map(graph.nodes().map(n=>[n.id(),{...n.position()}]))}:null;
  graph?.destroy();graph=null;
  el("graph").replaceChildren();
  el("graph-legend").hidden=inventory;
  display=nextDisplay;
  el("graph-scope").textContent=inventory
    ? display.total?"경로 노드 "+display.shown+" / "+display.total+"개 표시":""
    : compact?"선택한 세션의 화면·동작·요청":"상세 근거 표시";
  drawPageControls();
  if(typeof cytoscape!=="function"){
    add(el("graph"),"p","그래프 라이브러리가 없습니다. npm --prefix backend ci 실행 후 다시 여세요.");
    return;
  }
  if(!display.nodes.length){
    add(el("graph"),"p","현재 범위에 표시할 기능 흐름이 없습니다.");
    return;
  }
  const compactLayers={FEATURE:0,PAGE:1,UI_ACTION:2,ENDPOINT:3,BROWSER_REQUEST:3};
  const positions=inventory?sitemapGraphPositions(display,viewport?.positions):viewport?.positions;
  const offsets=new Map();
  const occupied=new Set(display.nodes.map(n=>positions?.get(n.id)).filter(Boolean)
    .map(pos=>pos.x+":"+pos.y));
  graph=cytoscape({
    container:el("graph"),minZoom:.15,maxZoom:2,
    elements:[
      ...display.nodes.map(n=>{
        let position=positions?.get(n.id);
        if(!position){
          const row=(compact?compactLayers:layer)[n.kind]??0;
          let column=offsets.get(row)||0;
          const slot=col=>({x:col*235,y:row*100});
          position=slot(column);
          while(occupied.has(position.x+":"+position.y)) position=slot(++column);
          offsets.set(row,column+1);
        }
        return {group:"nodes",data:{id:n.id,label:n.label,caption:n.caption||n.label,kind:n.kind,
          multiline:(n.caption||"").includes("\n")},position,
          selectable:n.kind!=="SITEMAP_MORE"};
      }),
      ...display.edges.map(e=>({group:"edges",data:{...e,label:edgeLabels[e.kind]||""}}))
    ],
    layout:{name:"preset",fit:!viewport,padding:28},
    style:[
      {selector:"node",style:{"label":"data(caption)","text-valign":"center","text-halign":"center","text-wrap":"ellipsis","text-max-width":174,
        "background-color":"#e4eff3","border-width":1,"border-color":"#658899","width":190,"height":38,"shape":"round-rectangle","font-size":13,"color":"#173044"}},
      {selector:'node[kind="PATH_GROUP"],node[kind="ORIGIN"]',style:{"background-color":"#e3eaf7","border-color":"#6784ac"}},
      {selector:'node[kind="ENDPOINT"]',style:{"background-color":"#dbf0df","border-color":"#4e8761"}},
      {selector:'node[kind="SITEMAP_MORE"]',style:{"background-color":"#f5f8fc","border-color":"#8196ad","border-style":"dashed"}},
      {selector:"node[?multiline]",style:{"text-wrap":"wrap","height":54}},
      {selector:'node[kind="JS_ASSET"],node[kind="JS_FUNCTION"],node[kind="PATH_CANDIDATE"]',style:{"background-color":"#eee9f9","border-color":"#7e68a8"}},
      {selector:'node[kind="FLOW_CANDIDATE"]',style:{"background-color":"#fff3db","border-color":"#ba8a37"}},
      {selector:"edge",style:{"width":1.8,"line-color":"#557b8a","target-arrow-color":"#557b8a","target-arrow-shape":"triangle","curve-style":"bezier"}},
      {selector:"edge[?structural]",style:{"target-arrow-shape":"none","line-color":"#8196ad"}},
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
  graph.on("tap","node",e=>{
    const node=display.nodes.find(n=>n.id===e.target.id());
    if(inventory){
      if(node.kind==="SITEMAP_MORE"){
        if(node.facts.branch){
          void show(()=>loadSitemapBranch(node.facts.branch));
          return;
        }
        for(const id of node.facts.reveal) sitemap.graphRevealed.add(id);
        drawGraph(true);
      }else if(node.facts.group_key) openSitemapGroup(node.facts.group_key);
      else void show(()=>openSitemapEndpoint(node.facts.endpoint_id));
    }else inspect(dataset.nodes.find(n=>n.id===node.id)||node);
  });
  graph.on("tap","edge",e=>{
    const edge=display.edges.find(x=>x.id===e.target.id());
    if(!edge.structural) evidence(edge);
  });
}
function drawTree(){
  const tree=el("tree");
  el("scope-tree").hidden=usingSitemap()||usingCards();
  tree.replaceChildren();
  if(usingSitemap()||usingCards()) return;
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
function drawPageControls(){
  const inventory=usingSitemap();
  el("clear-focus").hidden=inventory||!focusedEndpoint;
  el("prev").hidden=el("next").hidden=inventory;
  el("prev").disabled=Boolean(focusedEndpoint)||offset===0;
  el("next").disabled=Boolean(focusedEndpoint)||!dataset.more;
  el("page").textContent=inventory?"경로 그룹":focusedEndpoint?"선택한 API":String(Math.floor(offset/dataset.page_size)+1)+" 페이지";
}
function setSummaryView(summary){
  el("site-summary").hidden=!summary;
  for(const id of ["map-workspace","sitemap-tools","recent-tools","site-pages"]){
    el(id).hidden=summary||id==="site-pages";
  }
}
function drawSiteSummary(sites){
  setSummaryView(true);
  el("site-summary-list").replaceChildren();
  el("metrics").replaceChildren();
  el("coverage").replaceChildren();
  el("activity-list").replaceChildren();
  for(const site of sites){
    const button=add(el("site-summary-list"),"button",site.origin+" · API "+site.endpoints+"개");
    button.type="button";
    button.onclick=()=>show(()=>applyTarget(site.origin));
  }
  el("status").textContent=sites.some(site=>site.endpoints)?"":"선택한 사이트의 요청을 동기화하는 중입니다.";
  el("map-update").textContent="요약 반영 "+new Date().toLocaleTimeString();
}
async function refresh(preserve=false, pin=sitemap.activeEndpoint){
  if(!projectReady||projectReady!==el("project").value) return false;
  const token=++revision, root=base();
  if(summaryOnly()){
    const sites=await request(root+"/map/sites");
    if(token!==revision||root!==base()) return false;
    lastSummaryHasRequests=sites.some(site=>site.endpoints>0);
    drawSiteSummary(sites);
    el("csv").href=root+"/map/inventory.csv";
    el("review-csv").href=root+"/map/review.csv";
    return true;
  }
  const query=new URLSearchParams({category:el("category").value,q:el("search").value.trim(),offset});
  if(el("session").value) query.set("session",el("session").value);
  const graphQuery=new URLSearchParams(query);
  const indexQuery=selectionMode?new URLSearchParams({
    limit:SITE_PAGE_SIZE,offset:sitemapOffset,q:el("search").value.trim(),
  }):"";
  const remote=usingRemoteSitemap();
  const indexRequest=remote
    ? request(withTarget(root+"/map/sitemap/tree"),{
      method:"POST",headers:{"X-Webmap-Action":"sync","Content-Type":"application/json"},
      body:JSON.stringify({
        branches:Object.fromEntries(sitemap.branchLimits),selected:pin,group:sitemap.activeGroup,
        q:query.get("q"),search_limit:pathSearchLimit,javascript:el("sitemap-js").checked,
        observed:el("category").value==="observed",
      }),
    })
    : request(withTarget(root+"/map/sitemap"+(indexQuery?"?"+indexQuery:"")));
  if(focusedEndpoint) graphQuery.set("focus",focusedEndpoint);
  const cardMode=usingCards(), session=el("session").value;
  const [data,overview,settings,changes,index,sessionView]=await Promise.all([
    usingSitemap()||cardMode?null:request(withTarget(root+"/map/graph?"+graphQuery)),
    request(withTarget(root+"/map/overview?"+query)),request(root+"/map/settings"),request(root+"/changes"),indexRequest,
    cardMode&&session?request(withTarget(root+"/map/sessions/"+encodeURIComponent(session)+"/cards")):null,
  ]);
  if(token!==revision||root!==base()) return false;
  setSummaryView(false);
  el("site-pages").hidden=remote||!selectionMode||!index.more&&!sitemapOffset;
  el("site-previous").disabled=!sitemapOffset;
  el("site-next").disabled=!index.more;
  el("site-page").textContent="API "+(sitemapOffset/SITE_PAGE_SIZE+1)+" 페이지";
  const next=JSON.stringify([remote,index]);
  if(next!==sitemapSignature){
    sitemapSignature=next;
    if(remote) sitemap.updateRemote(index);
    else sitemap.update(index,!selectionMode);
  }
  dataset=data||{nodes:[],edges:[],tree:[],page_size:0,more:false};
  sessionCards=sessionView;
  sitemap.render(remote?"":el("search").value);
  if(remote) sitemap.renderRemoteSearch(el("path-search-results"),query.get("q"),()=>{
    pathSearchLimit+=50;
    void show(()=>refresh(true));
  });
  if(!preserve){
    clearEvidence();
    if(cardMode) cards.clearSelection();
  }
  drawTree();drawGraph(preserve);
  el("status").textContent=dataset.js_more?"현재 범위의 JS 참조 일부를 표시합니다.":"";
  const coverage=el("coverage"),scope=overview.scope;
  coverage.replaceChildren();
  add(coverage,"p",scope.session?scope.session.origin+" · "+scope.session.started+" ~ "+(scope.session.ended||"진행 중"):"프로젝트 전체 · "+scope.origins.join(", "));
  if(overview.sync.inventory_note) add(coverage,"p",overview.sync.inventory_note);
  add(coverage,"p","캡처한 JS "+scope.captured+"개 · 분석 대기 "+scope.pending+"개 · 완료 "+scope.analyzed+"개 · 실패 "+scope.failures+"개");
  add(coverage,"p","탐색에서 로드되지 않은 번들은 조사 범위에 포함되지 않습니다.");
  const gaps=add(coverage,"ul");
  for(const gap of scope.gaps) add(gaps,"li",referenceLocation(gap));
  if(scope.gap_count>scope.gaps.length) add(coverage,"p","최근 분석 공백 50건 표시");
  el("metrics").replaceChildren();
  for(const [label,count] of [[selectionMode&&!remote?"이 페이지 API":"전체 경로",index.total??index.endpoints.length],[selectionMode&&!remote?"이 페이지 HTTP 관찰":"HTTP 관찰",index.observed??index.endpoints.filter(row=>row.observations).length],["JS 참조만",overview.js_only],
    ["탐색 세션",overview.sessions],["관찰한 화면",overview.browser_pages],["검토 필요",overview.needs_review]]){
    const card=add(el("metrics"),"div");
    card.className="metric";
    add(card,"span",label).className="muted";
    add(card,"strong",count);
  }
  el("settings").textContent=JSON.stringify(settings,null,2);
  el("changes").replaceChildren();
  for(const change of changes) add(el("changes"),"li",[change.at,change.kind,change.subject,change.detail].join(" · "));
  el("csv").href=withTarget(root+"/map/inventory.csv");
  el("review-csv").href=withTarget(root+"/map/review.csv");
  const added=sitemap.latestAdditions?" · 신규 API "+sitemap.latestAdditions+"개":"";
  el("map-update").textContent="지도 반영 "+new Date().toLocaleTimeString()+added;
  if(remote && typeof pin==="string" && sitemap.activeEndpoint===pin && Number.isInteger(index.selected)){
    await openSitemapEndpoint(index.selected);
  }
  return true;
}
function clearEvidence(){
  refreshSelected=null;
  selectedRequest=null;
  el("evidence").textContent="지도에서 API 또는 연결을 선택하세요.";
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
      const sitemapId=row.sitemap_id??row.endpoint_id;
      if((usingSitemap()||usingCards())&&sitemap.endpoints.has(sitemapId)){
        await openSitemapEndpoint(sitemapId);
        if(root!==base()||selectedRequest!==key) return;
      }else{
        if(usingSitemap()||usingCards()) el("graph-mode").value="evidence";
        if(!display.nodes.some(node=>node.id===id)){
          focusedEndpoint=row.endpoint_id;
          await refresh(true);
          if(root!==base()||selectedRequest!==key) return;
          graph?.fit(undefined,28);
        }
        focus(id);
      }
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
async function refreshActivity(root){
  if(activityBusy||summaryOnly()||!projectReady||projectReady!==el("project").value) return;
  activityBusy=true;
  const url=withTarget(root+"/activity");
  const choice=projectChoice;
  try{
    const data=await request(url);
    if(choice!==projectChoice||root!==base()||url!==withTarget(root+"/activity")||!projectReady) return;
    const rows=JSON.stringify(data.requests);
    if(rows!==activityRows){
      activityRows=rows;
      drawActivity(data.requests);
    }
  }catch(error){
    if(choice===projectChoice&&root===base()&&url===withTarget(root+"/activity")&&projectReady) el("activity-list").textContent=error.message;
  }finally{activityBusy=false;}
}
async function liveTick(){
  if(mapBusy||document.hidden||!projectReady||projectReady!==el("project").value) return;
  mapBusy=true;
  const root=base();
  const choice=projectChoice;
  if(el("recent-tools").open) void refreshActivity(root);
  try{
    const sync=await request(root+"/sync/status");
    if(root!==base()||choice!==projectChoice) return;
    drawSyncStatus(sync, summaryOnly()?lastSummaryHasRequests:[...sitemap.groups.values()].some(group=>group.observations>0));
    if(summaryOnly()&&sync.last_success&&!lastSummaryHasRequests){
      el("status").textContent="선택한 사이트에서 저장된 HTTP 요청이 없습니다.";
    }
    if(sync.analysis_worker_error) el("activity-summary").textContent+=" · "+sync.analysis_worker_error;
    const signature=[sync.scope_version,sync.capture_revision,sync.map_revision,sync.browser_revision].join(":");
    if(mapSignature!==signature){
      await loadSessions(root);
      if(root!==base()||choice!==projectChoice) return;
      if(await refresh(true)){
        mapSignature=signature;
        if(refreshSelected) await refreshSelected();
      }
    }
  }catch(error){
    if(selectionMode&&error.status===404&&root===base()) location.replace("/start");
    if(root===base()) el("activity-summary").textContent=error.message;
  }finally{mapBusy=false;}
}
async function locateFlow(){
  const root=base(),field=el("flow-number"), result=el("flow-result");
  const number=field.value;
  result.textContent="Gori Flow 확인 중";
  try{
    const item=await request(root+"/map/locate/"+encodeURIComponent(number));
    if(root!==base()||number!==field.value) return;
    result.replaceChildren();
    if(item.state==="observed"){
      const entry=sitemap.endpoints.get(item.endpoint_id);
      const present=usingCards()?
        el("card-stage").querySelector('[data-endpoint="'+item.endpoint_id+'"]'):
        graph?.getElementById("ENDPOINT:"+item.endpoint_id).length;
      const label=entry
        ? "지도에 저장됨 · 관찰 "+entry.observations+"건"+(present?"":" · 현재 그래프 표시 범위 밖")
        : item.asset?"JS 파일 관찰 · JavaScript 분석에서 확인":"지도에 저장됨 · 사이트맵 갱신 대기";
      add(result,"p",label);
      if(entry) add(result,"button","사이트맵에서 API 열기").onclick=()=>show(()=>openSitemapEndpoint(entry.id));
      return;
    }
    const labels={
      missing:"이전에 관찰한 Flow · 현재 Gori 원본 없음",
      unavailable:"설정된 Gori 원본을 읽을 수 없습니다.",
      not_found:"연결된 Gori 원본의 조회 범위에서 이 번호를 찾지 못했습니다.",
      awaiting_sync:"Gori에 있음 · 지도 DB 반영 대기",
    };
    add(result,"p",item.state==="excluded"?"수집에서 제외됨 · "+exclusionLabels[item.reason]:labels[item.state]);
  }catch(error){
    if(root===base()) result.textContent=error.message;
  }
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
  const choice=projectChoice;
  const sessions=await request(root+"/browser/sessions");
  if(root!==base()||choice!==projectChoice) return;
  const current=el("session").value;
  el("session").replaceChildren(new Option("프로젝트 전체",""),...sessions.map(s=>new Option(
    (s.feature||"탐색")+" · "+new Date(s.started).toLocaleString(),s.id)));
  const fromLink=new URLSearchParams(location.search).get("session");
  el("session").value=initial&&sessions.some(s=>s.id===fromLink)?fromLink:initial?"":current;
  fillRoleSessions(sessions,initial);
}
async function projectChanged(){
  const root=base(), pid=el("project").value, choice=++projectChoice;
  projectReady="";
  lastSummaryHasRequests=false;
  sitemapOffset=0;
  pathSearchLimit=50;
  el("sitemap-js").checked=false;
  clearTimeout(searchTimer);
  el("site-summary-list").replaceChildren();
  el("site-summary").hidden=true;
  el("choose-scope").href="/start?"+new URLSearchParams({project:pid});
  targetUrl=el("target-url").value="";
  offset=0;
  ++revision;
  mapSignature=sitemapSignature=activityRows=focusedEndpoint=undefined;
  sessionCards=null;
  lastCardSession="";
  sitemap.reset();
  cards.reset();
  graph?.destroy();
  graph=null;
  el("graph").replaceChildren();
  el("tree").replaceChildren();
  el("metrics").replaceChildren();
  el("coverage").replaceChildren();
  el("settings").textContent="";
  el("changes").replaceChildren();
  el("graph-scope").textContent="";
  el("activity-summary").textContent="";
  el("session").replaceChildren();
  el("status").textContent="";
  el("map-update").textContent="";
  el("flow-result").replaceChildren();
  clearEvidence();
  roleOffset=0;
  el("role-results").replaceChildren();
  el("role-status").textContent="확장에서 역할을 지정한 탐색 세션 두 개를 선택하세요.";
  el("role-prev").hidden=el("role-next").hidden=true;
  el("activity-list").replaceChildren();
  el("project-scope").hidden=true;
  const item=projectOptions.find(entry=>entry.id===pid);
  el("scope-edit").hidden=!item?.editable||item.state==="empty"||item.state==="scope";
  el("sync").disabled=true;
  if(!item) return;
  if(item.state==="empty"){
    el("status").textContent="Gori에서 이 프로젝트에 요청을 기록한 뒤 목록을 새로고침하세요.";
    return;
  }
  if(item.state==="scope"){
    showScope(item);
    el("status").textContent="이 프로젝트의 허용 사이트를 지정하세요.";
    return;
  }
  if(item.state==="open"){
    await connectProject(pid, []);
    if(choice!==projectChoice) return;
    item.state="ready";
  }
  projectReady=pid;
  el("sync").disabled=false;
  await loadSessions(root,true);
  if(choice!==projectChoice) return;
  await refresh();
  await liveTick();
}
function showScope(item){
  el("project-scope").hidden=false;
  el("scope-origins").value=(item.origins||[]).join(", ");
}
async function connectProject(pid, origins){
  await request("/api/v1/gori/projects/"+encodeURIComponent(pid)+"/open",{
    method:"POST",headers:{"Content-Type":"application/json","X-Webmap-Action":"sync"},
    body:JSON.stringify({origins}),
  });
}
async function loadProjects(refreshList=false, preferred=null){
  const data=await request("/api/v1/gori/projects"+(refreshList?"?refresh=true":""));
  const selected=preferred??el("project").value;
  selectionMode=data.selection===true;
  projectOptions=selectionMode?data.projects.filter(item=>item.state==="ready"):data.projects;
  el("choose-scope").hidden=!selectionMode;
  el("project-list-refresh").hidden=!data.enabled||selectionMode;
  if(selectionMode&&!projectOptions.length){
    location.replace("/start");
    return;
  }
  el("project-status").textContent=data.error||(!projectOptions.length?"Gori 프로젝트가 없습니다.":"");
  el("project").replaceChildren(...projectOptions.map(item=>new Option(item.name,item.id)));
  if(projectOptions.some(item=>item.id===selected)) el("project").value=selected;
  if(refreshList&&projectReady===el("project").value
      &&projectOptions.some(item=>item.id===projectReady&&item.state==="ready")) return;
  await projectChanged();
}
async function applyTarget(value){
  value=value.trim().split(/[?#]/,1)[0];
  if(value){
    const full=value.includes("://");
    const url=new URL(full?value:"https://"+value);
    if(url.username||url.password||!["https:","http:"].includes(url.protocol)
        ||!full&&(url.port||url.pathname!=="/")){
      throw Error("호스트 또는 http://·https://로 시작하는 주소를 입력하세요.");
    }
    value=full?url.origin+url.pathname:url.hostname;
  }
  if(value!==targetUrl){
    clearTimeout(searchTimer);
    sitemap.reset();
    sitemapSignature=undefined;
    pathSearchLimit=50;
  }
  el("target-url").value=targetUrl=value;
  offset=sitemapOffset=0;
  if(selectionMode) el("search").value="";
  ++revision;
  focusedEndpoint=activityRows=undefined;
  clearEvidence();
  el("activity-list").replaceChildren();
  await refresh();
  if(el("recent-tools").open) await refreshActivity(base());
}
const workspace=el("map-workspace");
let fullscreenFallback=false, fullscreenScroll;
function updateFullscreen(){
  const active=document.fullscreenElement===workspace||fullscreenFallback;
  workspace.classList.toggle("map-expanded",active);
  document.body.classList.toggle("map-fullscreen-fallback",fullscreenFallback);
  el("graph-fullscreen").textContent=active?"전체화면 닫기":"전체화면";
  el("graph-fullscreen").setAttribute("aria-pressed",String(active));
  const position=fullscreenScroll;
  if(!active) fullscreenScroll=null;
  requestAnimationFrame(()=>{
    if(!active&&position) [cards.scroll.scrollLeft,cards.scroll.scrollTop]=position;
    graph?.resize();
    cards.queueArrows();
  });
}
el("graph-fullscreen").onclick=()=>show(async()=>{
  if(document.fullscreenElement===workspace){
    await document.exitFullscreen();
    return;
  }
  if(fullscreenFallback){
    fullscreenFallback=false;
    updateFullscreen();
    return;
  }
  fullscreenScroll=[cards.scroll.scrollLeft,cards.scroll.scrollTop];
  if(workspace.requestFullscreen){
    try{await workspace.requestFullscreen();return;}catch{}
  }
  fullscreenFallback=true;
  updateFullscreen();
});
document.addEventListener("fullscreenchange",updateFullscreen);
document.addEventListener("keydown",event=>{
  if(event.key==="Escape"&&fullscreenFallback){
    fullscreenFallback=false;
    updateFullscreen();
  }
});
el("project").onchange=()=>show(projectChanged);
el("project-list-refresh").onclick=()=>show(()=>loadProjects(true));
el("scope-edit").onclick=()=>showScope(projectOptions.find(item=>item.id===el("project").value));
el("project-scope").onsubmit=event=>{
  event.preventDefault();
  void show(async()=>{
    const pid=el("project").value;
    const origins=el("scope-origins").value.split(",").map(value=>value.trim()).filter(Boolean);
    if(!origins.length) throw Error("허용할 사이트를 입력하세요.");
    await connectProject(pid, origins);
    if(pid===el("project").value) await loadProjects(false,pid);
  });
};
el("target-filter").onsubmit=event=>{event.preventDefault();void show(()=>applyTarget(el("target-url").value));};
el("target-clear").onclick=()=>show(()=>applyTarget(""));
el("graph-mode").onchange=()=>{
  focusedEndpoint=null;
  offset=0;
  if(el("graph-mode").value==="cards"&&!usingCards()) el("category").value="all";
  show(refresh);
};
el("session").onchange=()=>{focusedEndpoint=null;offset=0;show(refresh);};
el("category").onchange=()=>{
  focusedEndpoint=null;
  offset=0;
  if(el("graph-mode").value==="cards"&&!usingCards()) el("graph-mode").value="evidence";
  show(refresh);
};
el("cards-gori").onclick=()=>show(()=>showCardSource(""));
el("cards-session").onclick=()=>{
  const options=[...el("session").options].map(option=>option.value).filter(Boolean);
  const target=options.includes(lastCardSession)?lastCardSession:options[0];
  if(target) void show(()=>showCardSource(target));
};
el("card-zoom-in").onclick=()=>cards.setZoom(cards.zoom*1.15);
el("card-zoom-out").onclick=()=>cards.setZoom(cards.zoom/1.15);
el("card-fit").onclick=()=>cards.setZoom(1,true);
el("clear-focus").onclick=()=>{focusedEndpoint=null;show(refresh);};
el("refresh").onclick=()=>show(()=>refresh(true));
el("search").oninput=()=>{
  if(usingRemoteSitemap()){
    clearTimeout(searchTimer);
    pathSearchLimit=50;
    searchTimer=setTimeout(()=>show(()=>refresh(true)),200);
    return;
  }
  if(selectionMode){
    clearTimeout(searchTimer);
    searchTimer=setTimeout(()=>{
      sitemapOffset=offset=0;
      focusedEndpoint=null;
      show(refresh);
    },200);
    return;
  }
  sitemap.render(el("search").value);
  if(usingCards()) cards.search(el("search").value,true);
};
el("sitemap-js").onchange=()=>{
  if(!el("sitemap-js").checked && typeof sitemap.activeEndpoint==="string"){
    clearEvidence();
    sitemap.activeEndpoint=null;
  }
  show(()=>refresh(true));
};
el("search").onchange=()=>{
  if(selectionMode||usingSitemap()||usingCards()) return;
  focusedEndpoint=null;
  offset=0;
  show(refresh);
};
el("flow-lookup").onsubmit=event=>{event.preventDefault();void locateFlow();};
el("recent-tools").ontoggle=()=>{if(el("recent-tools").open&&el("project").value) void refreshActivity(base());};
el("compare-roles").onclick=()=>{roleOffset=0;compareRoles();};
el("role-prev").onclick=()=>{roleOffset=Math.max(0,roleOffset-100);compareRoles();};
el("role-next").onclick=()=>{roleOffset+=100;compareRoles();};
el("prev").onclick=()=>{offset=Math.max(0,offset-dataset.page_size);show(refresh)};
el("next").onclick=()=>{offset+=dataset.page_size;show(refresh)};
el("site-previous").onclick=()=>{sitemapOffset=Math.max(0,sitemapOffset-SITE_PAGE_SIZE);focusedEndpoint=null;show(refresh);};
el("site-next").onclick=()=>{sitemapOffset+=SITE_PAGE_SIZE;focusedEndpoint=null;show(refresh);};
el("fit").onclick=()=>graph?.fit(undefined,28);
el("sync").onclick=()=>show(async()=>{
  const root=base(), button=el("sync");
  button.disabled=true;
  try{await request(root+"/sync",{method:"POST",headers:{"X-Webmap-Action":"sync"}});}
  finally{button.disabled=false;if(root===base()){await refresh(true);await liveTick();}}
});
show(async()=>{
  const parameters=new URLSearchParams(location.search);
  const linked=parameters.get("project"), view=parameters.get("view");
  if(["feature","evidence"].includes(view)) el("graph-mode").value=view;
  await loadProjects(false,linked);
  setInterval(liveTick,2000);
});
