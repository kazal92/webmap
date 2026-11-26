// 격리된 WSL Chrome과 p2_site.py --audit 전용 수용 시험.
const assert = require("node:assert/strict");

const base = process.env.WEBMAP_DEMO_UI || "http://127.0.0.1:8768";
const site = process.env.WEBMAP_DEMO_SITE || "http://127.0.0.1:8767";
const debug = process.env.WEBMAP_DEMO_DEBUG || "http://127.0.0.1:9231";

const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const pathPositionKept = `(()=>{
  const current=graph.$(':selected').first().renderedPosition();
  return Math.hypot(current.x-window.pathPosition.x,current.y-window.pathPosition.y)<0.01;
})()`;

async function until(fn, subject = "조건") {
  for (let i = 0; i < 100; i++) {
    const value = await fn();
    if (value) return value;
    await delay(150);
  }
  throw Error(subject+" 대기 시간 초과");
}

async function connect(url) {
  const socket = new WebSocket(url);
  await new Promise((resolve,reject) => {
    socket.addEventListener("open",resolve,{once:true});
    socket.addEventListener("error",reject,{once:true});
  });
  let serial = 0;
  const jobs = new Map();
  socket.addEventListener("message", ({data}) => {
    const message = JSON.parse(data);
    const job = jobs.get(message.id);
    if (!job) return;
    jobs.delete(message.id);
    clearTimeout(job.timer);
    if (message.error) job.reject(Error(message.error.message));
    else job.resolve(message.result);
  });
  function call(method,params={},sessionId) {
    return new Promise((resolve,reject) => {
      const id = ++serial;
      const timer = setTimeout(() => {jobs.delete(id);reject(Error(method+" timeout"));},8000);
      jobs.set(id,{resolve,reject,timer});
      socket.send(JSON.stringify({id,method,params,sessionId}));
    });
  }
  return {call,close:()=>socket.close()};
}

async function json(url) {
  const response=await fetch(url);
  if (!response.ok) throw Error("HTTP "+response.status);
  return response.json();
}

async function clickAt(view, point) {
  for (const type of ["mousePressed","mouseReleased"]) {
    await view("Input.dispatchMouseEvent",{type,...point,button:"left",clickCount:1});
  }
}

async function clickControl(view, evalIn, selector) {
  const point=await evalIn(view,`(()=>{
    const node=document.querySelector(${JSON.stringify(selector)});
    node.scrollIntoView({block:'center'});
    const r=node.getBoundingClientRect();
    return {x:r.x+r.width/2,y:r.y+r.height/2};
  })()`);
  await clickAt(view,point);
}

async function exerciseCardInventory({cdp,attach,evalIn,page}) {
  const target=await cdp.call("Target.createTarget",{url:base+"/map?project=shop"});
  const view=await attach(target);
  await cdp.call("Target.activateTarget",{targetId:target.targetId});
  const board=expression=>evalIn(view,expression);
  await until(()=>board("document.querySelector('.card-api[data-path=\"/api/items\"]') && document.querySelector('#cards-gori').getAttribute('aria-pressed')==='true'"),"기본 카드 지도");
  assert(await board("document.querySelector('#cards-session').disabled"));
  await board("document.querySelector('#search').value='GET /api/items';document.querySelector('#search').dispatchEvent(new Event('input'))");
  await until(()=>board("document.querySelector('.card-api[data-path=\"/api/items\"][data-search=true][aria-pressed=true]') && document.querySelector('#evidence code')?.textContent.endsWith('/api/items')"),"검색과 API 상세");
  await board("document.querySelector('#card-zoom-in').click();window.keptCard=document.querySelector('#evidence strong')");
  assert(await evalIn(page,"fetch('/api/items/latest',{cache:'no-store'}).then(r=>r.ok)"));
  await until(()=>board("document.querySelector('.card-api[data-path=\"/api/items/latest\"] .card-new')?.textContent==='신규'"),"실제 신규 API 반영");
  assert(await board("window.keptCard===document.querySelector('#evidence strong') && cards.zoom===1.15"));
  await clickControl(view,evalIn,"#graph-fullscreen");
  await until(()=>board("document.fullscreenElement===document.querySelector('#map-workspace') && document.querySelector('#graph-fullscreen').getAttribute('aria-pressed')==='true'"),"브라우저 전체화면 진입");
  assert(await board("window.keptCard===document.querySelector('#evidence strong') && cards.zoom===1.15"));
  await clickControl(view,evalIn,"#graph-fullscreen");
  await until(()=>board("!document.fullscreenElement && document.querySelector('#graph-fullscreen').getAttribute('aria-pressed')==='false'"),"전체화면 닫기");
  assert(await board("document.querySelector('.card-api[data-path=\"/api/items\"]').getAttribute('aria-pressed')==='true' && cards.zoom===1.15"));
  assert(await board(`(()=>{
    const origin='https://fixture.invalid';
    const endpoints=new Map(Array.from({length:1001},(_,id)=>{
      const path='/api/items/'+id;
      return [id,{id,origin,path,canonical:path,method:'GET',observations:1}];
    }));
    cards.update('fixture',inventoryCardGroups(endpoints,false),[],new Set());
    cards.search('GET /api/items/1000');
    return document.querySelector('#card-search-status').textContent==='1곳 일치'
      && Boolean(document.querySelector('.card-api[data-path="/api/items/1000"][data-search=true]'))
      && Boolean(document.querySelector('.card-api[data-path="/api/items/0"]'));
  })()`));
}

async function exerciseSessionCards({cdp,attach,evalIn,sid,firstId}) {
  const target=await cdp.call("Target.createTarget",{url:base+"/map?project=shop&session="+sid});
  const view=await attach(target);
  await cdp.call("Target.activateTarget",{targetId:target.targetId});
  const board=expression=>evalIn(view,expression);
  await until(()=>board("document.querySelector('.card-api[data-path=\"/api/items/detail\"]')?.closest('.card-flow')?.querySelector('.card-action')?.textContent==='상세 보기'"),"동작과 실제 요청 카드");
  await board("document.querySelector('.card-api[data-path=\"/api/items/detail\"]').click()");
  await until(()=>board("cards.hits.some(hit=>hit.item.kind==='request' && hit.item.request.path==='/api/items/detail')"),"연관 화살표");
  const point=await board(`(()=>{
    document.querySelector('#card-viewport').scrollIntoView({block:'center'});
    const hit=cards.hits.find(hit=>hit.item.kind==='request' && hit.item.request.path==='/api/items/detail');
    const rect=document.querySelector('#card-arrows').getBoundingClientRect();
    return {x:rect.left+(hit.points[2][0]+hit.points[3][0])/2,y:rect.top+hit.points[2][1]};
  })()`);
  await clickAt(view,point);
  await until(()=>board(`document.querySelector('#evidence').textContent.includes('클릭과 요청의 시간상 연관')
    && document.querySelector('#evidence').textContent.includes('Gori Flow #${firstId}')
    && document.querySelector('#evidence tbody').textContent.includes('응답 · HTTP 200')`),"화살표의 실제 관찰 기록");
  await board("document.querySelector('#cards-gori').click()");
  await until(()=>board("document.querySelector('#session').value==='' && document.querySelector('#cards-gori').getAttribute('aria-pressed')==='true' && document.querySelector('.card-api[data-path=\"/api/items/detail\"]') && !document.querySelector('.card-action')"),"Gori 단독 전환");
  await board("document.querySelector('#cards-session').click()");
  await until(()=>board("document.querySelector('#session').value==="+JSON.stringify(sid)+" && document.querySelector('.card-action')"),"같은 탐색 세션 복귀");
}

async function exerciseSitemap({Browser, cdp, attach, evalIn, page}) {
  const source=base+"/api/v1/projects/shop";
  const testPage=await cdp.call("Target.createTarget",{url:base+"/map?view=feature"});
  const view=await attach(testPage);
  await cdp.call("Target.activateTarget",{targetId:testPage.targetId});
  const board=expression=>evalIn(view,expression);
  await until(()=>board("typeof sitemap!=='undefined' && sitemap.loaded"),"기본 사이트맵 열기");
  assert.equal(await board("document.querySelector('#graph-mode').selectedOptions[0].textContent"),"경로 그래프");
  assert(await board(`(()=>{
    const panel=document.createElement('div');
    const tree=new SitemapView(panel,()=>{},()=>{});
    const origin='https://fixture.invalid';
    const endpoints=Array.from({length:1001},(_,i)=>{
      const path='/api/item-'+String(i).padStart(4,'0');
      return {id:i+1,origin,method:'GET',path,canonical:path,observations:1};
    });
    tree.update({origins:[origin],endpoints});
    tree.selectGroup([...tree.groups.values()].find(g=>g.path==='/api').key);
    const firstPage=panel.querySelectorAll('.sitemap-leaf').length;
    tree.render('/api/item-1000');
    const match=panel.querySelectorAll('.sitemap-leaf');
    return firstPage===50 && match.length===1 && match[0].textContent.includes('/api/item-1000');
  })()`));
  await evalIn(page,"Promise.all([fetch('/api/items'),fetch('/api/catalog/overview')]).then(rs=>rs.every(r=>r.ok))");
  await until(()=>board("['/api/items','/api/catalog/overview'].every(p=>[...sitemap.endpoints.values()].some(e=>e.path===p)) && document.querySelector('#session').value===''"),"프록시만으로 초기 사이트맵 갱신");
  assert(await board(`(()=>{
    const link=(from,to)=>graph.edges().some(edge=>from(edge.source()) && edge.target().data('label')===to);
    const label=text=>node=>node.data('label')===text;
    return link(node=>node.data('kind')==='ORIGIN','/api') && link(label('/api'),'/api/catalog') &&
      link(label('/api/catalog'),'GET /api/catalog/overview') && link(label('/api'),'GET /api/items') &&
      !graph.nodes().some(node=>/관찰 \\d+건/.test(node.data('caption')));
  })()`));
  const clickPathNode=async label=>clickAt(view,await board(`(async()=>{
    const canvas=document.querySelector('#graph');
    canvas.scrollIntoView({block:'center'});
    await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
    const rect=canvas.getBoundingClientRect();
    const node=graph.nodes().find(item=>item.data('label')===${JSON.stringify(label)});
    const point=node.renderedPosition();
    return {x:rect.left+canvas.clientLeft+point.x,y:rect.top+canvas.clientTop+point.y};
  })()`));
  await board(`window.pathGraph=graph;window.pathLayout=JSON.stringify({zoom:graph.zoom(),pan:graph.pan(),
    nodes:graph.nodes().map(node=>[node.id(),node.position()])})`);
  await clickPathNode('/api/catalog');
  assert.equal(await board("graph.$(':selected').first().data('label')"),"/api/catalog");
  await clickPathNode('GET /api/catalog/overview');
  await until(()=>board("document.querySelector('#evidence code')?.textContent.endsWith('/api/catalog/overview')"),"하위 API 노드 클릭 근거");
  assert(await board(`window.pathGraph===graph && graph.$(':selected').first().data('label')==='GET /api/catalog/overview' &&
    window.pathLayout===JSON.stringify({zoom:graph.zoom(),pan:graph.pan(),nodes:graph.nodes().map(node=>[node.id(),node.position()])}) &&
    !/관찰 \\d+건/.test(document.querySelector('#sitemap-tree').textContent)`));
  await board("[...document.querySelectorAll('#sitemap-tree button[data-path]')].find(b=>b.dataset.path==='/api/catalog').previousElementSibling.click()");
  await board("[...document.querySelectorAll('#sitemap-tree button[data-path]')].find(b=>b.dataset.path==='/api').click()");
  await board("[...document.querySelectorAll('#sitemap-tree .sitemap-leaf')].find(b=>b.textContent.includes('GET /api/items')).click()");
  await until(()=>board("document.querySelector('#evidence code')?.textContent.endsWith('/api/items')"),"첫 API 선택");
  const initialNew=await board("sitemap.additions.get([...sitemap.groups.values()].find(g=>g.path==='/api/catalog').key)||0");
  const context=await board("window.keptPanel=document.querySelector('#evidence strong'); void graph.viewport({zoom:0.85,pan:{x:62,y:71}}); window.pathPosition=graph.$(':selected').first().renderedPosition(); graph.$(':selected').first().id()");
  assert(context);
  const run=await evalIn(page,`(async()=>{
    await fetch('/api/items',{cache:'no-store'});
    await fetch('/api/items',{cache:'no-store'});
    return (await fetch('/api/catalog/42?page=PRIVATE_QUERY_FIXTURE',{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({label:'PRIVATE_BODY_FIXTURE',hiddenKey:'PRIVATE_BODY_FIXTURE'})
    })).ok;
  })()`);
  assert(run);
  try{
    await until(()=>board(`[...document.querySelectorAll('#sitemap-tree button[data-path]')].some(b=>
      b.dataset.path==='/api/catalog' && b.dataset.count==='2' && b.textContent.includes('+${initialNew+1}'))
      && [...document.querySelectorAll('#evidence dd')].some(n=>n.textContent==='3')`),"닫힌 그룹과 열린 API 자동 갱신");
  }catch(error){
    const snapshot=await board(`({hidden:document.hidden,groupLabels:[...document.querySelectorAll('#sitemap-tree button[data-path]')].map(x=>x.textContent),
      status:document.querySelector('#activity-summary').textContent,detail:document.querySelector('#evidence').textContent.slice(0,250)})`);
    throw Error(error.message+" · "+JSON.stringify(snapshot));
  }
  assert(await board(`window.keptPanel===document.querySelector('#evidence strong') && graph.zoom()===0.85 && ${pathPositionKept} && graph.$(':selected').first().id()===${JSON.stringify(context)}`));
  assert(await board("!graph.nodes().some(n=>['FLOW_OBSERVATION','PARAMETER'].includes(n.data('kind')))"));
  assert(await board("[...document.querySelectorAll('#sitemap-tree button[data-path]')].find(b=>b.dataset.path==='/api/catalog').previousElementSibling.getAttribute('aria-expanded')==='false'"));

  await board("document.querySelector('#search').value='/api/catalog/42';document.querySelector('#search').dispatchEvent(new Event('input'));document.querySelector('#search').dispatchEvent(new Event('change'))");
  await board("document.querySelector('#sitemap-tree .sitemap-leaf').click()");
  await until(()=>board("document.querySelector('#evidence code')?.textContent.endsWith('/api/catalog/42')"),"전체 엔드포인트 경로");
  await board("[...document.querySelectorAll('#evidence details[data-section]')].filter(e=>['http','parameters'].includes(e.dataset.section)).forEach(e=>e.open=true)");
  await until(()=>board(`[...document.querySelectorAll('[data-section=parameters] tbody tr')].some(r=>r.textContent.includes('쿼리') && r.textContent.includes('page') && r.textContent.includes('Gori 요청'))
    && [...document.querySelectorAll('[data-section=parameters] tbody tr')].some(r=>r.textContent.includes('본문(JSON)') && r.textContent.includes('label') && r.textContent.includes('Gori Params'))`),"Gori 파라미터 위치·이름·출처");
  assert(await board("!document.querySelector('#evidence').textContent.includes('PRIVATE_') && document.querySelector('[data-section=http]').textContent.includes('/api/catalog/42')"));
  const latest=(await json(source+"/activity")).requests.find(f=>f.path==="/api/catalog/42");
  assert(latest);
  await board("document.querySelector('#flow-lookup').closest('details').open=true; document.querySelector('#flow-number').value="+JSON.stringify(String(latest.fid))+"; document.querySelector('#flow-lookup').requestSubmit()");
  await until(()=>board("document.querySelector('#flow-result').textContent.includes('지도에 저장됨')"),"Flow 상태 조회");

  await evalIn(page,"document.querySelector('#list').click()");
  await until(()=>evalIn(page,"!document.querySelector('#detail').disabled"),"상품 데이터");
  await evalIn(page,"document.querySelector('#detail').click()");
  await until(()=>evalIn(page,"document.querySelector('#modal').open"),"지연 JS");
  await until(()=>board("[...sitemap.endpoints.values()].some(e=>e.path==='/api/items/detail')"),"신규 호출 API 반영");
  await board("document.querySelector('#search').value='/api/items/detail';document.querySelector('#search').dispatchEvent(new Event('input')); document.querySelector('#sitemap-tree .sitemap-leaf').click()");
  await until(()=>board("document.querySelector('[data-section=calls]').textContent.includes('detail() → fetch → POST /api/items/detail')"),"프록시 캡처의 JS 호출 구조");
  assert.deepEqual(await json(source+"/browser/sessions"),[]);
  await exerciseCardInventory({cdp,attach,evalIn,page});
  return {browser:Browser,proxyOnly:true,globalSearch:true,closedGroupUpdated:true,selectionPreserved:true,
    nestedPaths:true,pathViewportPreserved:true,observationCountsHidden:true,
    observations:3,flow:latest.fid,path:latest.path,queryAndBody:true,callStructure:true,
    cardView:true,newBadge:true,fullscreen:true};
}

async function exerciseTree({Browser,cdp,attach,evalIn,page}) {
  const target=await cdp.call("Target.createTarget",{url:base+"/start"});
  const view=await attach(target);
  await cdp.call("Target.activateTarget",{targetId:target.targetId});
  const board=expression=>evalIn(view,expression);
  await until(()=>board("document.querySelector('#project')?.options.length>1"),"시작 화면 프로젝트 확인");
  await board("const chooser=document.querySelector('#project');chooser.selectedIndex=1;chooser.dispatchEvent(new Event('change'))");
  await until(()=>board("!!document.querySelector('#sites input')"),"기록된 사이트 확인");
  await board("document.querySelector('#sites input').click();document.querySelector('#open-map').click()");
  await until(()=>board("Number(document.querySelector('#site-summary-list button')?.textContent.match(/API (\\d+)개/)?.[1])>=1001"),"전체 사이트 수집");
  await board("document.querySelector('#site-summary-list button').click()");
  await until(()=>board("sitemap.loaded && !document.querySelector('#map-workspace').hidden"),"사이트 지도 열기");
  await board("document.querySelector('#graph-mode').value='feature';document.querySelector('#graph-mode').dispatchEvent(new Event('change'))");
  await until(()=>board("sitemap.remote && sitemap.endpoints.size>=1002 && ['/inventory','/warehouse','/warehouse/history'].every(path=>[...sitemap.groups.values()].some(g=>g.path===path))"),"처음부터 모든 하위 경로 표시");
  const endpoints=await board("[...sitemap.groups.values()].find(group=>!group.parent).total");
  const initial=await board("graph.nodes().filter(node=>node.data('kind')==='ENDPOINT').length");
  assert.equal(initial,endpoints);
  assert(await board(`graph.nodes().every(node=>{
    const {x,y}=node.renderedPosition();
    return node.data('kind')!=='SITEMAP_MORE' && x>=0 && x<=graph.width() && y>=0 && y<=graph.height();
  })`));
  const historyOrder=()=>board(`graph.nodes().filter(node=>node.data('label').startsWith('GET /warehouse/history/'))
    .sort((a,b)=>a.position('y')-b.position('y')).map(node=>node.data('label').split('/').at(-1))`);
  assert.deepEqual(await historyOrder(),["2","10"]);

  const search=path=>board(`document.querySelector('#search').value=${JSON.stringify(path)};document.querySelector('#search').dispatchEvent(new Event('input'))`);
  await search("/inventory/1000");
  await until(()=>board("document.querySelector('#path-search-results .sitemap-leaf')?.textContent.includes('/inventory/1000')"),"전체 경로 검색");
  await board("document.querySelector('#path-search-results .sitemap-leaf').click()");
  await until(()=>board("graph.$(':selected').first().data('label')==='GET /inventory/1000' && document.querySelector('#evidence code')?.textContent.endsWith('/inventory/1000')"),"검색 경로와 근거 선택");
  await board("void graph.zoom(0.85);void graph.center(graph.$(':selected'));window.pathPosition=graph.$(':selected').first().renderedPosition();window.pathModelRow=graph.$(':selected').first().position('y');window.heldEvidence=document.querySelector('#evidence strong');void (window.heldGraph=graph)");
  assert(await evalIn(page,"fetch('/inventory/1000',{cache:'no-store'}).then(r=>r.ok)"));
  await until(()=>board("[...document.querySelectorAll('#evidence dt')].some(n=>n.textContent==='HTTP 관찰 건수' && n.nextElementSibling.textContent==='2')"),"기존 API 재호출 근거 갱신");
  assert(await board("window.heldGraph===graph"));
  assert(await evalIn(page,"Promise.all([fetch('/warehouse/history/3'),fetch('/inventory/0000')]).then(rs=>rs.every(r=>r.ok))"));
  await until(()=>board("graph.nodes().some(n=>n.data('label')==='/warehouse/history' && n.data('caption').includes('새 경로')) && graph.nodes().some(n=>n.data('label')==='GET /inventory/0000')"),"새 경로 갱신");
  assert.deepEqual(await historyOrder(),["2","3","10"]);
  assert(await board(`graph.zoom()===0.85 && ${pathPositionKept} && graph.$(':selected').first().position('y')!==window.pathModelRow && graph.$(':selected').first().data('label')==='GET /inventory/1000' && window.heldEvidence===document.querySelector('#evidence strong')`));

  assert(await evalIn(page,"fetch('/detail-chunk.js').then(r=>r.ok)"));
  await board("document.querySelector('#sitemap-js').click()");
  await search("/api/items/export");
  await until(()=>board("document.querySelector('#path-search-results .sitemap-leaf')?.textContent.includes('JS 참조 · HTTP 미관찰')"),"JS 참조 검색");
  await board("document.querySelector('#path-search-results .sitemap-leaf').click()");
  await until(()=>board("graph.$(':selected').first().data('kind')==='PATH_CANDIDATE' && ['JS 호출식 확인','exportItems','detail-chunk.js','프로젝트 HTTP 미관찰'].every(text=>document.querySelector('#evidence').textContent.includes(text))"),"지도에서 JS 함수 근거 열기");
  await board("document.querySelector('#sitemap-js').click()");
  await until(()=>board("!graph.nodes().some(n=>n.data('kind')==='PATH_CANDIDATE')"),"JS 참조 표시 해제");
  return {browser:Browser,endpoints,initial,launchSelection:true,allPaths:true,
    naturalOrder:true,globalSearch:true,newBranch:true,viewportPreserved:true,repeatPreserved:true,javascriptEvidence:true};
}

(async () => {
  const {webSocketDebuggerUrl, Browser} = await json(debug + "/json/version");
  const cdp = await connect(webSocketDebuggerUrl);
  try {
    const targets = async () => (await cdp.call("Target.getTargets")).targetInfos;
    const shop = await until(async () => (await targets()).find(t => t.url === site + "/shop" && t.type === "page"));
    async function attach(target) {
      const {sessionId} = await cdp.call("Target.attachToTarget",{targetId:target.targetId,flatten:true});
      return (method,params) => cdp.call(method,params,sessionId);
    }
    const page=await attach(shop);
    async function evalIn(target,expression) {
      const result = await target("Runtime.evaluate",{expression,awaitPromise:true,returnByValue:true,userGesture:true});
      if (result.exceptionDetails) throw Error(result.exceptionDetails.exception?.description);
      return result.result.value;
    }
    if(process.env.WEBMAP_DEMO_STAGE==="SITEMAP"){
      console.log(JSON.stringify(await exerciseSitemap({Browser,cdp,attach,evalIn,page})));
      return;
    }
    if(process.env.WEBMAP_DEMO_STAGE==="TREE"){
      console.log(JSON.stringify(await exerciseTree({Browser,cdp,attach,evalIn,page})));
      return;
    }
    const worker = await until(async () => (await targets()).find(t => t.url.endsWith("/worker.js") && t.type === "service_worker"));
    const ext=worker.url.split("/").slice(0,3).join("/");
    const popup=await cdp.call("Target.createTarget",{url:ext+"/popup.html"});
    const control=await attach(popup);
    async function rpc(msg) {
      const r = await evalIn(control,"chrome.runtime.sendMessage("+JSON.stringify(msg)+")");
      if (r.error) throw Error(r.error);
      return r.value;
    }
    await until(()=>evalIn(control,"!!globalThis.chrome?.runtime?.sendMessage"));
    await until(()=>evalIn(page,"!!document.querySelector('#list')"));
    await rpc({type:"config",connection:{server:base,key:process.env.WEBMAP_BROWSER_TOKEN}});
    const tab = await evalIn(control,"chrome.tabs.query({}).then(ts=>ts.find(t=>t.url==="+JSON.stringify(site+"/shop")+").id)");
    await rpc({type:"start",project:"shop",origin:site,tab,feature:"상품 조회",role:"member"});
    const sid = await evalIn(control,"chrome.storage.local.get('capture').then(x=>x.capture.active.session)");
    const prefix = base+"/api/v1/projects/shop";
    const eventUrl = prefix+"/browser/sessions/"+sid+"/events";
    const compute = prefix+"/browser/sessions/"+sid+"/correlations";
    const results = prefix+"/correlations?session="+sid;
    await cdp.call("Target.activateTarget",{targetId:shop.targetId});
    async function click(selector) {
      const point = await evalIn(page,"(()=>{const r=document.querySelector("+JSON.stringify(selector)+").getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}})()");
      for (const type of ["mousePressed","mouseReleased"]) await page("Input.dispatchMouseEvent",{type,...point,button:"left",clickCount:1});
    }
    await click("#list");
    await until(()=>evalIn(page,"!document.querySelector('#detail').disabled"));
    await click("#detail");
    await until(()=>evalIn(page,"document.querySelector('#modal').open"));
    await until(async()=> (await json(eventUrl)).some(e=>e.kind==="VIEW_CHANGE"));
    await until(async()=> (await json(prefix+"/summary")).observations>=2);
    async function refresh() {
      const res=await fetch(compute,{method:"POST",headers:{"X-Webmap-Action":"sync"}});
      assert.equal(res.status,200);
      return json(results);
    }
    const mapDemo=process.env.WEBMAP_DEMO_STAGE==="P5";
    const matched = await until(async ()=>{
      const rows=await (mapDemo?json(results):refresh());
      return rows.find(r=>r.path==="/api/items/detail" && r.state==="MATCHED" && r.temporal?.label==="상세 보기");
    });
    assert.equal(matched.selected.status,200);
    const firstId = matched.selected.fid;
    if (mapDemo) {
      const asset = await until(async () => (await json(prefix+"/javascript")).find(r=>r.path==="/detail-chunk.js" && r.status==="OK"),"자동 JS 분석");
      const analysis=await json(prefix+"/javascript/"+asset.source+"/"+asset.fid);
      assert(analysis.sensitive_candidates.length>0);
      assert(!JSON.stringify(analysis).includes("SYNTHETIC_REVIEW_SECRET_ONLY"));
      const activity=await json(prefix+"/activity/proxy/"+firstId);
      assert(activity.matches.some(m=>m.session===sid && m.action==="상세 보기"));
      await rpc({type:"stop"});
      const data = await json(prefix+"/map/graph?session="+sid);
      assert(data.tree.some(row=>row.action==="상세 보기" && row.request==="POST /api/items/detail" && row.endpoint_node));
      const edge = data.edges.find(e=>e.kind==="FUNCTION_REFERENCES_PATH");
      assert(edge && edge.evidence_ref.file==="/detail-chunk.js" && edge.evidence_ref.line===1);
      assert(data.edges.some(e=>e.kind==="ACTION_TEMPORALLY_ASSOCIATED_WITH_REQUEST" && e.verification_state==="SUGGESTED"));
      assert(data.edges.some(e=>e.kind==="FLOW_OBSERVES_ENDPOINT" && e.evidence_ref.id===firstId));
      const view = await attach(await cdp.call("Target.createTarget",{url:base+"/map?project=shop&view=feature&session="+sid}));
      await until(()=>evalIn(view,"!!document.querySelector('#graph canvas') && document.querySelector('#tree').textContent.includes('상세 보기')"));
      await evalIn(view,"document.querySelector('#recent-tools').open=true");
      await until(()=>evalIn(view,"!!document.querySelector('#activity-list button[data-flow=\""+firstId+"\"]')"),"최근 요청 목록");
      await evalIn(view,"document.querySelector('#activity-list button[data-flow=\""+firstId+"\"]').click()");
      await until(()=>evalIn(view,"document.querySelector('#evidence').textContent.includes('상세 보기')"),"최근 요청에서 클릭 근거 확인");
      await evalIn(view,"[...document.querySelectorAll('#tree details')].find(d=>d.firstChild.textContent==='상세 보기').querySelector('.action-evidence').click()");
      await until(()=>evalIn(view,"['POST /api/items/detail','Gori Flow #"+firstId+"','HTTP 200','detail()','실행 미확인'].every(t=>document.querySelector('#evidence').textContent.includes(t))"));
      assert.equal(await evalIn(view,"graph.nodes().filter(n=>n.data('label')==='POST /api/items/detail').length"),1);
      assert.equal(await evalIn(view,"graph.nodes().filter(n=>['FLOW_OBSERVATION','JS_ASSET','PARAMETER'].includes(n.data('kind'))).length"),0);
      assert.equal(await evalIn(view,"graph.edges().filter(e=>e.data('kind')==='ACTION_TO_API' && e.data('verification_state')==='SUGGESTED').length"),2);
      await evalIn(view,"[...document.querySelectorAll('#tree button')].find(b=>b.textContent==='POST /api/items/detail').click()");
      await until(()=>evalIn(view,"document.querySelector('#evidence').textContent.includes('HTTP 관찰 건수')"));
      await evalIn(view,"[...document.querySelectorAll('#evidence button')].find(b=>b.textContent.includes('/detail-chunk.js')).click()");
      await until(()=>evalIn(view,"document.querySelector('#evidence').textContent.includes('/detail-chunk.js')"));
      await evalIn(view,"document.querySelector('#graph-mode').value='evidence'; document.querySelector('#graph-mode').dispatchEvent(new Event('change'))");
      await until(()=>evalIn(view,"graph.nodes().filter(n=>n.data('kind')==='FLOW_OBSERVATION').length>0"));
      await evalIn(view,"[...document.querySelectorAll('#tree button')].find(b=>b.textContent==='POST /api/items/detail').click()");
      await evalIn(view,"[...document.querySelectorAll('#evidence button')].find(b=>b.textContent.includes('Flow가 관찰한 API')).click()");
      await until(()=>evalIn(view,"document.querySelector('#evidence').textContent.includes('근거 ID"+firstId+"') || document.querySelector('#evidence').textContent.includes('Flow ID 복사')"));
      await evalIn(view,"void graph.edges().filter(e=>e.data('kind')==='FUNCTION_REFERENCES_PATH').first().emit('tap')");
      await until(()=>evalIn(view,"document.querySelector('#evidence').textContent.includes('/detail-chunk.js')"));
      const jsOnly = async()=> (await json(prefix+"/map/graph?category=js-only")).nodes.filter(n=>n.kind==="PATH_CANDIDATE");
      const initial = await jsOnly();
      assert.deepEqual(initial.map(n=>n.label),["GET /api/items/export"]);
      assert.equal((await json(prefix+"/map/overview")).js_only,1);
      await evalIn(view,"document.querySelector('#category').value='js-only'; document.querySelector('#category').dispatchEvent(new Event('change'))");
      await until(()=>evalIn(view,"document.querySelector('#tree button')?.textContent==='GET /api/items/export'"));
      await evalIn(view,"document.querySelector('#tree button').click()");
      await until(()=>evalIn(view,"document.querySelector('#evidence').textContent.includes('exportItems()')"));
      await evalIn(view,"document.querySelector('#evidence select').value='IN_REVIEW'; document.querySelector('#evidence select').dispatchEvent(new Event('change'))");
      await until(()=>evalIn(view,"document.querySelector('#evidence').textContent.includes('저장됨')"));
      await evalIn(view,"document.querySelector('#evidence textarea').value='상품 내보내기 확인 대기'; [...document.querySelectorAll('#evidence button')].find(b=>b.textContent==='메모 저장').click()");
      const url=prefix+"/map/references/"+initial[0].facts.review_key+"?session="+sid;
      await until(async()=> (await json(url)).note==="상품 내보내기 확인 대기","메모 저장 확인");
      await evalIn(page,"fetch('/api/items/export',{method:'POST'}).then(r=>r.ok)");
      await until(async()=> (await json(prefix+"/endpoints?q=export")).some(n=>n.method==="POST"));
      assert.equal((await jsOnly()).length,1);
      await evalIn(page,"fetch('/api/items/export').then(r=>r.ok)");
      const final=await until(async()=>{const r=await json(url);return r.last_seen&&r;});
      assert.equal((await jsOnly()).length,0);
      assert.equal((await json(prefix+"/map/overview")).js_only,0);
      assert.equal(final.review,"IN_REVIEW");
      assert.equal(final.note,"상품 내보내기 확인 대기");
      assert((await (await fetch(prefix+"/map/review.csv")).text()).includes("상품 내보내기 확인 대기"));
      assert.equal(final.session_observed,false);
      assert(final.evidence.some(e=>e.function==="exportItems"));
      await evalIn(view,"document.querySelector('#category').value='js-references'; document.querySelector('#category').dispatchEvent(new Event('change'))");
      await until(()=>evalIn(view,"[...document.querySelectorAll('#tree button')].some(b=>b.textContent==='POST /api/items/detail')"),"전체 JS 참조 목록 전환");
      await evalIn(view,"[...document.querySelectorAll('#tree button')].find(b=>b.textContent==='GET /api/items/export').click()");
      await until(()=>evalIn(view,"['프로젝트 HTTP 관찰','선택 세션 요청 미관찰','exportItems()'].every(t=>document.querySelector('#evidence').textContent.includes(t)) && document.querySelector('#evidence select')?.value==='IN_REVIEW'"),"관찰 후 JS와 검토 상태");
      await evalIn(view,"document.querySelector('#session').value=''; document.querySelector('#category').value='all'; document.querySelector('#graph-mode').value='feature'; document.querySelector('#session').dispatchEvent(new Event('change'))");
      await until(()=>evalIn(view,"usingSitemap() && document.querySelector('#scope-tree').hidden"));
      await evalIn(view,"openSitemapGroup([...sitemap.groups.values()].find(g=>g.path==='/api/items').key)");
      await until(()=>evalIn(view,"!!graph?.nodes().filter(n=>n.data('kind')==='ENDPOINT' && n.data('label')==='GET /api/items').length"));
      await evalIn(view,"focus(graph.nodes().filter(n=>n.data('kind')==='ENDPOINT' && n.data('label')==='GET /api/items').first().id())");
      await until(()=>evalIn(view,"document.querySelector('#evidence').textContent.includes('HTTP 관찰 건수')"));
      await evalIn(view,"window.heldEvidence=document.querySelector('#evidence strong'); void graph.viewport({zoom:0.9,pan:{x:44,y:66}});window.pathPosition=graph.$(':selected').first().renderedPosition()");
      await evalIn(page,"(async()=>{for(let i=0;i<15;i++) await fetch('/api/items',{cache:'no-store'});return (await fetch('/api/items/latest',{cache:'no-store'})).ok})()");
      const recent=await until(async()=>{const r=await json(prefix+"/activity");return r.requests[0]?.path==="/api/items/latest"&&r;}, "최신 Flow 자동 동기화");
      assert.equal(recent.requests.find(r=>r.path==="/api/items").observations,16);
      await until(()=>evalIn(view,"document.querySelector('#activity-list button strong')?.textContent==='GET /api/items/latest' && [...document.querySelectorAll('#evidence dt')].some(n=>n.textContent==='HTTP 관찰 건수'&&n.nextElementSibling.textContent==='16')"),"실시간 목록 및 관찰 건수");
      assert(await evalIn(view,`window.heldEvidence===document.querySelector('#evidence strong') && graph.zoom()===0.9 && ${pathPositionKept} && graph.$(':selected').first().data('label')==='GET /api/items' && graph.nodes().some(n=>n.data('label')==='GET /api/items/latest')`));
      await evalIn(view,"document.querySelector('#session').value="+JSON.stringify(sid)+"; document.querySelector('#session').dispatchEvent(new Event('change'))");
      await until(()=>evalIn(view,"graph.nodes().some(n=>n.data('kind')==='UI_ACTION')"),"탐색 세션 그래프 복귀");
      await evalIn(view,"document.querySelector('#activity-list button').click()");
      await until(()=>evalIn(view,"!document.querySelector('#clear-focus').hidden && graph.$(':selected').first().data('label')==='GET /api/items/latest' && document.querySelector('#evidence').textContent.includes('선택한 요청')"),"세션 범위 밖 최신 요청의 API 그래프");
      await rpc({type:"start",project:"shop",origin:site,tab,feature:"상품 조회",role:"admin"});
      const admin = await evalIn(control,"chrome.storage.local.get('capture').then(x=>x.capture.active.session)");
      await evalIn(page,"fetch('/api/items/latest',{cache:'no-store'}).then(r=>r.ok)");
      await until(async()=> (await json(prefix+"/browser/sessions")).some(s=>s.id===admin),"관리자 세션 수신");
      await until(async()=> (await json(prefix+"/browser/sessions/"+admin+"/events")).some(e=>e.path==="/api/items/latest" && e.kind==="NETWORK_RESPONSE"));
      await rpc({type:"stop"});
      const comparison=await json(prefix+"/map/roles?left="+sid+"&right="+admin);
      assert.equal(comparison.left.role,"member");
      assert.equal(comparison.right.role,"admin");
      assert.deepEqual(comparison.observations.find(r=>r.path==="/api/items/latest").right,{"200":1});
      assert.deepEqual(comparison.observations.find(r=>r.path==="/api/items/latest").left,{});
      await until(()=>evalIn(view,"[...document.querySelector('#role-right').options].some(o=>o.value==="+JSON.stringify(admin)+")"),"역할별 세션 UI 갱신");
      await evalIn(view,"document.querySelector('#role-left').value="+JSON.stringify(sid)+"; document.querySelector('#role-right').value="+JSON.stringify(admin)+"; document.querySelector('#compare-roles').closest('details').open=true; document.querySelector('#compare-roles').click()");
      await until(()=>evalIn(view,"[...document.querySelectorAll('#role-results tbody tr')].some(t=>['/api/items/latest','이 세션에서 미관찰','200 × 1'].every(x=>t.textContent.includes(x)))"),"역할 비교 응답 표시");
      const anchor=recent.requests.find(r=>r.fid===firstId);
      await until(async()=> (await json(prefix+"/endpoints/"+anchor.endpoint_id)).openapi_sample?.payload.responses["200"],"OpenAPI 관찰 기반 스키마");
      await exerciseSessionCards({cdp,attach,evalIn,sid,firstId});
      console.log(JSON.stringify({browser:Browser,session:sid,action:matched.temporal.label,endpoint:matched.method+" "+matched.path,
        flow:firstId,jsFile:edge.evidence_ref.file,line:edge.evidence_ref.line,column:edge.evidence_ref.column,
        nodes:data.nodes.length,edges:data.edges.length,graphRendered:true,actionPanel:true,
        jsOnlyInitial:initial.length,jsOnlyAfterPost:1,jsOnlyAfterGet:0,reviewState:final.review,
        liveRows:recent.requests.length,liveObservations:16,viewportPreserved:true, autoCorrelation:true, autoJs:true,
        roleComparison:true, schema:true, sensitiveHints:analysis.sensitive_candidates.length, reviewNote:true,
        sessionCards:true, arrowEvidence:true}));
      return;
    }
    // 같은 브라우저 페이지에서 5개 요청을 동시에 발생시킨다.
    await evalIn(page,"Promise.all(Array.from({length:5},()=>fetch('/api/items/detail?id=7',{method:'POST'}))).then(rs=>rs.every(r=>r.ok))");
    await until(async () => (await json(eventUrl)).filter(e=>e.kind==="NETWORK_RESPONSE" && e.path==="/api/items/detail").length===6);
    await until(async () => (await json(prefix+"/summary")).observations>=7);
    const ambiguous=await until(async()=>{
      const rows=(await refresh()).filter(r=>r.path==="/api/items/detail" && r.state==="AMBIGUOUS");
      return rows.length>=5 && rows;
    });
    const boardTarget=await cdp.call("Target.createTarget",{url:base+"/correlations"});
    const board=await attach(boardTarget);
    await until(()=>evalIn(board,"document.querySelectorAll('[data-state=AMBIGUOUS]').length>=5"));
    await evalIn(board,"document.querySelector('[data-state=AMBIGUOUS] button').click()");
    await until(async()=> (await json(results)).some(r=>r.state==="MANUAL_VERIFIED"));
    const verified=(await json(results)).find(r=>r.state==="MANUAL_VERIFIED");
    assert.equal((await refresh()).find(r=>r.request===verified.request).state,"MANUAL_VERIFIED");
    await evalIn(board,"document.querySelector('[data-state=MANUAL_VERIFIED] .candidate button:nth-of-type(2)').click()");
    await until(async()=> (await json(results)).some(r=>r.request===verified.request && r.candidates.some(c=>c.review==="REJECTED")));
    const final=await refresh();
    assert(final.find(r=>r.request===verified.request).candidates.some(c=>c.review==="REJECTED"));
    await rpc({type:"stop"});
    console.log(JSON.stringify({browser:Browser, session:sid, firstFlow:firstId, firstAction:matched.temporal.label,
      firstStatus:matched.selected.status, concurrentAmbiguous:ambiguous.length, verifiedPersisted:true,
      rejectedPersisted:true, rendered:true, offsetMs:matched.selected.delta_ms}));
  } finally {
    cdp.close();
  }
})().catch(error=>{console.error(error.stack);process.exitCode=1});
