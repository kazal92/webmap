// 격리된 WSL Chrome과 p2_site.py --audit 전용 수용 시험.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const base = process.env.WEBMAP_P2_BASE || "http://127.0.0.1:8766";
const debug = process.env.WEBMAP_P2_DEBUG || "http://127.0.0.1:9230";
const local = ".p2-local";
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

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

(async () => {
  const {webSocketDebuggerUrl, Browser} = await json(debug+"/json/version");
  assert.match(Browser,/Chrome\//);
  const cdp = await connect(webSocketDebuggerUrl);
  const baseSession = base+"/api/v1/projects/shop/browser/sessions";
  const hold = local+"/hold-ack";
  try {
    const targets = async () => (await cdp.call("Target.getTargets")).targetInfos;
    const extensionId = process.env.WEBMAP_TEST_EXTENSION_ID || (await targets()).find(t=>t.type==="service_worker" && t.url.endsWith("/worker.js"))?.url.split("/")[2];
    if (!extensionId) throw Error("확장 ID를 WEBMAP_TEST_EXTENSION_ID에 지정하세요");
    const ext = "chrome-extension://" + extensionId;
    const shopUrl = base+"/shop?trial="+crypto.randomUUID();
    const site = await cdp.call("Target.createTarget",{url:shopUrl});
    const attach = async id => {
      const {sessionId} = await cdp.call("Target.attachToTarget",{targetId:id,flatten:true});
      return (method,params) => cdp.call(method,params,sessionId);
    };
    const shop = await attach(site.targetId);
    const popupTarget=await cdp.call("Target.createTarget",{url:ext+"/popup.html"});
    const popup = await attach(popupTarget.targetId);
    async function evaluate(target,expression) {
      const r=await target("Runtime.evaluate",{expression,awaitPromise:true,returnByValue:true,userGesture:true});
      if (r.exceptionDetails) throw Error(r.exceptionDetails.exception?.description || "Chrome 평가 실패");
      return r.result.value;
    }
    const rpc=async obj => {
      const result=await evaluate(popup,"chrome.runtime.sendMessage("+JSON.stringify(obj)+")");
      if (result.error) throw Error(result.error);
      return result.value;
    };
    await until(()=>evaluate(shop,"!!document.querySelector('#list')"),"상품 페이지");
    await until(()=>evaluate(popup,"!!globalThis.chrome?.runtime?.sendMessage"),"확장 팝업");
    const key = fs.readFileSync(local+"/pairing-key","utf8").trim();
    const connection = {server:base,key};
    const cfg = await rpc({type:"config",connection});
    const tab = await evaluate(popup,"chrome.tabs.query({}).then(t=>t.find(x=>x.url==="+JSON.stringify(shopUrl)+").id)");
    await rpc({type:"stop"});
    console.log("Chrome 연결 및 확장 조회 완료");
    await rpc({type:"start",tab,project:"shop",origin:cfg[0].origins[0],feature:"상품 조회",role:"member"});
    const current = await evaluate(popup,"chrome.storage.local.get('capture').then(s=>s.capture.active.session)");
    const events = () => json(baseSession+"/"+current+"/events");
    try {await until(async () => { const r=await fetch(baseSession+"/"+current+"/events"); return r.ok && (await r.json()).length===2; }, "세션 시작");}
    catch(e){console.log(await evaluate(popup,"chrome.storage.local.get('capture').then(({capture:s})=>({error:s.error,queue:s.queue.length}))"));throw e;}
    const dashboard = await cdp.call("Target.createTarget",{url:base+"/browser"});
    const board = await attach(dashboard.targetId);
    await cdp.call("Target.activateTarget",{targetId:site.targetId});

    async function click(selector) {
      const {x,y}=await evaluate(shop,"(()=>{const r=document.querySelector("+JSON.stringify(selector)+").getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}})()");
      await shop("Input.dispatchMouseEvent",{type:"mousePressed",x,y,button:"left",clickCount:1});
      await shop("Input.dispatchMouseEvent",{type:"mouseReleased",x,y,button:"left",clickCount:1});
    }

    fs.writeFileSync(hold,"");
    await click("#private");
    await click("#list");
    await until(()=>evaluate(shop,"!document.querySelector('#detail').disabled"),"목록 요청 응답");
    await click("#detail");
    await until(()=>evaluate(shop,"document.querySelector('#modal').open && location.pathname==='/shop'"),"상세 모달");
    await until(async () => (await events()).some(e=>e.kind==="VIEW_CHANGE"),"화면 변화 저장");
    const queue = await evaluate(popup,"chrome.storage.local.get('capture').then(s=>s.capture.queue)");
    assert(queue.length>0);
    assert(!JSON.stringify(queue).includes("P2_PRIVATE"));
    const beforeRestart = await events();
    const worker = await until(async () => (await targets()).find(t=>t.url===ext+"/worker.js"));
    await popup("ServiceWorker.enable",{});
    await popup("ServiceWorker.stopAllWorkers",{});
    await until(async()=>!(await targets()).some(t=>t.targetId===worker.targetId),"서비스 워커 종료");
    fs.unlinkSync(hold);
    await rpc({type:"config",connection});
    await until(async()=>await evaluate(popup,"chrome.storage.local.get('capture').then(s=>s.capture.queue.length===0)"));
    const replayed = await events();
    assert(replayed.length >= beforeRestart.length);
    assert(beforeRestart.every(e=>replayed.some(r=>r.event_id===e.event_id)));
    assert.equal(new Set(replayed.map(e=>e.event_id)).size,replayed.length);
    assert.equal(replayed.length, Math.max(...replayed.map(e=>e.sequence)));
    assert(queue.every(q=>replayed.some(e=>e.event_id===q.event.event_id)));
    assert(!JSON.stringify(replayed).includes("P2_PRIVATE"));
    const items = replayed.filter(e=>e.kind==="CLICK");
    assert(items.some(e=>e.suppressed && e.label===null));
    assert.deepEqual(items.filter(e=>e.label).map(e=>e.label),["목록 열기","상세 보기"]);
    const sequence = ["PAGE_VIEW","CLICK","NETWORK_REQUEST","NETWORK_RESPONSE","CLICK","JS_RESOURCE","VIEW_CHANGE"];
    let cursor=0;
    for(const e of replayed) if(e.kind===sequence[cursor] && !(e.kind==="CLICK" && !e.label)) cursor++;
    assert.equal(cursor,sequence.length);
    assert(replayed.some(e=>e.kind==="NETWORK_REQUEST" && e.path==="/api/items" && e.query_keys.includes("page")));
    assert(replayed.some(e=>e.kind==="NETWORK_RESPONSE" && e.path==="/api/items/detail" && e.status===200));
    assert(replayed.some(e=>e.kind==="JS_RESOURCE" && e.path==="/detail-chunk.js"));
    assert(replayed.some(e=>e.kind==="VIEW_CHANGE" && e.label==="상품 상세"));
    await click("#close");
    await click("#redirect");
    await until(async () => (await events()).some(e=>e.kind==="NETWORK_RESPONSE" && e.redirect_step===1 && e.status===200),"리다이렉트 단계");
    const framePoint = await evaluate(shop,"(()=>{const f=document.querySelector('iframe'),r=f.getBoundingClientRect(),b=f.contentDocument.querySelector('#leaf').getBoundingClientRect();return {x:r.x+f.clientLeft+b.x+b.width/2,y:r.y+f.clientTop+b.y+b.height/2}})()");
    for(const type of ["mousePressed","mouseReleased"]) await shop("Input.dispatchMouseEvent",{type,...framePoint,button:"left",clickCount:1});
    await until(async () => (await events()).some(e=>e.kind==="CLICK" && e.label==="하위 버튼" && e.frame>0),"iframe 클릭");
    await rpc({type:"pause"});
    const paused=(await events()).length;
    await click("#list");
    await delay(500);
    assert.equal((await events()).length,paused);
    await rpc({type:"pause"});
    await click("#spa");
    await until(async()=> {const rows=await events(); return rows.some(e=>e.kind==="SPA_NAVIGATION") && rows.some(e=>e.kind==="CLICK" && e.label==="탭 이동");},"SPA 이벤트");
    const beforeOutside=(await events()).length;
    const outsideUrl=new URL("/shop",base);
    outsideUrl.hostname="localhost";
    await shop("Page.navigate",{url:outsideUrl.href});
    await until(()=>evaluate(shop,"location.hostname==='localhost' && document.querySelector('#list')?.isConnected"));
    await click("#list");
    await until(()=>evaluate(shop,"!document.querySelector('#detail').disabled"),"목록 요청 응답");
    await delay(600);
    assert.equal((await events()).length,beforeOutside);
    await shop("Page.navigate",{url:base+"/shop"});
    await until(()=>evaluate(shop,"location.hostname==='127.0.0.1' && document.querySelector('#list')?.isConnected"));
    await rpc({type:"stop"});
    const final=await until(async()=>{
      const rows=await events();
      return rows.some(e=>e.kind==="SESSION_END") && rows;
    });
    await click("#list");
    await delay(800);
    assert.equal((await events()).length,final.length);
    await cdp.call("Target.activateTarget",{targetId:dashboard.targetId});
    await until(()=>evaluate(board,"document.querySelector('#events')?.textContent.includes('목록 열기') && document.querySelector('#events').textContent.includes('상품 상세')"));
    const pending={
      project:"closed-fixture",server:base,session:crypto.randomUUID(),
      event:{event_id:crypto.randomUUID(),sequence:1,kind:"SESSION_START",
        at:new Date().toISOString(),origin:cfg[0].origins[0]}
    };
    await evaluate(popup,`chrome.storage.local.get("capture").then(({capture})=>
      chrome.storage.local.set({capture:{...capture,queue:[${JSON.stringify(pending)}]}}))`);
    await rpc({type:"start",tab,project:"shop",origin:cfg[0].origins[0],feature:"상품 조회",role:"member"});
    const reopened=await evaluate(popup,"chrome.storage.local.get('capture').then(({capture})=>capture.active.session)");
    await until(async()=>{
      const response=await fetch(baseSession+"/"+reopened+"/events");
      return response.ok && (await response.json()).length>=2;
    },"닫힌 프로젝트 기록이 있어도 새 세션 전송");
    await until(()=>evaluate(popup,"chrome.storage.local.get('capture').then(({capture})=>capture.queue.length===1 && capture.queue[0].project==='closed-fixture' && capture.error.includes('다시 열기'))"),"닫힌 프로젝트 기록 보관");
    await rpc({type:"stop"});
    const result = {
      measuredAt:new Date().toISOString(), browser:Browser, platform:await evaluate(shop,"navigator.platform"), session:current,
      expected:"화면·클릭·요청·응답·모달·JS 로드, 재전송 중복 0, 범위 밖 및 종료 후 0",
      clicks:items.filter(e=>e.label).map(e=>e.label), events:final.length,
      retriesChecked:queue.length, duplicateEvents:0, missingEvents:0, outsideEvents:0, afterStopEvents:0,
      sensitiveMarkers:0, iframe:true, redirect:true, pause:true, modal:"상품 상세", chunk:"/detail-chunk.js", dashboard:true,
      keyLength:key.length,blockedProjectRetained:true,openProjectDelivered:true
    };
    assert.match(result.platform,/Linux/);
    fs.writeFileSync(local+"/p2-result.json",JSON.stringify(result,null,2));
    console.log(JSON.stringify(result));
  } finally {
    if(fs.existsSync(hold)) fs.unlinkSync(hold);
    cdp.close();
  }
})().catch(error=>{console.error(error.message);process.exitCode=1;});
