const el = id => document.getElementById(id);
let offset = 0;
let revision = 0;
const labels = {SESSION_START:"탐색 시작",SESSION_END:"탐색 종료",PAGE_VIEW:"화면 진입",
  CLICK:"클릭",SPA_NAVIGATION:"SPA 이동",VIEW_CHANGE:"화면 상태 변경",NETWORK_REQUEST:"요청",
  NETWORK_RESPONSE:"응답",JS_RESOURCE:"JS 로드"};
const pathStatuses = {confirmed:"Gori 원본 경로",candidate:"Gori 경로 후보",unavailable:"원본 경로 미확보"};
async function get(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error("조회 오류 " + response.status);
  return response.json();
}
async function refresh() {
  const current = ++revision;
  const base = "/api/v1/projects/" + encodeURIComponent(el("project").value) + "/browser/sessions";
  const sessions = await get(base);
  if (current !== revision) return;
  const selected = sessions.find(s => s.id === el("session").value) || sessions[0];
  const events = selected ? await get(base + "/" + selected.id + "/events?offset=" + offset) : [];
  if (current !== revision) return;
  el("session").replaceChildren(...sessions.map(s => new Option(
    new Date(s.started).toLocaleString() + " · " + (s.feature || s.origin),s.id)));
  if (selected) el("session").value = selected.id;
  el("state").textContent = selected ? (selected.ended ? "탐색 종료" : "탐색 중") : "탐색 기록을 기다리는 중";
  el("events").replaceChildren();
  for (const e of events) {
    const row = el("events").insertRow();
    row.dataset.kind=e.kind;
    const path = e.path_candidate || (e.path_status === "unavailable" ? e.path.replaceAll("{masked}", "…") : e.path);
    for (const value of [new Date(e.at).toLocaleTimeString(),labels[e.kind], e.label || path,
      [e.method,e.status,e.result,e.suppressed?"레이블 숨김":"",e.response_missing?"응답 미관찰":"",e.frame===null?"":"프레임 "+e.frame,
        e.query_keys.length?"키 "+e.query_keys.join(", "):"",pathStatuses[e.path_status]].filter(Boolean).join(" · ")]) {
      row.insertCell().textContent = value;
    }
    row.title = e.event_id;
  }
  el("prev").disabled = offset === 0;
  el("next").disabled = events.length < 200;
}
const render = () => refresh().catch(error => {el("state").textContent = error.message;});
el("prev").onclick = () => {offset -= 200;render();};
el("next").onclick = () => {offset += 200;render();};
el("project").onchange = el("session").onchange = () => {offset=0;render();};
get("/api/v1/projects").then(projects => {
  el("project").replaceChildren(...projects.map(p => new Option(p,p)));
  render();
  setInterval(() => {if (!document.hidden) render();},3000);
}).catch(error => {el("state").textContent = error.message;});
