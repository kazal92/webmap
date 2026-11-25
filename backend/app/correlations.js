const el = id => document.getElementById(id);
const stateLabels = {
  MATCHED:"자동 연결", AMBIGUOUS:"확인 필요", UNMATCHED:"미연결",
  MANUAL_VERIFIED:"사용자 확인", REJECTED:"거부", STALE_REVIEW:"이전 확인 · 근거 변경"
};
const evidenceLabels = {
  method:"Method", origin:"Origin", path:"경로", query_keys:"쿼리 키",
  time_window:"시각 범위", status:"상태 코드"
};
let offset = 0, revision = 0;
const base = () => "/api/v1/projects/" + encodeURIComponent(el("project").value);
async function api(url, opts) {
  const response = await fetch(url, opts);
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "요청 오류 " + response.status);
  return data;
}
function append(parent, tag, value) {
  const node = document.createElement(tag);
  node.textContent = value;
  parent.append(node);
  return node;
}
async function show(fn) {
  try { await fn(); } catch (error) { el("status").textContent = error.message; }
}
async function sessions() {
  const root = base(), old = el("session").value;
  const rows = await api(root + "/browser/sessions");
  if (base() !== root) return;
  el("session").replaceChildren(...rows.map(s => new Option(
    new Date(s.started).toLocaleString()+" · "+(s.feature || s.origin),s.id)));
  if (rows.some(s => s.id === old)) el("session").value = old;
  el("calculate").disabled = rows.length === 0;
  await results();
}
async function results() {
  const phase = ++revision, root = base(), session = el("session").value;
  const filter = el("filter").value;
  const query = new URLSearchParams({session,offset});
  if (filter) query.set("state", filter);
  const rows = session ? await api(root + "/correlations?" + query) : [];
  if (phase !== revision || root !== base() || session !== el("session").value) return;
  el("results").replaceChildren();
  el("prev").disabled = offset === 0;
  el("next").disabled = rows.length < 50;
  el("status").textContent = rows.length ? "" : "표시할 연결이 없습니다. 세션에서 연결 갱신을 실행하세요.";
  for (const row of rows) {
    const section = append(el("results"),"section","");
    section.dataset.state = row.state;
    const path=row.path.includes("{masked}") ? "경로 미확인" : row.path;
    append(section,"h2",stateLabels[row.state]+" · "+row.method+" "+path);
    append(section,"p",new Date(row.at).toLocaleTimeString()+" · "+row.origin+" · 요청 이벤트 "+row.request);
    append(section,"p","기능 "+row.group.label+(row.group.provenance==="MANUAL"?" · 지정됨":" · 제안"));
    if (row.temporal) append(section,"p","시간상 연관 · "+(row.temporal.label || row.temporal.kind)+" · "+row.temporal.event_id);
    if (row.truncated) append(section,"p","후보가 많아 일부만 표시합니다.");
    for (const c of row.candidates) {
      const box = append(section,"div","");
      box.className="candidate";
      const selected = row.selected?.fid === c.fid && row.selected?.gen === c.gen;
      append(box,"p",(selected?"선택됨 · ":"")+"Gori Flow #"+c.fid+" · 세대 "+c.gen+" · 상태 "+(c.status ?? "미확인"));
      append(box,"p","시각 차이 "+c.delta_ms+"ms · 점수 "+c.score+" · "+c.evidence.map(x=>evidenceLabels[x]).join(", ")+(c.shared?" · 다른 요청과 후보 공유":""));
      if (c.review) append(box,"p",stateLabels[c.review]);
      for (const [label,decision] of [["연결 확인","MANUAL_VERIFIED"],["연결 거부","REJECTED"]]) {
        const button=append(box,"button",label);
        button.disabled = c.review === decision;
        button.onclick = () => show(async () => {
          await api(root+"/correlations/"+row.request,{method:"PATCH",
            headers:{"Content-Type":"application/json","X-Webmap-Action":"review"},
            body:JSON.stringify({gen:c.gen,source:c.source,fid:c.fid,decision})});
          await results();
        });
      }
    }
    for (const c of row.previous_reviews) append(section,"p","이전 판단 · Gori Flow #"+c.fid+" · "+stateLabels[c.review]);
  }
}
el("project").onchange=()=>{offset=0;show(sessions);};
el("session").onchange=el("filter").onchange=()=>{offset=0;show(results);};
el("prev").onclick=()=>{offset-=50;show(results);};
el("next").onclick=()=>{offset+=50;show(results);};
el("calculate").onclick=()=>show(async ()=>{
  const session=el("session").value;
  if(!session) return;
  await api(base()+"/browser/sessions/"+session+"/correlations",{method:"POST",headers:{"X-Webmap-Action":"sync"}});
  offset=0;
  await results();
});
show(async ()=>{
  const projects=await api("/api/v1/projects");
  el("project").replaceChildren(...projects.map(p=>new Option(p,p)));
  await sessions();
});
