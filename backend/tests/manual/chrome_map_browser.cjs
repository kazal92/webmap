const assert = require("node:assert/strict");

const [base, site, debug, other, mode] = process.argv.slice(2);
const api = base + "/api/v1/chrome/sessions";
const archive = base + "/api/v1/chrome/sites";
const reviewNote = "상세 조회 권한 확인 필요";
const delay = ms => new Promise(resolve => setTimeout(resolve,ms));

async function read(url, options) {
  const response = await fetch(url,options);
  assert(response.ok, url + " returned " + response.status);
  return response.json();
}

async function waitFor(fn, name, attempts = 100) {
  for (let attempt = 0; attempt < attempts; attempt++) {
    const result = await fn();
    if (result) return result;
    await delay(125);
  }
  throw new Error("대기 시간 초과 · " + name);
}

async function connect(url) {
  const channel = new WebSocket(url);
  await new Promise((resolve,reject) => {
    channel.addEventListener("open",resolve,{once:true});
    channel.addEventListener("error",reject,{once:true});
  });
  const waiting = new Map();
  let counter = 0;
  channel.addEventListener("message", ({data}) => {
    const message = JSON.parse(data);
    if (!waiting.has(message.id)) return;
    const job = waiting.get(message.id);
    waiting.delete(message.id);
    clearTimeout(job.timer);
    if (message.error) job.reject(new Error(message.error.message));
    else job.resolve(message.result);
  });
  function call(method,params={},sessionId) {
    const id = ++counter;
    return new Promise((resolve,reject) => {
      const timer = setTimeout(() => {
        waiting.delete(id);
        reject(new Error(method + " 시간 초과"));
      },10_000);
      waiting.set(id,{resolve,reject,timer});
      channel.send(JSON.stringify({id,method,params,sessionId}));
    });
  }
  return {call,close:() => channel.close()};
}

(async () => {
  const version = await read(debug + "/json/version");
  const connection = await connect(version.webSocketDebuggerUrl);
  const cdp = connection.call;
  try {
    async function target(url) {
      const {targetId} = await cdp("Target.createTarget",{url});
      const {sessionId} = await cdp("Target.attachToTarget",{targetId,flatten:true});
      const call = (method,params) => cdp(method,params,sessionId);
      call.targetId = targetId;
      return call;
    }
    async function evaluate(tab, expression) {
      const output = await tab("Runtime.evaluate",{expression,awaitPromise:true,returnByValue:true,userGesture:true});
      if (output.exceptionDetails) throw new Error(output.exceptionDetails.exception?.description || "브라우저 실행 오류");
      return output.result.value;
    }
    function uiClick(tab, selector) {
      return evaluate(tab,"document.querySelector(" + JSON.stringify(selector) + ").click()");
    }
    const selectRoute = (dashboard, path) => evaluate(dashboard,
      "[...document.querySelectorAll('[data-route]')].find(el => el.textContent.startsWith(" + JSON.stringify(path) + ")).click()");
    if (mode === "restore") {
      assert.deepEqual(await read(api), []);
      const saved = await read(archive);
      assert.equal(saved.length,1);
      const dashboard = await target(base + "/chrome-map?project=" + saved[0].project);
      await waitFor(() => evaluate(dashboard,"document.querySelector('#route-tree')?.textContent.includes('GET /api/items/{id}/detail')"),"재시작 후 저장 지도");
      await selectRoute(dashboard,"GET /api/items/{id}/detail");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#review-note').value === " + JSON.stringify(reviewNote)),"저장된 메모 복원");
      assert.equal(await evaluate(dashboard,"document.querySelector('#review-state').value"), "NEEDS_REVIEW");
      assert(await evaluate(dashboard,"document.querySelector('#saved-positions').textContent.includes('.js:')"));
      assert(await evaluate(dashboard,"document.querySelector('#saved-statuses').textContent.includes('200')"));
      assert(await evaluate(dashboard,"document.querySelector('#exchange').hidden"));
      await uiClick(dashboard,"[data-view=strings]");
      assert(await evaluate(dashboard,"!document.querySelector('#strings').hidden && !document.querySelector('#saved-strings-info').hidden"));
      await uiClick(dashboard,"[data-view=analysis]");
      assert(await evaluate(dashboard,"!document.querySelector('#analysis').hidden && !document.querySelector('#saved-analysis-info').hidden"));
      await evaluate(dashboard,"document.querySelector('#project-name').value='삭제 시험 프로젝트';document.querySelector('#project-form').requestSubmit()");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#projects').selectedOptions[0]?.text==='삭제 시험 프로젝트'"),"삭제할 시험 프로젝트 준비");
      await evaluate(dashboard,"window.confirm=(message)=>{window.fixtureConfirm=message;return false;}");
      await uiClick(dashboard,"#project-delete");
      assert(await evaluate(dashboard,"window.fixtureConfirm.includes('삭제 시험 프로젝트') && window.fixtureConfirm.includes('검토 메모')"));
      assert((await read(base + "/api/v1/chrome/projects")).some(project => project.name === "삭제 시험 프로젝트"));
      await evaluate(dashboard,"window.confirm=()=>true");
      await uiClick(dashboard,"#project-delete");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#project-feedback').textContent.includes('삭제했어요')"),"프로젝트 삭제 반영");
      assert(!(await read(base + "/api/v1/chrome/projects")).some(project => project.name === "삭제 시험 프로젝트"));
      assert.equal((await read(archive))[0].project,saved[0].project);
      console.log(JSON.stringify({restarted:true, savedMap:true, reviewNoteRestored:true, codeLocationRestored:true,
        savedTabsVisible:true, projectDeleteWithConfirmation:true}));
      return;
    }
    const worker = await waitFor(async () => (await cdp("Target.getTargets"))
      .targetInfos.find(t => t.type === "service_worker" && /^chrome-extension:\/\/[a-p]{32}\/worker\.js$/.test(t.url)), "캡처 확장");
    const ext = worker.url.slice(0, -"/worker.js".length);
    let browserPage = await target(site + "/");
    let popup = await target(ext + "/popup.html");
    const dashboard = await target(base + "/chrome-map");
    await waitFor(() => evaluate(dashboard,"!!document.querySelector('#projects')?.options.length"),"프로젝트 목록");
    await evaluate(dashboard,"document.querySelector('#project-name').value='상품몰 재점검';document.querySelector('#project-form').requestSubmit()");
    const selectedProject = await waitFor(async () => (await read(base + "/api/v1/chrome/projects"))
      .find(item => item.name === "상품몰 재점검"),"프로젝트 생성");
    await waitFor(() => evaluate(browserPage,"!!document.querySelector('#detail')"), "Next.js 버튼");
    try {
      await waitFor(() => evaluate(popup,"!!globalThis.chrome?.runtime && typeof statusPort !== 'undefined' && !!statusPort"), "확장 팝업 초기화");
    } catch (error) {
      const page = await evaluate(popup,"({url:location.href,title:document.title,text:document.body?.innerText.slice(0,200)})");
      throw new Error(error.message + " · " + JSON.stringify(page));
    }
    let tab = await evaluate(popup,"chrome.debugger.getTargets().then(ts => ts.find(t => t.url === "
      + JSON.stringify(site + "/") + ").tabId)");
    await evaluate(popup,"document.querySelector('#server').value=" + JSON.stringify(base));
    await evaluate(popup,"tab = {id:" + tab + "}; refresh()");
    assert(await evaluate(popup,"document.querySelector('#project-controls').hidden && document.querySelector('#start').disabled"));
    await evaluate(popup,"document.querySelector('#key').value='wrong-fixture-key'");
    await uiClick(popup,"#connect");
    await waitFor(() => evaluate(popup,"document.querySelector('#connection-status').dataset.tone==='error' && document.querySelector('#project-controls').hidden"),"잘못된 등록 키 거절");
    await evaluate(popup,"document.querySelector('#key').value=''");
    await uiClick(popup,"#connect");
    await waitFor(() => evaluate(popup,"document.querySelector('#connection-status').textContent==='연결됨' && !document.querySelector('#project-controls').hidden"),"빈 등록 키로 연결과 프로젝트 표시");
    assert.deepEqual(await read(api), []);
    await evaluate(popup,"document.querySelector('#project').value=" + JSON.stringify(selectedProject.id) + "; render()");
    assert(await evaluate(popup,"!document.querySelector('#start').disabled"),"수집 시작 버튼 활성화");
    await uiClick(popup,"#start");
    const start = await waitFor(async () => {
      const state = await evaluate(popup,"({enabled:!document.querySelector('#stop').disabled,status:document.querySelector('#status').textContent})");
      if (!state.enabled && /오류|확인하세요|선택하세요|403|422|debugg/i.test(state.status)) throw new Error(state.status);
      if (!state.enabled) return null;
      return (await read(api)).find(s => s.state === "active");
    },"세션 시작").catch(async error => {
      const status = await evaluate(popup,"document.querySelector('#status').textContent");
      throw new Error(error.message + (status ? " · " + status : ""));
    });
    const capture = api + "/" + start.id;
    assert.equal(start.project,selectedProject.id);

    await browserPage("Page.navigate",{url:site + "/?trial=real"});
    await waitFor(() => evaluate(browserPage,"location.search === '?trial=real' && !!document.querySelector('#detail')"), "캡처 후 페이지");
    const initial = await waitFor(async () => {
      const data = await read(capture + "/map");
      return data.routes.some(r => r.path === "/api/items/preview") && data;
    }, "초기 청크와 JS 전용 경로");
    await uiClick(browserPage,"#detail");
    await waitFor(async () => (await read(capture + "/map")).routes.some(route => route.method === "GET" && route.path === "/api/items/42/detail" && route.records.length), "연결 해제 전 요청");
    const count = (await read(api)).find(session => session.id === start.id).record_count;
    await waitFor(() => evaluate(popup,"document.querySelector('#status').textContent.includes('서버에 저장 " + count + "건')"),"클릭 없이 서버 수집 건수 갱신");
    await uiClick(popup,"#pause");
    const paused = await waitFor(async () => (await read(api)).find(session => session.id === start.id && session.state === "paused"),"일시 중지");
    await evaluate(browserPage,"fetch('/api/items/popup-paused').then(response=>response.text())");
    assert.equal((await read(api)).find(session => session.id === start.id).record_count,paused.record_count);
    await cdp("Target.closeTarget",{targetId:popup.targetId});
    popup = await target(ext + "/popup.html");
    await waitFor(() => evaluate(popup,"typeof statusPort !== 'undefined' && !!statusPort && document.querySelector('#connection-status').textContent==='연결됨'"),"팝업을 다시 열어 연결 복원");
    await evaluate(popup,"tab = {id:" + tab + "}; refresh()");
    await waitFor(() => evaluate(popup,"document.querySelector('#start').textContent==='캡처 재개' && document.querySelector('#status').textContent.includes('일시 중지') && !document.querySelector('#stop').disabled"),"일시 중지 상태 복원");
    await uiClick(popup,"#start");
    await waitFor(async () => (await read(api)).some(session => session.id === start.id && session.state === "active" && session.generation === 2),"일시 중지한 세션 재개");
    await waitFor(() => evaluate(popup,"document.querySelector('#status').textContent.includes('캡처 중')"),"재개 상태 표시");
    await cdp("Target.closeTarget",{targetId:browserPage.targetId});
    await waitFor(async () => (await read(api)).some(session => session.id === start.id && session.state === "detached"), "Chrome 연결 해제");
    const resumedUrl = site + "/?trial=resume";
    browserPage = await target(resumedUrl);
    await waitFor(() => evaluate(browserPage,"!!document.querySelector('#save')"),"이어 탐색할 새 탭");
    tab = await evaluate(popup,"chrome.debugger.getTargets().then(ts => ts.find(t => t.url === "
      + JSON.stringify(resumedUrl) + ").tabId)");
    await evaluate(popup,"tab = {id:" + tab + "}; refresh()");
    await waitFor(() => evaluate(popup,"!document.querySelector('#start').disabled"),"캡처 시작 버튼 활성화");
    await uiClick(popup,"#start");
    await waitFor(async () => {
      const active = await evaluate(popup,"!!current?.active && !document.querySelector('#stop').disabled");
      return active && (await read(api)).some(session => session.id === start.id && session.state === "active" && session.generation === 3);
    },"같은 세션으로 캡처 재개");
    await uiClick(browserPage,"#save");
    await uiClick(browserPage,"#redirect");
    await uiClick(browserPage,"#encoded");
    const encodedPath = "/api/items/" + encodeURIComponent("상품 목록");
    const map = await waitFor(async () => {
      const data = await read(capture + "/map");
      if (["GET","POST"].every(method => data.routes.some(r => r.path === "/api/items/42/detail" &&
           r.method === method && r.records.some(x => x.status === 200))) &&
          [encodedPath,"/api/items/redirected"].every(path => data.routes.some(r => r.path === path && r.records.length)) &&
          data.routes.some(r => r.path === "/api/items/export")) return data;
    },"GET·POST·리다이렉트 기록");
    assert(map.assets.filter(a => a.status === "OK").length >= 2);
    const delayed = map.assets.filter(asset => asset.status === "OK" && !initial.assets.some(before => before.id === asset.id));
    assert(map.sensitive.some(r => r.kind === "HARDCODED_CREDENTIAL" && delayed.some(asset => asset.id === r.asset)));
    assert(map.routes.some(r => r.path === "/api/items/export" && r.sources.includes("STRING") && !r.records.length));
    assert(map.routes.some(r => r.path === "/api/redirect" && r.records[0].status === 302));
    const redirect = await read(capture + "/records/" + map.routes.find(r => r.path === "/api/redirect").records[0].id);
    const redirected = await read(capture + "/records/" + map.routes.find(r => r.path === "/api/items/redirected").records[0].id);
    const header = (headers,name) => Object.entries(headers || {}).find(([key]) => key.toLowerCase() === name)?.[1];
    assert.equal(redirect.wire_status,302);
    assert.equal(header(redirect.wire_response_headers,"x-fixture-stage"),"redirect");
    assert.equal(redirected.wire_status,200);
    assert.equal(header(redirected.wire_response_headers,"x-fixture-stage"),undefined);
    const encoded = await read(capture + "/records/" + map.routes.find(r => r.path === encodedPath).records[0].id + "/references");
    assert(encoded.some(row => row.match === "EXACT"));
    const get = map.routes.find(r => r.path === "/api/items/42/detail" && r.method === "GET");
    const post = map.routes.find(r => r.path === "/api/items/42/detail" && r.method === "POST");
    const refs = await read(capture + "/records/" + get.records[0].id + "/references");
    assert(refs.some(r => r.match === "TEMPLATE"), JSON.stringify(refs));
    const details = await read(capture + "/records/" + post.records[0].id);
    assert(details.initiator.length > 0);
    assert.equal(JSON.parse(details.request_body.text).label,"LOCAL_FIXTURE_POST");
    assert.equal(JSON.parse(details.response_body.text).echo,"LOCAL_FIXTURE_POST");
    assert(details.fields.some(f => f.names.includes("label")));
    assert(details.response_headers["X-Fixture-Response"] || details.response_headers["x-fixture-response"]);

    await evaluate(browserPage,"(async()=>{await (await fetch('/api/cache-proof')).text();await (await fetch('/api/cache-proof')).text()})()");
    const cached = await waitFor(async () => {
      const path = (await read(capture + "/map")).routes.find(r => r.path === "/api/cache-proof");
      if (path?.records.length === 2) return Promise.all(path.records.map(row => read(capture + "/records/" + row.id)));
    }, "캐시 재요청 기록");
    assert(cached.some(row => row.cached), "Chrome이 기록한 캐시 재사용 여부");

    await evaluate(browserPage,"(async()=>{for(let i=0;i<2;i++) await (await fetch('/api/revalidate-proof')).text()})()");
    const revalidated = await waitFor(async () => {
      const path = (await read(capture + "/map")).routes.find(r => r.path === "/api/revalidate-proof");
      if (path?.records.some(row => row.wire_status === 304)) return path.records.find(row => row.wire_status === 304);
    },"캐시 재검증 304");
    const network = await read(capture + "/records/" + revalidated.id);
    assert.equal(network.status,200);
    assert.equal(header(network.wire_request_headers,"if-none-match"),'"webmap-local-fixture"');
    assert.equal(header(network.wire_response_headers,"x-fixture-stage"),"revalidated");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#route-tree')?.textContent.includes('/api/revalidate-proof')"),"캐시 재검증 지도");
    await evaluate(dashboard,"[...document.querySelectorAll('[data-route]')].find(el => el.textContent.startsWith('GET /api/revalidate-proof')).click()");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#response-raw').textContent.includes('실제 전송 304 · 브라우저 응답 200')"),"전송 304와 브라우저의 200 표시");

    await waitFor(() => evaluate(dashboard,"document.querySelector('#route-tree')?.textContent.includes('POST /api/items/42/detail')"),"지도 렌더링");
    await evaluate(dashboard,"[...document.querySelectorAll('[data-route]')].find(el => el.textContent.startsWith('GET /api/items/42/detail')).click()");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#response-raw').textContent.includes('LOCAL_FIXTURE_GET')"),"요청·응답 표시");
    await waitFor(() => evaluate(dashboard,"!document.querySelector('#review-save').disabled"),"실시간 경로의 검토 편집 활성화");
    await evaluate(dashboard,"(()=>{const state=document.querySelector('#review-state');state.value='NEEDS_REVIEW';state.dispatchEvent(new Event('change'));const note=document.querySelector('#review-note');note.value="
      + JSON.stringify(reviewNote) + ";note.dispatchEvent(new Event('input'));})()");
    await uiClick(dashboard,"#review-save");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#review-result').textContent.includes('저장했습니다')"),"실시간 지도에서 메모 저장");
    await waitFor(() => evaluate(dashboard,"!document.querySelector('#evidence').hidden && document.querySelector('#evidence-list').textContent.includes('템플릿 일치') && document.querySelector('#evidence-list').textContent.includes('실제 요청 시작 위치')"),"JS 근거 기본 펼침");
    assert(await evaluate(dashboard,"!document.querySelector('#route-tree').textContent.includes('/api/items/export')"));
    await uiClick(dashboard,"#show-js-routes");
    assert(await evaluate(dashboard,"[...document.querySelectorAll('[data-method=unknown]')].some(el => el.parentElement.textContent.includes('/api/items/export'))"));
    assert(await evaluate(dashboard,"[...document.querySelectorAll('[data-method=unknown]')].some(el => el.textContent==='미확인' && el.parentElement.textContent.includes('/api/items/export') && el.parentElement.querySelector('.source-dot')?.title==='문자열 참조')"));
    await uiClick(dashboard,"#show-js-routes");
    await uiClick(dashboard,'[data-branch="/api/items"]');
    const beforeTree = (await read(api)).find(session => session.id === start.id).record_count;
    await evaluate(browserPage,"fetch('/api/tree-after').then(r=>r.text())");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#status').textContent.includes('수집 " + (beforeTree + 1) + "건')"),"새 요청 지도 갱신");
    assert(await evaluate(dashboard,"document.querySelector('[data-branch=\"/api/items\"]').getAttribute('aria-expanded')==='false' && document.querySelector('#route-title').textContent.includes('/api/items/42/detail')"));
    await uiClick(dashboard,'[data-branch="/api/items"]');
    await evaluate(dashboard,"[...document.querySelectorAll('#evidence-list .row')].find(row => row.textContent.includes('템플릿 일치')).querySelector('button').click()");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#source-code').textContent.includes('/detail')"),"JS 코드 위치 미리보기");
    await uiClick(dashboard,"[data-view=strings]");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#string-list').children.length >= 80"),"문자열 첫 페이지");
    await evaluate(dashboard,"(()=>{const scroll=document.querySelector('#string-scroll');scroll.scrollTop=scroll.scrollHeight;scroll.dispatchEvent(new Event('scroll'));})()");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#string-list').children.length > 80"),"문자열 스크롤 추가 로드");
    await evaluate(dashboard,"const input=document.querySelector('#string-query');input.value='/api/items/export';input.dispatchEvent(new Event('input'))");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#string-list').textContent.includes('/api/items/export')"),"문자열 검색");
    await uiClick(dashboard,"#string-list button");
    await waitFor(() => evaluate(dashboard,"document.querySelectorAll('#occurrence-list button').length === 2"),"문자열 중복 위치");
    assert(await evaluate(dashboard,"document.querySelector('#occurrence-type').textContent==='URL·경로' && document.querySelector('#string-list > button').textContent==='/api/items/export'"));

    await evaluate(browserPage, "(async()=>{for(let start=0;start<33;start+=6) await Promise.all(Array.from({length:Math.min(6,33-start)},(_,i)=>new Promise((ok,fail)=>{const s=document.createElement('script');s.src='/fixtures/queue/chunk-'+(start+i)+'.js';s.onload=ok;s.onerror=fail;document.head.append(s);})))})()");
    await uiClick(dashboard,"[data-view=routes]");
    await evaluate(browserPage,"fetch('/api/items/while-analyzing').then(r=>r.text())");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#route-tree').textContent.includes('GET /api/items/while-analyzing')"),"분석 중 HTTP 경로 표시");
    assert((await read(capture + "/map")).assets.some(asset => asset.status === "PENDING"));
    await waitFor(async () => {
      const data = await read(capture + "/map");
      return data.assets.filter(asset => asset.url.includes("/fixtures/queue/") && asset.status === "OK").length === 33;
    },"33개 청크 순차 분석",600).catch(async error => {
      const assets = (await read(capture + "/map")).assets.filter(asset => asset.url.includes("/fixtures/queue/"));
      const states = {};
      for (const asset of assets) states[asset.status] = (states[asset.status] || 0) + 1;
      const session = (await read(api)).find(item => item.id === start.id);
      throw new Error(error.message + " · " + JSON.stringify({states,recordCount:session.record_count,analyzing:session.analyzing}));
    });

    const streaming = await evaluate(browserPage,"(async()=>{const r=await fetch('/api/stream-proof');window.fixtureReader=r.body.getReader();await window.fixtureReader.read();return r.status})()");
    assert.equal(streaming,200);
    await uiClick(popup,"#stop");
    const stopped = await waitFor(async () => (await read(api)).find(s => s.id === start.id && s.state === "user"),"캡처 종료");
    await waitFor(() => evaluate(popup,"document.querySelector('#status').textContent.includes('캡처 종료') && document.querySelector('#stop').disabled"),"종료 상태 표시");
    const afterStop = await read(capture + "/map");
    const stream = afterStop.routes.find(r => r.path === "/api/stream-proof");
    assert.equal(stream.records.length,1);
    const interrupted = await read(capture + "/records/" + stream.records[0].id);
    assert.equal(interrupted.status,200);
    assert.equal(interrupted.interrupted,true);
    assert.equal(interrupted.response_body.state,"interrupted");
    await uiClick(dashboard,"[data-view=routes]");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#route-tree')?.textContent.includes('/api/stream-proof')"),"중단된 요청 지도").catch(async error => {
      const state = await evaluate(dashboard,"({status:document.querySelector('#status').textContent,session:sessionId,loading:refreshRunning,revision:mapRevision,view:currentView,hasStream:sessionData.routes.some(route=>route.path==='/api/stream-proof')})");
      throw new Error(error.message + " · " + JSON.stringify({dashboard:state,capture:stopped}));
    });
    await evaluate(dashboard,"[...document.querySelectorAll('[data-route]')].find(el => el.textContent.startsWith('GET /api/stream-proof')).click()");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#response-raw').textContent.includes('캡처 종료로 본문 미완료')"),"미완료 응답 상태 표시");
    await uiClick(browserPage,"#after");
    await delay(350);
    assert.equal((await read(api)).find(s => s.id === start.id).record_count, stopped.record_count);

    await evaluate(popup,"refresh()");
    await uiClick(popup,"#start");
    const outsideSession = await waitFor(async () => (await read(api)).find(s => s.state === "active"), "범위 시험 시작");
    assert.notEqual(outsideSession.id, start.id);
    assert.equal(outsideSession.site, start.site);
    await browserPage("Page.navigate",{url:other});
    const final = await waitFor(async () => (await read(api)).find(s => s.id === outsideSession.id && s.state === "outside_scope"), "범위 밖 탐색 종료");
    assert.equal(final.record_count,0);
    console.log(JSON.stringify({
      Chrome:version.Browser, analyzedChunks:map.assets.filter(a => a.status === "OK").length,
      delayedChunk:true, queuedChunks:33, httpDuringAnalysis:true, sameSessionResume:true, project:selectedProject.name,
      connectionKeyVerified:true, liveSavedCount:true, pauseAndResume:true, continuedSavedProject:true,
      observedOnlyTree:true, collapsePreserved:true,
      getPost:true, redirect:true, cache:true, wire304AndBrowser200:true, encodedPath:true,
      interruptedAfterStop:true, requestResponse:true, initiator:true, template:true,
      stringOccurrences:2, sensitive:true, stopped:true, outsideScope:true, routes:map.routes.length,
    }));
  } finally {
    connection.close();
  }
})().catch(error => {console.error(error);process.exitCode=1;});
