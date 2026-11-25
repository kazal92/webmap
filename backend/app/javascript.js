const el = id => document.getElementById(id);
const labels = {OK:"분석 완료",TRUNCATED:"분석 한도를 넘은 본문",UNAVAILABLE:"본문 미확보",
  PARSE_ERROR:"구문 분석 불가",ANALYZER_ERROR:"분석기를 실행할 수 없음",
  STATIC_REFERENCE:"정적 참조",DYNAMIC_UNRESOLVED:"동적 경로 · 미확인",COMMENT_ONLY:"주석에만 등장",
  NAVIGATION:"화면 이동 링크",SOURCE_CHANGED:"Gori 원본 변경",
  OUT_OF_SCOPE:"범위 밖",STATIC_RESOURCE:"정적 리소스",NO_MAP:"번들 위치",CAPTURED_MAP:"캡처한 소스맵 사용",
  MAP_UNAVAILABLE:"소스맵 미확보 · 번들 위치",MAP_TRUNCATED:"소스맵 잘림 · 번들 위치",
  MAP_AMBIGUOUS:"소스맵 버전 미확인 · 번들 위치",MAP_INVALID:"소스맵 처리 불가 · 번들 위치"};
let offset = 0, revision = 0;
function add(parent, tag, value) {
  const n=document.createElement(tag);
  n.textContent=value;
  parent.append(n);
  return n;
}
const base = () => "/api/v1/projects/"+encodeURIComponent(el("project").value)+"/javascript";
async function api(url,opts) {
  const r=await fetch(url,opts);
  if (!r.ok) throw new Error("요청 실패 "+r.status);
  return r.json();
}
async function run(fn) {
  try { await fn(); } catch(error) { el("status").textContent=error.message; }
}
function sourceLocation(row) {
  return row.line+":"+row.column+(row.original?" → "+row.original.file+":"+row.original.line+":"+row.original.column:"");
}
async function details(url, expectedBase) {
  const row=await api(url);
  if(expectedBase!==base()) return;
  const target=el("detail");
  target.replaceChildren();
  add(target,"h2",row.path);
  add(target,"p",(labels[row.status] || "분석 대기")+(row.map_status?" · "+labels[row.map_status]:""));
  if (row.digest) add(target,"p","SHA-256 "+row.digest+" · "+row.version+(row.map_fid?" · 소스맵 Flow #"+row.map_fid:""));
  if(row.sensitive_candidates?.length){
    const section=add(target,"details","");
    add(section,"summary","민감정보 노출 후보 "+row.sensitive_candidates.length+"건");
    for(const hint of row.sensitive_candidates){
      const label=hint.kind==="PRIVATE_KEY_HEADER"?"개인 키 형식":"코드에 적힌 인증값 후보";
      add(section,"p",label+" · "+sourceLocation(hint)+" · 값 가림");
    }
  }
  const names=new Map((row.functions||[]).map(fn=>[fn.id,fn.name+" @ "+sourceLocation(fn)]));
  for(const call of row.calls||[]) {
    const card=add(target,"article","");
    add(card,"strong",labels[call.state]+" · "+(call.method||"Method 미확인")+" "+(call.path||"경로 미확인"));
    add(card,"p",(names.get(call.function)||"파일 범위")+" · "+call.library+" · "+sourceLocation(call));
    if(call.state!=="NAVIGATION") add(card,"p",call.observed_endpoint?"별도 HTTP 관찰 있음 · Endpoint #"+call.observed_endpoint:"호환하는 HTTP 관찰 없음");
  }
  const hintNames={IMPORT:"정적 모듈 로드",DYNAMIC_IMPORT:"동적 모듈 로드",JSX_HANDLER:"JSX 이벤트 처리기"};
  for(const h of row.hints||[]) add(target,"p",hintNames[h.kind]+(h.function?" · "+names.get(h.function):"")+" · "+sourceLocation(h));
  for(const edge of row.edges||[]) add(target,"p","함수 호출 · "+names.get(edge.from)+" → "+names.get(edge.to)+" · "+sourceLocation(edge));
}
async function refresh() {
  const token=++revision, root=base();
  const rows=await api(root+"?offset="+offset);
  if(token!==revision || root!==base()) return;
  el("assets").replaceChildren();
  el("prev").disabled=offset===0;
  el("next").disabled=rows.length<100;
  el("status").textContent=rows.length?"":"수집된 JavaScript가 없습니다. Gori 동기화 후 다시 확인하세요.";
  for(const a of rows) {
    const tr=el("assets").insertRow(), url=root+"/"+encodeURIComponent(a.source)+"/"+a.fid;
    for(const value of [a.path,String(a.fid),labels[a.status]||"대기"]) tr.insertCell().textContent=value;
    const cell=tr.insertCell();
    const view=add(cell,"button","결과 보기");
    view.disabled=!a.status;
    view.onclick=()=>run(()=>details(url,root));
    const analyze=add(cell,"button","분석");
    analyze.onclick=()=>run(async ()=>{
      analyze.disabled=true;
      try {
        await api(url,{method:"POST",headers:{"X-Webmap-Action":"sync"}});
        if(root===base()){await refresh();await details(url,root);}
      } finally { analyze.disabled=false; }
    });
  }
}
el("reload").onclick=()=>run(refresh);
el("project").onchange=()=>{offset=0;el("detail").replaceChildren();run(refresh);};
el("prev").onclick=()=>{offset-=100;run(refresh);};
el("next").onclick=()=>{offset+=100;run(refresh);};
run(async ()=>{
  const projects=await api("/api/v1/projects");
  el("project").replaceChildren(...projects.map(p=>new Option(p,p)));
  const params=new URLSearchParams(location.search),project=params.get("project");
  if(projects.includes(project)) el("project").value=project;
  await refresh();
  if(params.has("source")&&params.has("fid")){
    const root=base();
    await details(root+"/"+encodeURIComponent(params.get("source"))+"/"+encodeURIComponent(params.get("fid")),root);
  }
});
