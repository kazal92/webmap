const assert = require("node:assert/strict");
const http = require("node:http");
const net = require("node:net");

const [base, site, debug, other, mode] = process.argv.slice(2);
const api = base + "/api/v1/chrome/sessions";
const archive = base + "/api/v1/chrome/sites";
const reviewNote = "  상세 조회 ?page=2\nCookie: SYNTHETIC_REVIEW_VALUE  ";
const delay = ms => new Promise(resolve => setTimeout(resolve,ms));

async function read(url, options) {
  const response = await fetch(url,options);
  assert(response.ok, url + " returned " + response.status);
  return response.json();
}

async function receiveCopiedRequest(raw) {
  let observed;
  const receiver = http.createServer(async (request,response) => {
    const parts = [];
    for await (const bytes of request) parts.push(bytes);
    observed = {target:request.url, method:request.method, host:request.headers.host,
      length:request.headers["content-length"], body:Buffer.concat(parts).toString("utf8")};
    response.setHeader("Connection","close");
    response.end("accepted");
  });
  try {
    await new Promise(resolve => receiver.listen(0,"127.0.0.1",resolve));
    await new Promise((resolve,reject) => {
      const socket = net.connect(receiver.address().port,"127.0.0.1",() => socket.write(raw));
      let response = "";
      socket.setTimeout(3000,() => socket.destroy(new Error("로컬 HTTP 원문 검증 시간 초과")));
      socket.on("data",data => { response += data; });
      socket.on("error",reject);
      socket.on("end",() => /^HTTP\/1\.1 200 /.test(response) ? resolve() : reject(new Error(response)));
    });
    return observed;
  } finally {
    receiver.close();
  }
}

async function receiveCopiedResponse(raw) {
  const fixture = net.createServer(socket => socket.once("data",() => socket.end(raw)));
  try {
    await new Promise(resolve => fixture.listen(0,"127.0.0.1",resolve));
    return await new Promise((resolve,reject) => {
      const request = http.get({hostname:"127.0.0.1",port:fixture.address().port}, async response => {
        try {
          const parts = [];
          for await (const bytes of response) parts.push(bytes);
          resolve({status:response.statusCode,headers:response.headers,body:Buffer.concat(parts).toString("utf8")});
        } catch (error) {
          reject(error);
        }
      });
      request.setTimeout(3000,() => request.destroy(new Error("로컬 HTTP 응답 검증 시간 초과")));
      request.on("error",reject);
    });
  } finally {
    fixture.close();
  }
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
    const textBefore = "(node => {const range=document.createRange();range.selectNodeContents(node.parentNode);range.setEndBefore(node);return range.toString();})";
    const selectRouteSource = (dashboard, mode, view = "tree") => evaluate(dashboard,`(() => {
      const select = document.getElementById(${JSON.stringify(view + "-route-source")});
      select.value = ${JSON.stringify(mode)};
      select.dispatchEvent(new Event('change',{bubbles:true}));
    })()`);
    async function checkMessageModeOrder(dashboard, id) {
      const order = await evaluate(dashboard,`Array.from(document.getElementById(${JSON.stringify(id)}).querySelectorAll('[data-message-mode]'), node => node.textContent)`);
      assert.deepEqual(order,["요청","응답","나란히"]);
    }
    async function checkPrivacy(dashboard, scan) {
      await uiClick(dashboard,"[data-view=privacy]");
      await waitFor(() => evaluate(dashboard,"!!document.querySelector('#privacy-secret-status').textContent"),"Betterleaks 상태");
      if (scan) {
        if (process.env.WEBMAP_TEST_BETTERLEAKS_INSTALL) {
          await waitFor(() => evaluate(dashboard,"!document.querySelector('#privacy-install').hidden"),"Betterleaks 설치 버튼");
          await uiClick(dashboard,"#privacy-install");
          await waitFor(() => evaluate(dashboard,"document.querySelector('#privacy-install-result').textContent.includes('설치 완료') && document.querySelector('#privacy-install').hidden"),"Betterleaks 설치와 즉시 인식",400);
        }
        await waitFor(() => evaluate(dashboard,"document.querySelector('#privacy-coverage').textContent.includes('미분석')"),"저장된 HTTP 응답 분석 대기");
        await uiClick(dashboard,"#privacy-scan");
      }
      const resultRow = `[...document.querySelectorAll('#privacy-results .privacy-row')].find(el=>el.textContent.includes('$.seller.email'))`;
      await waitFor(() => evaluate(dashboard,"!!(" + resultRow + ")"),"민감정보 응답 후보",400);
      assert(await evaluate(dashboard,"document.querySelector('#privacy-results').textContent.includes('$.buyer.email')"));
      assert(await evaluate(dashboard,`(${resultRow}).querySelector('.privacy-match').textContent === 'buyer@example.test' &&
        (${resultRow}).querySelector('.privacy-tool').textContent === 'Presidio' && document.querySelector('#privacy-detail').hidden &&
        !document.querySelector('#privacy-results').textContent.includes('형식 일치')`));
      assert(await evaluate(dashboard,"document.querySelector('#privacy-status').hidden && !document.querySelector('#privacy-placeholder').hidden"));
      await uiClick(dashboard,"#privacy-status-toggle");
      assert(await evaluate(dashboard,"!document.querySelector('#privacy-status').hidden"));
      await uiClick(dashboard,"#privacy-status-toggle");
      await evaluate(dashboard,"window.beforePrivacyScroll=scrollY;(" + resultRow + ").querySelector('button').click()");
      await waitFor(() => evaluate(dashboard,`(() => {
        const mark = document.querySelector('#privacy-response-raw mark');
        return mark?.textContent === 'buyer@example.test' && ${textBefore}(mark).endsWith('"seller":{"email":"');
      })()`),"동일 이메일 중 선택한 필드만 원문 강조");
      assert(await evaluate(dashboard,"document.querySelector('#privacy-request-raw').textContent.startsWith('POST /api/items/retention-proof')"));
      assert(await evaluate(dashboard,`scrollY===window.beforePrivacyScroll &&
        (${resultRow}).querySelector('button').getAttribute('aria-pressed')==='true' &&
        (innerWidth<=760 || document.querySelector('#privacy-inspector').getBoundingClientRect().left > document.querySelector('#privacy-list').getBoundingClientRect().right)`));
      await checkMessageModeOrder(dashboard,"privacy-http-modes");
      const emailCategory = "#privacy-categories [data-entity=EMAIL_ADDRESS]";
      const ipCategory = "#privacy-categories [data-entity=IP_ADDRESS]";
      await uiClick(dashboard,emailCategory);
      await waitFor(() => evaluate(dashboard,`document.querySelector(${JSON.stringify(emailCategory)}).getAttribute("aria-pressed") === "true"
        && [...document.querySelectorAll('#privacy-results .privacy-row')].every(el=>el.dataset.entity==='EMAIL_ADDRESS')`),"이메일 유형 필터");
      await uiClick(dashboard,ipCategory);
      await waitFor(() => evaluate(dashboard,`document.querySelector(${JSON.stringify(ipCategory)}).getAttribute("aria-pressed") === "true"
        && document.querySelector('#privacy-results').textContent.includes('IP 주소')
        && document.querySelector('#privacy-results').textContent.includes('$.seller.email')`),"이메일과 IP 유형 동시 필터");
      await uiClick(dashboard,"#privacy-categories button:first-child");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#privacy-categories button:first-child').getAttribute('aria-pressed') === 'true'"),"전체 결과 보기");
      const typePrivacy = (term) => evaluate(dashboard,`(() => {
        const input = document.querySelector('#privacy-query');
        input.value = ${JSON.stringify(term)};
        input.dispatchEvent(new Event('input'));
      })()`);
      await typePrivacy("buyer@example.test");
      await waitFor(() => evaluate(dashboard,"document.querySelectorAll('#privacy-results .privacy-row').length===2 && [...document.querySelectorAll('.privacy-match code')].every(el=>el.textContent==='buyer@example.test')"),"전체 결과에서 매칭값 검색");
      await typePrivacy("");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#privacy-results').textContent.includes('10.0.0.5')"),"분석 결과 검색 초기화");
      async function selectFinding(scope, label, markSelector, expected, skipPath = null) {
        await evaluate(dashboard,`(() => {
          const select = document.querySelector('#privacy-scope');
          select.value = ${JSON.stringify(scope)};
          select.dispatchEvent(new Event('change'));
        })()`);
        const query = `[...document.querySelectorAll('#privacy-results .privacy-row')].find(
          el=>el.textContent.toLowerCase().includes(${JSON.stringify(label.toLowerCase())}) &&
            (${JSON.stringify(skipPath)} === null ||
             !el.closest('.privacy-group').querySelector('h3').textContent.endsWith(${JSON.stringify(skipPath)})))`;
        await waitFor(() => evaluate(dashboard,"!!(" + query + ")"),"민감정보 위치 " + label);
        assert.equal(await evaluate(dashboard,"(" + query + ").querySelector('.privacy-match code').textContent"),expected);
        await evaluate(dashboard,"(" + query + ").querySelector('button').click()");
        await waitFor(() => evaluate(dashboard,`document.querySelector(${JSON.stringify(markSelector)})?.textContent === ${JSON.stringify(expected)}`),
          "정확한 원문 강조 " + label);
      }
      await selectFinding("request","$.notify","#privacy-evidence mark","notice%40example.test");
      await selectFinding("request","$.email","#privacy-request-raw mark","local_only_http_person@example.com");
      await selectFinding("response","x-reply-to","#privacy-evidence mark","reply@example.test");
      await selectFinding("response","카드번호","#privacy-response-raw mark","4111111111111111");
      await selectFinding("response","$.debug.backendIp","#privacy-response-raw mark","10.0.0.5");
      await selectFinding("script","하드코딩된 인증정보 후보","#privacy-evidence mark",
        "SYNTHETIC_PRIVATE_314159","/secret-probe.js");
      const probes = `[...document.querySelectorAll('#privacy-results .privacy-group')]
        .find(group=>group.querySelector('h3').textContent.endsWith('/secret-probe.js'))`;
      const matchDetails = `(${probes})?.querySelector('[data-entity=URL] .privacy-expand')`;
      await waitFor(() => evaluate(dashboard,`!!(${matchDetails}) && !(${matchDetails}).open`),"긴 매칭값 미리보기");
      await evaluate(dashboard,`(${matchDetails}).querySelector('summary').click()`);
      assert.equal(await evaluate(dashboard,`(${matchDetails}).open && (${matchDetails}).querySelector('pre').textContent`),
        "https://assets.example.com/" + "x".repeat(112));
      const betterleaksReady = await evaluate(dashboard,
        "document.querySelector('#privacy-secret-status').textContent.startsWith('Betterleaks 1.')");
      if (process.env.WEBMAP_TEST_BETTERLEAKS || process.env.WEBMAP_TEST_BETTERLEAKS_INSTALL) assert(betterleaksReady,"Betterleaks 실행 가능");
      if (betterleaksReady) {
        await waitFor(() => evaluate(dashboard,`(${probes})?.querySelectorAll('[data-entity=SECRET_CANDIDATE]').length === 2`),
          "같은 값의 두 Betterleaks 후보 표시");
        const expression = `[...(${probes}).querySelectorAll('[data-entity=SECRET_CANDIDATE]')]`;
        assert(await evaluate(dashboard,`(${expression}).every(row=>row.querySelector('.privacy-tool').textContent==='Betterleaks' &&
          row.querySelector('.privacy-match code').textContent==='Qw7Qz1eT45jX8fM6vK9nB2rU5cP3pJ1L')`));
        for (const [index, key] of ["apiKey", "backupToken"].entries()) {
          await evaluate(dashboard,`(${expression})[${index}].querySelector('button').click()`);
          await waitFor(() => evaluate(dashboard,`(() => {
            const mark = document.querySelector('#privacy-evidence mark');
            return mark?.textContent === 'Qw7Qz1eT45jX8fM6vK9nB2rU5cP3pJ1L' &&
              mark.previousSibling.textContent.endsWith(${JSON.stringify(key + ':"')});
          })()`),"Betterleaks 원문 위치 " + key);
        }
        assert(await evaluate(dashboard,"!document.querySelector('#privacy-detection').open"));
        await uiClick(dashboard,"#privacy-detection summary");
        assert.match(await evaluate(dashboard,"document.querySelector('#privacy-detection-info').textContent"),/Betterleaks 1\.\S+ · \S+/);
      }
    }
    if (mode === "restore") {
      assert.deepEqual(await read(api), []);
      const saved = await read(archive);
      assert.equal(saved.length,1);
      const dashboard = await target(base + "/chrome-map?project=" + saved[0].project);
      await waitFor(() => evaluate(dashboard,"document.querySelector('#route-tree')?.textContent.includes('GET /api/items/{id}/detail')"),"재시작 후 저장 지도");
      assert(await evaluate(dashboard,"!document.querySelector('#sessions') && document.querySelector('#site-choice').hidden && !document.querySelector('#site-label').hidden"));
      assert(await evaluate(dashboard,`document.querySelector('header .project-controls #projects') &&
        document.querySelector('header #project-create').textContent==='생성' &&
        document.querySelector('header #project-delete').textContent==='삭제' &&
        !document.querySelector('header a[href="/map"]') &&
        document.querySelector('.map-toolbar #site-label') &&
        document.querySelector('#capture-status').hidden &&
        document.querySelector('#status').textContent===''`));
      await uiClick(dashboard,"#settings-open");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#settings-dialog').open && !document.querySelector('#settings-save').hidden"),"설정 열기");
      assert.equal(await evaluate(dashboard,"document.querySelector('#settings-port').textContent"), new URL(base).port);
      assert.equal(await evaluate(dashboard,"document.querySelector('#settings-host').textContent"), "127.0.0.1");
      assert.match(await evaluate(dashboard,"document.querySelector('#settings-config').textContent"), /chat\.toml$/);
      await evaluate(dashboard,"document.querySelector('#settings-key').value='7';document.querySelector('#settings-form').requestSubmit()");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#settings-message').textContent.includes('저장했어요')"),"등록 키 즉시 적용");
      assert.equal(await evaluate(dashboard,"document.querySelector('#settings-key').value"),"");
      assert(await evaluate(dashboard,"!document.querySelector('#settings-current-key').hidden && document.querySelector('#settings-current-key').textContent==='7'"));
      await uiClick(dashboard,"#settings-close");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#settings-current-key').hidden && document.querySelector('#settings-current-key').textContent===''"),"설정창 닫을 때 키 지우기");
      await uiClick(dashboard,"#settings-open");
      await waitFor(() => evaluate(dashboard,"!document.querySelector('#settings-current-key').hidden && document.querySelector('#settings-current-key').textContent==='7'"),"설정창에서 현재 키 바로 표시");
      await uiClick(dashboard,"#settings-clear");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#settings-key-state').textContent==='비어 있음'"),"등록 키 비우기");
      await uiClick(dashboard,"#settings-close");
      await selectRoute(dashboard,"GET /api/items/{id}/detail");
      await waitFor(() => evaluate(dashboard,"!document.querySelector('#route-http-panel').hidden && !document.querySelector('#exchange').hidden && document.querySelector('#request-raw').textContent.startsWith('GET /api/items/42/detail') && document.querySelector('#response-raw').textContent.includes('HTTP/1.1 200')"),"재시작 후 HTTP 요청과 응답 원문 복원");
      await uiClick(dashboard,"#route-review-tab");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#review-note').value === " + JSON.stringify(reviewNote)),"저장된 메모 복원");
      assert.equal(await evaluate(dashboard,"document.querySelector('#review-state').value"), "NEEDS_REVIEW");
      await uiClick(dashboard,"#route-js-tab");
      assert(await evaluate(dashboard,"!document.querySelector('#route-js-panel').hidden && !document.querySelector('#saved-evidence').hidden"));
      assert(await evaluate(dashboard,"document.querySelector('#saved-statuses').textContent.includes('200')"));
      await waitFor(() => evaluate(dashboard,"!!document.querySelector('#evidence-list .runtime-source')"),"재시작 후 Chrome 실행 위치 링크");
      await uiClick(dashboard,"#evidence-list .runtime-source");
      await waitFor(() => evaluate(dashboard,"!document.querySelector('#scripts').hidden && !!document.querySelector('#js-response-raw mark')"),"저장된 JS 원문에서 실행 위치 강조");
      assert(await evaluate(dashboard,"!document.querySelector('#js-http-modes').hidden && document.querySelector('#js-request-raw').textContent.startsWith('GET ') && document.querySelector('#js-response-raw').textContent.startsWith('HTTP/1.1 ') && !document.querySelector('#js-response-copy').disabled"));
      const savedMap = await read(archive + "/" + saved[0].id + "/map");
      const retention = savedMap.routes.find(row => row.path === "/api/items/retention-proof").records[0];
      const stored = await read(archive + "/" + saved[0].id + "/records/" + retention.id);
      assert.match(stored.request_body.text,/ARCHIVED_HTTP_LABEL/);
      assert.match(stored.response_body.text,/ARCHIVED_HTTP_LABEL/);
      assert(stored.url.includes("probe=LOCAL_ONLY_HTTP_QUERY"));
      assert(Object.values(stored.wire_request_headers || stored.request_headers).includes("Bearer LOCAL_ONLY_HTTP_AUTH"));
      assert.equal(JSON.parse(stored.request_body.text).email,"local_only_http_person@example.com");
      const savedCode = savedMap.assets.filter(row=>row.status === "OK");
      let detailAsset;
      for (const asset of savedCode) {
        const details = await read(archive + "/" + saved[0].id + "/scripts/" + asset.id);
        if (details.references.some(ref=>ref.path === "/api/items/export")) {
          detailAsset = new URL(asset.url).pathname;
          break;
        }
      }
      assert(detailAsset,"코드에서만 찾은 경로의 분석 결과도 저장");
      await evaluate(dashboard,"[...document.querySelectorAll('#js-tree [data-script-path]')].find(node=>node.dataset.scriptPath===" + JSON.stringify(detailAsset) + ").click()");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#js-references').textContent.includes('/api/items/export') && document.querySelector('#js-response-raw').textContent.includes('/api/items/export')"),"재시작 후 분석된 파일의 경로와 소스 표시");
      await uiClick(dashboard,"#js-evidence-tab");
      await evaluate(dashboard,"[...document.querySelectorAll('#js-references .row')].find(row=>row.querySelector('code')?.textContent==='/api/items/export').querySelector('button').click()");
      await waitFor(() => evaluate(dashboard,"!document.querySelector('#js-evidence-panel').hidden && !!document.querySelector('#js-references .row #source-preview') && document.querySelector('#source-code mark')?.textContent==='/api/items/export' && !document.querySelector('#source-open').disabled"),"복원한 문자열 참조를 JS 근거 행의 미리보기에서 강조");
      await uiClick(dashboard,"#source-open");
      await waitFor(() => evaluate(dashboard,"!document.querySelector('#js-http-panel').hidden && document.querySelector('#source-preview').hidden && document.querySelector('#js-response-raw mark')?.textContent==='/api/items/export'"),"복원한 문자열 참조를 HTTP 탭의 원문에서 강조");
      await uiClick(dashboard,"[data-view=routes]");
      await selectRouteSource(dashboard,"all");
      await dashboard("Page.reload");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#tree-route-source')?.value==='all' && document.querySelector('#graph-route-source')?.value==='all' && document.querySelector('#route-tree').textContent.includes('POST /api/items/73/filter-proof')"),"다시 열어도 JS 호출 경로 표시 유지");
      await selectRouteSource(dashboard,"js");
      assert(await evaluate(dashboard,`document.querySelector('#route-tree').textContent.includes('POST /api/items/73/filter-proof') &&
        !document.querySelector('#route-tree').textContent.includes('/api/items/export') &&
        !document.querySelector('#route-tree').textContent.includes('/api/items/71/filter-proof')`));
      await selectRoute(dashboard,"POST /api/items/73/filter-proof");
      await waitFor(() => evaluate(dashboard,`document.querySelector('#evidence-list')?.textContent.includes('/api/items/73/filter-proof') &&
        !document.querySelector('#evidence-list').textContent.includes('/api/items/71/filter-proof')`),"재시작 후 같은 경로 템플릿의 정확한 JS 근거");
      await selectRouteSource(dashboard,"all");
      assert.deepEqual(await evaluate(dashboard,"[...document.querySelectorAll('#views button')].map(node=>node.textContent)"),["트리","JS 트리","JS 문자열","그래프","민감정보"]);
      assert.deepEqual(await evaluate(dashboard,"[...document.querySelector('header .top-tools').children].map(node=>node.id)"),["capture-status","capture-list-open","settings-open"]);
      assert.equal(await evaluate(dashboard,"document.querySelector('.app-version').textContent"),"v0.5");
      await uiClick(dashboard,"[data-view=capture-requests]");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#capture-list-state').textContent.includes('캡처 세션이 없습니다')"),"재시작 뒤 캡처 세션 없음 표시");
      await checkPrivacy(dashboard,false);
      await uiClick(dashboard,"[data-view=strings]");
      await uiClick(dashboard,"#string-paths-only");
      await evaluate(dashboard,"const query=document.querySelector('#string-query');query.value='/api/items/export';query.dispatchEvent(new Event('input'))");
      await waitFor(() => evaluate(dashboard,"!document.querySelector('#strings').hidden && document.querySelector('#string-list').textContent.includes('/api/items/export')"),"재시작 후 저장된 JS 문자열 검색");
      await uiClick(dashboard,"#string-list button");
      await waitFor(() => evaluate(dashboard,"!!document.querySelector('#occurrence-list button')"),"저장된 문자열 위치");
      await uiClick(dashboard,"#occurrence-list button");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#js-response-raw mark')?.textContent==='/api/items/export'"),"저장된 문자열 원문 강조");
      await uiClick(dashboard,"[data-view=scripts]");
      assert(await evaluate(dashboard,"!document.querySelector('#scripts').hidden && !!document.querySelector('#js-tree [data-script-path]')"));
      await uiClick(dashboard,"#project-create");
      assert(await evaluate(dashboard,"document.querySelector('#project-create-dialog').open"));
      await evaluate(dashboard,"document.querySelector('#project-name').value=document.querySelector('#projects').selectedOptions[0].text;document.querySelector('#project-form').requestSubmit()");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#project-create-dialog').open && !!document.querySelector('#project-create-error').textContent"),"생성 오류를 입력창 안에 표시");
      await evaluate(dashboard,"document.querySelector('#project-name').value='삭제 시험 프로젝트';document.querySelector('#project-form').requestSubmit()");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#projects').selectedOptions[0]?.text==='삭제 시험 프로젝트'"),"삭제할 시험 프로젝트 준비");
      assert(await evaluate(dashboard,"!document.querySelector('#project-create-dialog').open"));
      await uiClick(dashboard,"#project-delete");
      assert(await evaluate(dashboard,"document.querySelector('#project-delete-dialog').open && document.querySelector('#project-delete-description').textContent.includes('삭제 시험 프로젝트') && document.querySelector('#project-delete-description').textContent.includes('검토 메모')"));
      await uiClick(dashboard,"#project-delete-cancel");
      assert(await evaluate(dashboard,"!document.querySelector('#project-delete-dialog').open"));
      assert((await read(base + "/api/v1/chrome/projects")).some(project => project.name === "삭제 시험 프로젝트"));
      await uiClick(dashboard,"#project-delete");
      await uiClick(dashboard,"#project-delete-confirm");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#project-feedback').textContent.includes('삭제했어요')"),"프로젝트 삭제 반영");
      assert(await evaluate(dashboard,"!document.querySelector('#project-delete-dialog').open"));
      assert(!(await read(base + "/api/v1/chrome/projects")).some(project => project.name === "삭제 시험 프로젝트"));
      assert.equal((await read(archive))[0].project,saved[0].project);
      await dashboard("Emulation.setDeviceMetricsOverride",{width:620,height:900,deviceScaleFactor:1,mobile:false});
      assert(await evaluate(dashboard,"['route-divider','js-divider'].every(id=>getComputedStyle(document.getElementById(id)).display==='none')"));
      const captureApi = base + "/api/v1/chrome/capture/";
      const fixtureHeaders = {"Content-Type":"application/json", "X-Webmap-Browser-Key":"", Origin:"chrome-extension://" + "a".repeat(32)};
      const second = await read(captureApi + "start",{method:"POST",headers:fixtureHeaders,
        body:JSON.stringify({project:saved[0].project,origin:new URL(other).origin})});
      await read(captureApi + second.id + "/record",{method:"POST",headers:fixtureHeaders,body:JSON.stringify({
        id:crypto.randomUUID(),url:other + "api/other-origin",document:other,method:"GET",at:1,wire_status:502,
        wire_response_headers:{"X-Fixture":"headers-retained"},request_body:{state:"none"},response_body:{state:"unavailable"},
      })});
      await read(captureApi + second.id + "/record",{method:"POST",headers:fixtureHeaders,body:JSON.stringify({
        id:crypto.randomUUID(),url:other + "api/partial-copy",document:other,method:"GET",at:2,status:200,
        response_headers:{"Content-Length":"1200","Content-Encoding":"gzip"},
        request_body:{state:"none"},response_body:{state:"truncated",text:"잘린 본문"},
      })});
      await evaluate(dashboard,"const projects=document.querySelector('#projects');projects.value=" + JSON.stringify(saved[0].project) + ";projects.dispatchEvent(new Event('change'))");
      await waitFor(() => evaluate(dashboard,"!document.querySelector('#site-choice').hidden && document.querySelector('#sites').options.length===2"),"사이트가 여러 개일 때 드롭다운 표시");
      await evaluate(dashboard,"const sites=document.querySelector('#sites');sites.value=" + JSON.stringify(second.site) + ";sites.dispatchEvent(new Event('change'))");
      await uiClick(dashboard,"[data-view=routes]");
      await waitFor(() => evaluate(dashboard,"!document.querySelector('#routes').hidden && document.querySelector('#route-tree').textContent.includes('/api/other-origin') && !document.querySelector('#route-tree').textContent.includes('/api/items/{id}/detail')"),"새 사이트로 바꿔도 경로가 섞이지 않음");
      assert(await evaluate(dashboard,"document.querySelector('.map-toolbar #site-choice') && !document.querySelector('#capture-status').hidden && document.querySelector('#capture-status').textContent.includes('캡처 중')"));
      await uiClick(dashboard,"#project-delete");
      await uiClick(dashboard,"#project-delete-confirm");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#project-delete-dialog').open && document.querySelector('#project-delete-error').textContent.includes('캡처')"),"캡처 중인 프로젝트 삭제 거절을 확인창에 표시");
      await uiClick(dashboard,"#project-delete-cancel");
      await selectRoute(dashboard,"GET /api/other-origin");
      await waitFor(() => evaluate(dashboard,"!document.querySelector('#exchange').hidden && document.querySelector('#response-meta').textContent.includes('본문 미수집') && document.querySelector('#response-raw').textContent.startsWith('HTTP/1.1 502 Bad Gateway\\r\\n') && document.querySelector('#response-raw').textContent.includes('X-Fixture: headers-retained') && !document.querySelector('#response-copy').disabled"),"본문 미수집과 확보한 전송 상태·응답 헤더 표시");
      assert(await evaluate(dashboard,"document.querySelector('#request-meta').textContent.includes('본문 없음')"));
      assert.equal(await evaluate(dashboard,"document.querySelector('#response-copy').textContent"),"응답 헤더 복사");
      await selectRoute(dashboard,"GET /api/partial-copy");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#response-copy').textContent==='부분 응답 복사'"),"부분 응답 복사 버튼 표시");
      const partial = await evaluate(dashboard,"document.querySelector('#response-raw').textContent");
      assert(partial.includes("Content-Length: " + Buffer.byteLength("잘린 본문") + "\r\n\r\n잘린 본문"));
      assert(!/content-encoding:/i.test(partial));
      console.log(JSON.stringify({restarted:true, savedMap:true, reviewNoteRestored:true, codeLocationRestored:true,
        savedJsSource:true, savedJsReferences:true, savedJsHighlight:true, savedTabsVisible:true, savedHttp:true, savedStrings:true,
        compactProjectToolbar:true, projectCreateDialog:true, projectDeleteWithConfirmation:true,
        settingsDialog:true, immediateKeyChange:true, currentKeyInSettings:true,
        responsiveSplit:true, separatedSiteViews:true}));
      return;
    }
    const worker = await waitFor(async () => (await cdp("Target.getTargets"))
      .targetInfos.find(t => t.type === "service_worker" && /^chrome-extension:\/\/[a-p]{32}\/worker\.js$/.test(t.url)), "캡처 확장");
    const ext = worker.url.slice(0, -"/worker.js".length);
    let browserPage = await target(site + "/");
    let popup = await target(ext + "/popup.html");
    const dashboard = await target(base + "/chrome-map");
    await waitFor(() => evaluate(dashboard,"!!document.querySelector('#projects')?.options.length"),"프로젝트 목록");
    assert.equal(await evaluate(dashboard,"document.querySelector('.brand').textContent"),"WebMap");
    assert.equal(await evaluate(popup,"chrome.runtime.getManifest().name"),"WebMap Chrome 캡처");
    await uiClick(dashboard,"#project-create");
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
    assert.equal(JSON.parse(details.request_body.text).label,"LOCAL_FIXTURE_POST 상품");
    assert.equal(JSON.parse(details.response_body.text).echo,"LOCAL_FIXTURE_POST 상품");
    assert(details.fields.some(f => f.names.includes("label")));
    assert(details.response_headers["X-Fixture-Response"] || details.response_headers["x-fixture-response"]);

    async function verifyRuntimeJump(requestID) {
      const request = await read(capture + "/records/" + requestID);
      let match;
      for (const [index,frame] of request.initiator.entries()) {
        const location = await read(capture + "/records/" + requestID + "/initiators/" + index);
        if (!location.asset) continue;
        const source = (await read(capture + "/records/" + location.asset)).response_body.text;
        const lines = source?.match(/[^\r\n\u2028\u2029]*(?:\r\n|[\n\r\u2028\u2029]|$)/g) || [];
        const offset = lines.slice(0,frame.line-1).join("").length + frame.column-1;
        if (source && offset < source.length) {
          match = {index,frame,location,source,offset};
          break;
        }
      }
      assert(match,"실제로 실행된 캡처 JS 파일 확인");
      await uiClick(dashboard,"#route-js-tab");
      await evaluate(dashboard,"(()=>{const records=document.querySelector('#requests');records.value="+JSON.stringify(requestID)+";records.dispatchEvent(new Event('change'));})()");
      await waitFor(() => evaluate(dashboard,"latestDetail?.id==="+JSON.stringify(requestID)+" && document.querySelectorAll('#evidence-list .runtime-source').length>"+match.index),"Chrome 실행 위치 링크");
      await evaluate(dashboard,"document.querySelectorAll('#evidence-list .runtime-source')["+match.index+"].click()");
      await waitFor(() => evaluate(dashboard,"!document.querySelector('#scripts').hidden && document.querySelector('#js-response-raw mark') && document.querySelector('#js-requests').value==="+JSON.stringify(match.location.asset)),"JS 트리의 캡처 소스로 이동");
      const highlighted = await evaluate(dashboard,`(() => {
        const raw = document.querySelector('#js-response-raw');
        const mark = raw.querySelector('mark');
        return {offset:${textBefore}(mark).length - (raw.textContent.indexOf('\\r\\n\\r\\n') + 4),
          text:mark.textContent,location:document.querySelector('#js-location').textContent};
      })()`);
      assert.equal(highlighted.offset,match.offset);
      assert.equal(highlighted.text,String.fromCodePoint(match.source.codePointAt(match.offset)));
      assert(highlighted.location.includes(":" + match.frame.line + ":" + match.frame.column));
    }

    await evaluate(browserPage,"(async()=>{await (await fetch('/api/cache-proof')).text();await (await fetch('/api/cache-proof')).text()})()");
    const cached = await waitFor(async () => {
      const path = (await read(capture + "/map")).routes.find(r => r.path === "/api/cache-proof");
      if (path?.records.length === 2) return Promise.all(path.records.map(row => read(capture + "/records/" + row.id)));
    }, "캐시 재요청 기록");
    assert(cached.some(row => row.cached), "Chrome이 기록한 캐시 재사용 여부");
    await uiClick(dashboard,"#capture-list-open");
    assert(await evaluate(dashboard,"document.querySelector('header #capture-status').textContent.includes('캡처 중') && document.querySelector('#capture-list-open').getAttribute('aria-pressed')==='true'"));
    await waitFor(() => evaluate(dashboard,"[...document.querySelectorAll('#capture-list-rows button')].filter(node=>node.textContent==='/api/cache-proof').length===2"),"반복 요청이 캡처 요청 목록에 두 건으로 표시");
    await evaluate(browserPage,"fetch('/api/items/capture-list-proof').then(response=>response.text())");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#capture-list-rows tr:first-child button')?.textContent==='/api/items/capture-list-proof'"),"캡처 중 새 요청을 최신순으로 갱신");
    await uiClick(dashboard,"#capture-list-rows tr:first-child button");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#capture-request-raw').textContent.startsWith('GET /api/items/capture-list-proof') && document.querySelector('#capture-response-raw').textContent.includes('LOCAL_FIXTURE_GET')"),"목록에서 요청과 응답 원문 열기");
    await uiClick(dashboard,"[data-view=routes]");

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
    await waitFor(() => evaluate(dashboard,"document.querySelector('#response-meta').textContent.includes('실제 전송 304 · 브라우저 응답 200')"),"전송 304와 브라우저의 200 표시");

    await waitFor(() => evaluate(dashboard,"document.querySelector('#route-tree')?.textContent.includes('POST /api/items/42/detail')"),"지도 렌더링");
    async function dragSplit(dividerId, ratio) {
      const bounds = await evaluate(dashboard,`(()=>{
        const handle=document.getElementById(${JSON.stringify(dividerId)});
        handle.parentElement.scrollIntoView({block:'start'});
        const divider=handle.getBoundingClientRect(),split=handle.parentElement.getBoundingClientRect();
        return {x:divider.x+divider.width/2,y:divider.y+20,next:split.x+split.width*${ratio}};
      })()`);
      await dashboard("Input.dispatchMouseEvent",{type:"mousePressed",x:bounds.x,y:bounds.y,button:"left",buttons:1,clickCount:1});
      await dashboard("Input.dispatchMouseEvent",{type:"mouseMoved",x:bounds.next,y:bounds.y,button:"left",buttons:1});
      await dashboard("Input.dispatchMouseEvent",{type:"mouseReleased",x:bounds.next,y:bounds.y,button:"left",buttons:0,clickCount:1});
    }
    assert(await evaluate(dashboard,"document.querySelector('#routes').getBoundingClientRect().left<=16"));
    await dragSplit("route-divider",.49);
    await waitFor(() => evaluate(dashboard,"localStorage.getItem('chrome-map-route-width')==='49'"),"경로·상세 너비 드래그");
    await dashboard("Page.reload");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#route-divider')?.getAttribute('aria-valuenow')==='49' && document.querySelector('#route-tree')?.textContent.includes('POST /api/items/42/detail')"),"새로고침 후 패널 너비 복원");
    await evaluate(dashboard,"[...document.querySelectorAll('[data-route]')].find(el => el.textContent.startsWith('GET /api/items/42/detail')).click()");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#response-raw').textContent.includes('LOCAL_FIXTURE_GET')"),"요청·응답 표시");
    assert(await evaluate(dashboard,`!document.querySelector('#route-http-panel').hidden &&
      !document.querySelector('#request-raw').closest('section').hidden &&
      !document.querySelector('#response-raw').closest('section').hidden &&
      document.querySelector('[data-message-mode="compare"]').getAttribute('aria-pressed')==='true' &&
      document.querySelector('#route-http-status').textContent==='200 OK'`));
    await checkMessageModeOrder(dashboard,"route-http-modes");
    assert(await evaluate(dashboard,"getComputedStyle(document.querySelector('#response-raw')).backgroundColor==='rgb(244, 248, 246)' && [...document.querySelector('#requests').options].every(option=>!option.text.includes('/api/items/42/detail'))"));
    await cdp("Browser.setPermission",{permission:{name:"clipboard-read"},setting:"granted",origin:base});
    await dashboard("Page.bringToFront");
    const setTreeQuery = value => evaluate(dashboard,`(() => {
      const input = document.querySelector('#route-query');
      input.value = ${JSON.stringify(value)};
      input.dispatchEvent(new Event('input'));
    })()`);
    async function copiedURL(expected) {
      await uiClick(dashboard,"#route-copy-url");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#route-action-status').textContent==='URL을 복사했습니다.'"),"경로 URL 복사");
      assert.equal(await evaluate(dashboard,"navigator.clipboard.readText()"),expected);
    }
    await copiedURL(get.records[0].url);
    await setTreeQuery("GET /api/items/42/detail");
    const csvExport = await evaluate(dashboard,`(async () => {
      let blob, filename;
      const create = URL.createObjectURL;
      const click = HTMLAnchorElement.prototype.click;
      try {
        URL.createObjectURL = value => { blob = value; return create(value); };
        HTMLAnchorElement.prototype.click = function() { filename = this.download; };
        document.querySelector('#route-export').click();
        return {filename,text:await blob.text()};
      } finally {
        URL.createObjectURL = create;
        HTMLAnchorElement.prototype.click = click;
      }
    })()`);
    assert.equal(csvExport.filename,"webmap-127.0.0.1-routes.csv");
    const csvRows = csvExport.text.trimEnd().split("\r\n");
    assert.equal(csvRows.length,2);
    assert.equal(csvRows[0],'"메서드","URL","근거"');
    assert(csvRows[1].startsWith('"GET","' + site + '/api/items/42/detail","') && csvRows[1].includes("HTTP 관찰"));
    await setTreeQuery("");
    await selectRoute(dashboard,"GET /api/redirect");
    await uiClick(dashboard,"#route-toggle-hidden");
    assert(await evaluate(dashboard,"![...document.querySelectorAll('#route-tree [data-route]')].some(node=>node.textContent.startsWith('GET /api/redirect'))"));
    await setTreeQuery("GET /api/redirect");
    assert(await evaluate(dashboard,"document.querySelector('#route-export').disabled"));
    await setTreeQuery("");
    await uiClick(dashboard,"[data-view=graph]");
    assert(await evaluate(dashboard,"!routeGraph.nodes('[routeId]').some(node=>node.data('label')==='GET /api/redirect')"));
    await dashboard("Page.reload");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#route-tree').textContent.includes('GET /api/items/42/detail')"),"새로고침 후 경로 목록");
    assert(await evaluate(dashboard,"![...document.querySelectorAll('#route-tree [data-route]')].some(node=>node.textContent.startsWith('GET /api/redirect'))"));
    await uiClick(dashboard,"#tree-show-hidden");
    await selectRoute(dashboard,"GET /api/redirect");
    assert(await evaluate(dashboard,"document.querySelector('#route-toggle-hidden').textContent==='경로 복원' && document.querySelector('#route-export').disabled"));
    await uiClick(dashboard,"#route-toggle-hidden");
    await uiClick(dashboard,"#tree-show-hidden");
    assert(await evaluate(dashboard,"[...document.querySelectorAll('#route-tree [data-route]')].some(node=>node.textContent.startsWith('GET /api/redirect'))"));
    await selectRoute(dashboard,"GET /api/items/42/detail");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#response-raw').textContent.includes('LOCAL_FIXTURE_GET')"),"복원 검증 후 요청 원문 표시");
    async function copied(side, prefix = "") {
      await uiClick(dashboard,"#" + prefix + side + "-copy");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#" + prefix + "copy-status').textContent==='복사했습니다.'"),"클립보드 복사");
      const value = await evaluate(dashboard,"navigator.clipboard.readText()");
      assert.equal(value.replaceAll("\r\n","\n"),await evaluate(dashboard,
        "document.querySelector('#" + prefix + side + "-raw').textContent.replaceAll('\\r\\n','\\n')"));
      return value;
    }
    function wireMessage(text) {
      const parts = text.split(/\r?\n\r?\n/);
      assert(parts.length >= 2);
      const header = parts.shift().replace(/\r?\n/g,"\r\n");
      return header + "\r\n\r\n" + parts.join("\n\n");
    }
    await uiClick(dashboard,'[data-message-mode="request"]');
    assert(await evaluate(dashboard,"!document.querySelector('#request-raw').closest('section').hidden && document.querySelector('#response-raw').closest('section').hidden"));
    const getRaw = await copied("request");
    assert.deepEqual(await receiveCopiedRequest(wireMessage(getRaw)),{target:"/api/items/42/detail?view=full",method:"GET",
      host:new URL(site).host,length:undefined,body:""});
    await dashboard("Emulation.setDeviceMetricsOverride",{width:1400,height:820,deviceScaleFactor:1,mobile:false});
    await uiClick(dashboard,'[data-message-mode="compare"]');
    assert(await evaluate(dashboard,"[...document.querySelectorAll('#exchange > section')].every(section=>!section.hidden) && document.querySelector('#request-raw').closest('section').offsetTop===document.querySelector('#response-raw').closest('section').offsetTop"));
    await dashboard("Emulation.clearDeviceMetricsOverride");
    await uiClick(dashboard,'[data-message-mode="response"]');
    assert.equal(await evaluate(dashboard,"document.querySelector('#response-copy').textContent"),"복사");
    const rawGetResponse = await copied("response");
    assert.match(rawGetResponse,/^HTTP\/1\.1 200 OK\r?\n/);
    assert(await evaluate(dashboard,`document.querySelector('#response-raw .http-status-code')?.textContent === '200 OK' &&
      [...document.querySelectorAll('#response-raw .http-header-name')].some(node => node.textContent.toLowerCase() === 'content-type') &&
      document.querySelector('#response-raw .token.property')?.textContent === '"result"' &&
      document.querySelector('#response-raw .token.string')?.textContent === '"LOCAL_FIXTURE_GET"' &&
      getComputedStyle(document.querySelector('#response-raw .token.property')).color !==
        getComputedStyle(document.querySelector('#response-raw .token.string')).color`));
    const getResponse = await receiveCopiedResponse(wireMessage(rawGetResponse));
    assert.equal(getResponse.status,200);
    assert.deepEqual(getResponse.headers["set-cookie"],["fixture_one=alpha; Path=/; HttpOnly","fixture_two=beta; Path=/"]);
    assert.deepEqual(JSON.parse(getResponse.body),{result:"LOCAL_FIXTURE_GET"});
    const syntaxFixtures = [
      ["html","tag","section"],
      ["xml","tag","entry"],
      ["css","property","color"],
    ];
    for (const [language, token, value] of syntaxFixtures) {
      const path = "/api/items/syntax-" + language;
      const body = await evaluate(browserPage,`fetch(${JSON.stringify(path)}).then(response=>response.text())`);
      await waitFor(() => evaluate(dashboard,`document.querySelector('#route-tree').textContent.includes(${JSON.stringify("GET " + path)})`),"문법 시험 HTTP 경로 " + language);
      await selectRoute(dashboard,"GET " + path);
      await waitFor(() => evaluate(dashboard,`[...document.querySelectorAll('#response-raw .token.${token}')].some(node=>node.textContent===${JSON.stringify(value)})`),"응답 문법 강조 " + language);
      assert(await evaluate(dashboard,`document.querySelector('#response-raw').textContent.split('\\r\\n\\r\\n').slice(1).join('\\r\\n\\r\\n') === ${JSON.stringify(body)} &&
        !document.querySelector('#response-raw script') && !window.syntaxFixtureRan`));
    }
    await selectRoute(dashboard,"POST /api/items/42/detail");
    await uiClick(dashboard,'[data-message-mode="request"]');
    await waitFor(() => evaluate(dashboard,"document.querySelector('#request-raw').textContent.startsWith('POST ')"),"POST 원문 표시");
    assert(await evaluate(dashboard,`document.querySelector('#request-raw .http-method')?.textContent === 'POST' &&
      document.querySelector('#request-raw .http-target')?.textContent === '/api/items/42/detail' &&
      document.querySelector('#request-raw .token.property')?.textContent === '"label"'`));
    const postRaw = await copied("request");
    const postText = '{"label":"LOCAL_FIXTURE_POST 상품"}';
    assert.deepEqual(await receiveCopiedRequest(wireMessage(postRaw)),{target:"/api/items/42/detail",method:"POST",
      host:new URL(site).host,length:String(Buffer.byteLength(postText)),body:postText});
    await selectRoute(dashboard,"GET /api/items/42/detail");
    await uiClick(dashboard,"#route-review-tab");
    assert(await evaluate(dashboard,"!document.querySelector('#route-review-panel').hidden && document.querySelector('#route-http-panel').hidden"));
    await waitFor(() => evaluate(dashboard,"!document.querySelector('#review-save').disabled"),"실시간 경로의 검토 편집 활성화");
    await evaluate(dashboard,"(()=>{const state=document.querySelector('#review-state');state.value='NEEDS_REVIEW';state.dispatchEvent(new Event('change'));const note=document.querySelector('#review-note');note.value="
      + JSON.stringify(reviewNote) + ";note.dispatchEvent(new Event('input'));})()");
    await uiClick(dashboard,"#review-save");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#review-result').textContent.includes('저장했습니다')"),"실시간 지도에서 메모 저장");
    await uiClick(dashboard,"#route-js-tab");
    await waitFor(() => evaluate(dashboard,"!document.querySelector('#route-js-panel').hidden && !document.querySelector('#evidence').hidden && document.querySelector('#evidence-list').textContent.includes('템플릿 일치') && document.querySelector('#evidence-list').textContent.includes('실제 요청 시작 위치')"),"JS 근거 탭 표시");
    await verifyRuntimeJump(get.records[0].id);
    assert(await evaluate(dashboard,"document.querySelector('#scripts').getBoundingClientRect().left<=16"));
    const initialJsWidth = await evaluate(dashboard,"document.querySelector('#js-inspector').getBoundingClientRect().width");
    await dragSplit("js-divider",.38);
    await waitFor(() => evaluate(dashboard,"localStorage.getItem('chrome-map-js-width')==='38' && localStorage.getItem('chrome-map-route-width')==='49'"),"JS 트리의 패널 너비를 별도로 저장");
    assert(await evaluate(dashboard,"document.querySelector('#js-inspector').getBoundingClientRect().width") < initialJsWidth - 30);
    await dragSplit("js-divider",.30);
    await waitFor(() => evaluate(dashboard,"localStorage.getItem('chrome-map-js-width')==='30'"),"JS 상세 다시 넓히기");
    assert(await evaluate(dashboard,"document.querySelector('#js-inspector').getBoundingClientRect().width") >
      initialJsWidth - await evaluate(dashboard,"document.querySelector('#scripts').getBoundingClientRect().width*.07"));
    await dragSplit("js-divider",.38);
    await uiClick(dashboard,"[data-view=routes]");
    assert(await evaluate(dashboard,"!document.querySelector('#route-tree').textContent.includes('/api/items/export')"));
    await selectRouteSource(dashboard,"all");
    assert(await evaluate(dashboard,"!document.querySelector('#route-tree').textContent.includes('/api/items/export')"));
    await selectRoute(dashboard,"? /api/items/method-unknown");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#route-title').textContent.includes('/api/items/method-unknown') && document.querySelector('#evidence-list').textContent.includes('JS 호출식')"),"메서드를 모르는 JS 호출의 근거");
    await copiedURL(site + "/api/items/method-unknown");
    assert(await evaluate(dashboard,"document.querySelector('#exchange').hidden && document.querySelector('#exchange-empty').textContent.startsWith('요청 미관찰')"));
    await selectRouteSource(dashboard,"http");
    assert(await evaluate(dashboard,"document.querySelector('#route-detail').hidden && !document.querySelector('#route-tree').textContent.includes('/api/items/export')"));
    await evaluate(dashboard,"window.graphErrors=[];window.addEventListener('error',event=>graphErrors.push(event.error?.stack || event.message));void 0");
    await uiClick(dashboard,"[data-view=graph]");
    assert(await evaluate(dashboard,"document.querySelector('#routes').hidden && !document.querySelector('#graph').hidden && document.querySelector('#route-inspector').parentElement.id==='graph'"));
    const graphLabels = () => evaluate(dashboard,"routeGraph.nodes().map(node=>node.data('label')).sort()");
    const routeNode = "routeGraph.nodes().find(node=>node.data('label')==='POST /api/items/42/detail')";
    const graph = await graphLabels();
    assert(graph.includes("POST /api/items/42/detail") && graph.includes("GET /api/items/42/detail") && !graph.some(label=>label.includes("/api/items/export")),
      JSON.stringify({graph,state:await evaluate(dashboard,"({graphErrors,currentView,graphLayoutContext,routes:sessionData.routes.length,status:el('status').textContent})")}));
    const badges = await evaluate(dashboard,`routeGraph.nodes('[routeId]').filter(node=>['GET','POST'].includes(node.data('method')))
      .map(node=>[node.data('method'),node.style('background-image')])`);
    const badgesByMethod = new Map(badges);
    assert.match(badgesByMethod.get("GET"),/data:image\/png/);
    assert.match(badgesByMethod.get("POST"),/data:image\/png/);
    assert.notEqual(badgesByMethod.get("GET"),badgesByMethod.get("POST"));
    assert(await evaluate(dashboard,`routeGraph.edges().length > 0 && routeGraph.edges().every(edge=>
      edge.style('curve-style')==='round-taxi' && edge.style('taxi-direction')==='horizontal' &&
      edge.style('target-arrow-shape')==='none')`));
    assert(await evaluate(dashboard,"document.querySelector('#route-inspector').hidden && routeGraph.width()>innerWidth*.91 && routeGraph.height()>=345"));
    await dashboard("Page.bringToFront");
    await evaluate(dashboard,"document.querySelector('#route-graph').scrollIntoView({block:'center'});new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))");
    await evaluate(dashboard,"window.graphTouches=[];routeGraph.on('tap mousedown', event=>graphTouches.push({type:event.type,label:event.target.data?.('label'),position:event.renderedPosition}));void 0");
    async function graphMouse(type, point, pressed = false, mouseButton = type==="mouseMoved" ? "none" : "left") {
      return dashboard("Input.dispatchMouseEvent",{type,...point,button:mouseButton,
        buttons:pressed ? 1 : 0,clickCount:type==="mouseMoved" ? 0 : 1});
    }
    const graphPoint = (node = routeNode) => evaluate(dashboard,"(()=>{const p=" + node + ".renderedPosition();const canvas=routeGraph.container();const rect=canvas.getBoundingClientRect();return {x:rect.left+canvas.clientLeft+p.x,y:rect.top+canvas.clientTop+p.y};})()");
    const inspectorRect = () => evaluate(dashboard,"document.querySelector('#route-inspector').getBoundingClientRect().toJSON()");
    const inspectorInside = () => evaluate(dashboard,"(()=>{const bounds=document.querySelector('#route-inspector').getBoundingClientRect();const close=document.querySelector('#graph-detail-close').getBoundingClientRect();return bounds.left>=0 && bounds.right<=document.documentElement.clientWidth && bounds.top>=0 && bounds.bottom<=innerHeight && close.width>0 && close.right<=bounds.right && close.bottom<=bounds.bottom;})()");
    async function dragInspector(selector,dx,dy) {
      const start = await evaluate(dashboard,"(()=>{const bounds=document.querySelector("+JSON.stringify(selector)+").getBoundingClientRect();return {x:bounds.left+Math.min(bounds.width/2,24),y:bounds.top+bounds.height/2};})()");
      await graphMouse("mousePressed",start,true);
      await graphMouse("mouseMoved",{x:start.x+dx/2,y:start.y+dy/2},true,"left");
      const end = {x:start.x+dx,y:start.y+dy};
      await graphMouse("mouseMoved",end,true,"left");
      await graphMouse("mouseReleased",end);
    }
    const point = await graphPoint();
    await graphMouse("mousePressed",point,true);
    await graphMouse("mouseReleased",point);
    await waitFor(() => evaluate(dashboard,"!document.querySelector('#route-inspector').hidden && document.querySelector('#route-title').textContent.startsWith('POST /api/items/42/detail')"),"그래프 박스를 눌렀을 때 상세 열림").catch(async error => {
      const details = await evaluate(dashboard,"({screen:[innerWidth,innerHeight], events:graphTouches, element:document.elementFromPoint("+point.x+","+point.y+")?.outerHTML.slice(0,180)})");
      throw new Error(error.message + " · " + JSON.stringify({point,details}));
    });
    assert.deepEqual(await graphLabels(),graph);
    const tracedTargets = () => evaluate(dashboard,"routeGraph.edges('.graph-trace').map(edge=>edge.target().data('label')).sort()");
    assert.deepEqual(await tracedTargets(),["/42","/api","/items","POST /api/items/42/detail"]);
    assert(await evaluate(dashboard,`routeGraph.edges('.graph-trace').every(edge=>edge.style('target-arrow-shape')==='triangle') &&
      routeGraph.edges().not('.graph-trace').every(edge=>edge.style('target-arrow-shape')==='none' &&
        parseFloat(edge.style('width'))<parseFloat(routeGraph.edges('.graph-trace').first().style('width')))`));
    await waitFor(() => evaluate(dashboard,"!document.querySelector('#exchange').hidden && document.querySelector('#request-raw').textContent.startsWith('POST ') && document.querySelector('#response-raw').textContent.includes('LOCAL_FIXTURE_POST')"),"그래프 상세에서 요청·응답 원문 표시");
    assert(await evaluate(dashboard,`!document.querySelector('#route-http-panel').hidden &&
      getComputedStyle(document.querySelector('#route-detail-tabs')).display!=='none' &&
      getComputedStyle(document.querySelector('#response-raw')).backgroundColor==='rgb(244, 248, 246)' &&
      document.querySelector('#route-http-modes [data-message-mode="compare"]').getAttribute('aria-pressed')==='true'`));
    await checkMessageModeOrder(dashboard,"route-http-modes");
    assert.equal(await copied("request"),postRaw);
    const postResponse = await receiveCopiedResponse(wireMessage(await copied("response")));
    assert.equal(postResponse.status,200);
    assert.deepEqual(JSON.parse(postResponse.body),{echo:"LOCAL_FIXTURE_POST 상품"});
    assert.equal(Number(postResponse.headers["content-length"]),Buffer.byteLength(postResponse.body));
    await evaluate(dashboard,"void routeGraph.nodes().find(node=>node.data('label')==='GET /api/items/42/detail').emit('tap')");
    assert.deepEqual(await tracedTargets(),["/42","/api","/items","GET /api/items/42/detail"]);
    await uiClick(dashboard,"#route-review-tab");
    await waitFor(() => evaluate(dashboard,"!document.querySelector('#route-review-panel').hidden && document.querySelector('#review-note').value===" + JSON.stringify(reviewNote)),"그래프 상세에서 트리와 같은 검토 메모 표시");
    await evaluate(dashboard,"void " + routeNode + ".emit('tap')");
    await uiClick(dashboard,"#graph-detail-minimize");
    assert(await evaluate(dashboard,"document.querySelector('#route-inspector').hidden && !document.querySelector('#graph-detail-restore').hidden && document.querySelector('#graph-detail-restore').textContent.includes('POST /api/items/42/detail')"));
    await uiClick(dashboard,"#graph-detail-restore");
    await waitFor(() => evaluate(dashboard,"!document.querySelector('#route-inspector').hidden && document.querySelector('#graph-detail-restore').hidden && document.querySelector('#request-raw').textContent.startsWith('POST ')"),"그래프 상세 복원 후 요청 원문 표시");
    const initialInspector = await inspectorRect();
    await dragInspector("#graph-detail-header",-64,0);
    const movedInspector = await inspectorRect();
    assert(movedInspector.x < initialInspector.x-45 && movedInspector.width === initialInspector.width);
    await dragInspector("#graph-detail-resize",-54,-40);
    const cornerResized = await inspectorRect();
    assert(cornerResized.width < movedInspector.width-40 && cornerResized.height < movedInspector.height-25);
    await dragInspector("#graph-detail-width",-44,0);
    const widenedInspector = await inspectorRect();
    assert(widenedInspector.width > cornerResized.width+34 && widenedInspector.right === cornerResized.right &&
      widenedInspector.height === cornerResized.height);
    await dragInspector("#graph-detail-width",24,0);
    const resizedInspector = await inspectorRect();
    assert(resizedInspector.width < widenedInspector.width-14 && resizedInspector.right === widenedInspector.right &&
      resizedInspector.height === widenedInspector.height);
    assert(await inspectorInside());
    await verifyRuntimeJump(post.records[0].id);
    await uiClick(dashboard,"[data-view=graph]");
    await uiClick(dashboard,"#graph-detail-close");
    await evaluate(dashboard,"document.querySelector('#route-graph').scrollIntoView({block:'center'});new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))");
    assert(await evaluate(dashboard,"document.querySelector('#route-inspector').hidden && routeGraph.width()>innerWidth*.91"));
    const filterSpacing = await evaluate(dashboard,`(()=>{
      const filter=document.querySelector('#graph-route-source').getBoundingClientRect();
      const search=document.querySelector('#graph-query').getBoundingClientRect();
      return filter.left-search.right;
    })()`);
    assert(filterSpacing>=0 && filterSpacing<=14,JSON.stringify(filterSpacing));
    await selectRouteSource(dashboard,"all","graph");
    assert(await evaluate(dashboard,"!routeGraph.nodes().some(node=>node.data('label').includes('/api/items/export'))"));
    assert(await evaluate(dashboard,"routeGraph.nodes().some(node=>node.data('label')==='? /api/items/method-unknown' && node.style('background-image').includes('data:image/png'))"));
    await selectRouteSource(dashboard,"http","graph");
    assert.deepEqual(await graphLabels(),graph);
    const edgePoint = () => evaluate(dashboard,routeNode + ".connectedEdges().first().targetEndpoint()");
    const beforeEdge = await edgePoint();
    const beforeDrag = await evaluate(dashboard,routeNode + ".position()");
    const dragFrom = await graphPoint();
    const dragTo = {x:dragFrom.x-56,y:dragFrom.y+58};
    await graphMouse("mousePressed",dragFrom,true);
    await graphMouse("mouseMoved",{x:dragFrom.x-22,y:dragFrom.y+20},true);
    await graphMouse("mouseMoved",dragTo,true);
    await graphMouse("mouseReleased",dragTo);
    const moved = await waitFor(() => evaluate(dashboard,"(()=>{const node=" + routeNode + "; const saved=new Map(JSON.parse(localStorage.getItem(graphStorageKey)||'[]')); return saved.get(node.id());})()"),"박스를 드래그한 위치 저장");
    assert(Math.hypot(moved.x-beforeDrag.x,moved.y-beforeDrag.y)>30);
    assert(await evaluate(dashboard,"document.querySelector('#route-inspector').hidden"));
    const afterEdge = await edgePoint();
    assert(Math.hypot(beforeEdge.x-afterEdge.x,beforeEdge.y-afterEdge.y)>20);
    await evaluate(browserPage,"fetch('/api/items/graph-update').then(response=>response.text())");
    await waitFor(() => evaluate(dashboard,"routeGraph.nodes().some(node=>node.data('label')==='GET /api/items/graph-update')"),"새 HTTP 경로가 그래프에 추가");
    assert.deepEqual(await evaluate(dashboard,routeNode + ".position()"),moved);
    await evaluate(dashboard,"void " + routeNode + ".emit('tap')");
    const oldPan = await evaluate(dashboard,"routeGraph.pan()");
    const empty = await evaluate(dashboard,"(()=>{const rect=routeGraph.container().getBoundingClientRect();return {x:rect.left+12,y:rect.top+12};})()");
    await graphMouse("mousePressed",empty,true);
    await graphMouse("mouseMoved",{x:empty.x+17,y:empty.y+12},true);
    await graphMouse("mouseMoved",{x:empty.x+35,y:empty.y+21},true);
    await graphMouse("mouseReleased",{x:empty.x+35,y:empty.y+21});
    assert.notDeepEqual(await evaluate(dashboard,"routeGraph.pan()"),oldPan);
    assert(await evaluate(dashboard,"!document.querySelector('#route-inspector').hidden"));
    assert.deepEqual(await tracedTargets(),["/42","/api","/items","POST /api/items/42/detail"]);
    await graphMouse("mousePressed",empty,true);
    await graphMouse("mouseReleased",empty);
    assert(await evaluate(dashboard,"document.querySelector('#route-inspector').hidden && document.querySelector('#graph-detail-restore').hidden"));
    assert.deepEqual(await tracedTargets(),[]);
    assert(await evaluate(dashboard,"routeGraph.nodes(':selected').length===0"));
    const zoom = await evaluate(dashboard,"routeGraph.zoom()");
    await uiClick(dashboard,"#graph-zoom-in");
    assert(await evaluate(dashboard,"routeGraph.zoom()>" + zoom));
    await uiClick(dashboard,"#graph-fit");
    assert.deepEqual(await evaluate(dashboard,routeNode + ".position()"),moved);
    const far = {x:moved.x+2800,y:moved.y+1600};
    await evaluate(dashboard,"void " + routeNode + ".position("+JSON.stringify(far)+").emit('dragfree')");
    const setGraphQuery = query => evaluate(dashboard,"(()=>{const graphSearch=document.querySelector('#graph-query');graphSearch.value=" + JSON.stringify(query) + ";graphSearch.dispatchEvent(new Event('input'))})()");
    const branch = "routeGraph.nodes().find(node => node.data('filterPath')==='/api/items')";
    const branchPoint = await graphPoint(branch);
    await graphMouse("mousePressed",branchPoint,true);
    await graphMouse("mouseReleased",branchPoint);
    await waitFor(() => evaluate(dashboard,"document.querySelector('#graph-query').value==='/api/items'"),"파란 경로 그룹 클릭으로 검색창 채우기");
    assert(await evaluate(dashboard,"!document.querySelector('#graph-scope') && routeGraph.nodes().roots().first().id()==='site' && routeGraph.nodes().filter(node=>Boolean(node.data('routeId'))).length>0 && routeGraph.nodes().filter(node=>Boolean(node.data('routeId'))).every(node=>node.data('caption').includes('/api/items'))"));
    assert(await evaluate(dashboard,"routeGraph.edges().every(edge=>edge.target().position('x')-edge.source().position('x')===240) && routeGraph.nodes().boundingBox().w<1400"));
    assert.notDeepEqual(await evaluate(dashboard,routeNode + ".position()"),far);
    const clickedGraph = await evaluate(dashboard,"graphLayoutData");
    await setGraphQuery("");
    assert.deepEqual(await evaluate(dashboard,routeNode + ".position()"),far);
    await setGraphQuery("/api/items");
    assert.deepEqual(await evaluate(dashboard,"graphLayoutData"),clickedGraph);
    await uiClick(dashboard,"#graph-sort-vertical");
    assert(await evaluate(dashboard,"routeGraph.edges().every(edge=>edge.source().position('y')<edge.target().position('y') && edge.style('taxi-direction')==='vertical')"));
    await setGraphQuery("/api");
    assert(await evaluate(dashboard,"routeGraph.nodes().some(node=>node.data('caption')==='/api/cache-proof')"));
    await setGraphQuery("");
    assert.deepEqual(await evaluate(dashboard,routeNode + ".position()"),far);
    assert(await evaluate(dashboard,"document.querySelector('#graph-sort-horizontal').getAttribute('aria-pressed')==='true' && routeGraph.nodes().some(node=>node.data('caption')==='/api/cache-proof') && routeGraph.edges().every(edge=>edge.style('taxi-direction')==='horizontal')"));
    await evaluate(dashboard,"void " + routeNode + ".position("+JSON.stringify(moved)+").emit('dragfree')");
    await setGraphQuery("graph-update");
    assert(await evaluate(dashboard,"routeGraph.nodes().filter(node=>Boolean(node.data('routeId'))).length===1 && document.querySelector('#route-query').value===''"));
    assert(await evaluate(dashboard,"routeGraph.edges().every(edge=>edge.target().position('x')-edge.source().position('x')===240)"));
    await setGraphQuery("");
    assert.deepEqual(await evaluate(dashboard,routeNode + ".position()"),moved);
    await uiClick(dashboard,"#graph-fullscreen");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#graph-fullscreen').getAttribute('aria-pressed')==='true' && (document.fullscreenElement?.id==='workspace' || document.querySelector('#workspace').classList.contains('graph-fullscreen-fallback'))"),"경로 그래프 전체화면 진입");
    await evaluate(dashboard,"void " + routeNode + ".emit('tap')");
    assert(await inspectorInside());
    await uiClick(dashboard,"#graph-fullscreen");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#graph-fullscreen').getAttribute('aria-pressed')==='false'"),"경로 그래프 전체화면 닫기");
    await dashboard("Page.reload");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#route-tree')?.textContent.includes('GET /api/items/graph-update')"),"새로고침 후 경로 표시");
    assert(await evaluate(dashboard,"document.querySelector('#js-divider').getAttribute('aria-valuenow')==='38' && document.querySelector('#route-divider').getAttribute('aria-valuenow')==='49'"));
    await uiClick(dashboard,"[data-view=graph]");
    assert.deepEqual(await evaluate(dashboard,routeNode + ".position()"),moved);
    await evaluate(dashboard,"void " + routeNode + ".emit('tap')");
    assert.deepEqual(await inspectorRect(),resizedInspector);
    await dashboard("Emulation.setDeviceMetricsOverride",{width:470,height:400,deviceScaleFactor:1,mobile:false});
    await waitFor(inspectorInside,"좁은 화면에서 상세창과 닫기 버튼이 화면 안에 유지");
    await dashboard("Emulation.clearDeviceMetricsOverride");
    await waitFor(async () => (await inspectorRect()).width === resizedInspector.width,"화면 확대 후 저장된 상세창 크기 복원");
    await uiClick(dashboard,"#graph-detail-close");
    await uiClick(dashboard,"#graph-sort-vertical");
    assert(await evaluate(dashboard,"document.querySelector('#graph-sort-vertical').getAttribute('aria-pressed')==='true' && routeGraph.edges().every(edge=>edge.source().position('y')<edge.target().position('y') && edge.style('taxi-direction')==='vertical')"));
    assert.deepEqual(await tracedTargets(),["/42","/api","/items","POST /api/items/42/detail"]);
    const verticalBeforeDrag = await evaluate(dashboard,routeNode + ".position()");
    assert(await evaluate(dashboard,"localStorage.getItem(graphStorageKey)!==null && localStorage.getItem(graphPositionsKey())===null"));
    await evaluate(dashboard,"document.querySelector('#route-graph').scrollIntoView({block:'center'});new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))");
    const downFrom = await graphPoint();
    const downTo = {x:downFrom.x + (downFrom.x < 250 ? 57 : -57),y:downFrom.y-30};
    await graphMouse("mousePressed",downFrom,true);
    await graphMouse("mouseMoved",{x:(downFrom.x+downTo.x)/2,y:(downFrom.y+downTo.y)/2},true);
    await graphMouse("mouseMoved",downTo,true);
    await graphMouse("mouseReleased",downTo);
    const verticalMoved = await waitFor(() => evaluate(dashboard,"new Map(JSON.parse(localStorage.getItem(graphPositionsKey())||'[]')).get(("+routeNode+").id())"),"위아래 정렬에서 박스를 옮겨 저장");
    assert.notDeepEqual(verticalMoved,verticalBeforeDrag);
    await uiClick(dashboard,"#graph-fit");
    assert.deepEqual(await evaluate(dashboard,routeNode + ".position()"),verticalMoved);
    await dashboard("Page.reload");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#route-tree')?.textContent.includes('GET /api/items/graph-update')"),"위아래 정렬 새로고침 준비");
    await uiClick(dashboard,"[data-view=graph]");
    assert(await evaluate(dashboard,"document.querySelector('#graph-sort-vertical').getAttribute('aria-pressed')==='true' && routeGraph.edges().every(edge=>edge.style('taxi-direction')==='vertical')"));
    assert.deepEqual(await evaluate(dashboard,routeNode + ".position()"),verticalMoved);
    await uiClick(dashboard,"#graph-sort-horizontal");
    assert(await evaluate(dashboard,"document.querySelector('#graph-sort-horizontal').getAttribute('aria-pressed')==='true' && routeGraph.edges().every(edge=>edge.source().position('x')<edge.target().position('x'))"));
    assert.notDeepEqual(await evaluate(dashboard,routeNode + ".position()"),moved);
    assert(await evaluate(dashboard,"localStorage.getItem(graphStorageKey)===null"));
    await uiClick(dashboard,"[data-view=routes]");
    assert(await evaluate(dashboard,"document.querySelector('#graph').hidden && !document.querySelector('#routes').hidden && document.querySelector('#route-inspector').parentElement.id==='routes'"));
    await selectRoute(dashboard,"GET /api/items/42/detail");
    await uiClick(dashboard,'[data-branch="/api/items"]');
    const beforeTree = (await read(api)).find(session => session.id === start.id).record_count;
    await evaluate(browserPage,"fetch('/api/tree-after').then(r=>r.text())");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#capture-status').textContent.includes('수집 " + (beforeTree + 1) + "건')"),"새 요청 지도 갱신");
    assert(await evaluate(dashboard,"document.querySelector('[data-branch=\"/api/items\"]').getAttribute('aria-expanded')==='false' && document.querySelector('#route-title').textContent.includes('/api/items/42/detail')"));
    await uiClick(dashboard,'[data-branch="/api/items"]');
    await uiClick(dashboard,"#route-js-tab");
    await evaluate(dashboard,"[...document.querySelectorAll('#evidence-list .row')].find(row => row.textContent.includes('템플릿 일치')).querySelector('button').click()");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#source-code mark')?.textContent.includes('/detail') && !document.querySelector('#source-open').disabled && !!document.querySelector('#evidence-list .row #source-preview')"),"JS 근거 행 안에서 호출식 미리보기 강조");
    const requestHighlight = await evaluate(dashboard,"document.querySelector('#source-code mark').textContent");
    await uiClick(dashboard,"#source-open");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#source-preview').hidden && document.querySelector('#js-response-raw mark')?.textContent===" + JSON.stringify(requestHighlight)),"요청 호출식의 원문 같은 위치로 이동");
    await evaluate(browserPage,`new Promise((resolve,reject)=>{
      const script=document.createElement('script');
      script.src='/callsite-proof.js';script.onload=resolve;script.onerror=reject;document.head.append(script);
    }).then(()=>window.openProof()).then(response=>response.text())`);
    await uiClick(dashboard,"[data-view=routes]");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#route-tree').textContent.includes('/api/items/callsite-proof')"),"호출 지점 시험 경로 수집");
    await selectRoute(dashboard,"GET /api/items/callsite-proof");
    await uiClick(dashboard,"#route-js-tab");
    await waitFor(() => evaluate(dashboard,"[...document.querySelectorAll('#evidence-list details summary')].some(node=>node.textContent==='호출 지점 (1)')"),"호출 지점 문구와 개수 표시");
    await uiClick(dashboard,"#evidence-list details summary");
    await uiClick(dashboard,"#evidence-list details button");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#source-code mark')?.textContent==='loadProof()'"),"호출 지점의 정확한 코드 강조");
    await uiClick(dashboard,"#source-open");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#js-title').textContent==='/callsite-proof.js' && document.querySelector('#js-response-raw mark')?.textContent==='loadProof()'"),"호출 지점을 JS 원문에서 강조");
    assert(await evaluate(dashboard,"[...document.querySelectorAll('#js-response-raw .token.keyword')].some(node=>node.textContent==='function')"));
    await evaluate(browserPage,`Promise.all(['/bundle-caller.js','/bundle-wrapper.js'].map(url=>new Promise((resolve,reject)=>{
      const script=document.createElement('script');
      script.src=url;script.onload=resolve;script.onerror=reject;document.head.append(script);
    })))`);
    await uiClick(dashboard,"[data-view=routes]");
    await selectRouteSource(dashboard,"all");
    await waitFor(() => evaluate(dashboard,"[...document.querySelectorAll('[data-route]')].some(node=>node.textContent.startsWith('GET /api/items/linked-proof'))"),"캡처된 JS의 전체 경로");
    await selectRoute(dashboard,"GET /api/items/linked-proof");
    await uiClick(dashboard,"#route-js-tab");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#evidence-list details summary')?.textContent==='URL 조합 근거'"),"번들 호출의 전체 경로와 근거");
    await uiClick(dashboard,"#evidence-list details summary");
    await evaluate(dashboard,"[...document.querySelectorAll('#evidence-list details button')].find(node=>node.textContent.startsWith('Axios 기본 URL 설정')).click()");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#source-code mark')?.textContent==='axios.create({baseURL: base})'"),"래퍼 파일에서 기본 URL 조합 근거 열기");
    assert(await evaluate(dashboard,"![...document.querySelectorAll('#route-tree [data-route]')].some(node=>node.textContent.startsWith('? /linked-proof'))"));
    await evaluate(browserPage,"fetch('/api/items/linked-proof').then(response=>response.json())");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#requests').options.length===1 && document.querySelector('#route-title').textContent.includes('/api/items/linked-proof')"),"실제 전송 기록을 같은 경로에 연결");
    await uiClick(dashboard,"[data-view=strings]");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#string-list').children.length >= 80"),"문자열 첫 페이지");
    await evaluate(dashboard,"(()=>{const scroll=document.querySelector('#string-scroll');scroll.scrollTop=scroll.scrollHeight;scroll.dispatchEvent(new Event('scroll'));})()");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#string-list').children.length > 80"),"문자열 스크롤 추가 로드");
    await evaluate(dashboard,"const textQuery=document.querySelector('#string-query');textQuery.value='상품 탐색 시험';textQuery.dispatchEvent(new Event('input'))");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#string-list').textContent.includes('상품 탐색 시험')"),"일반 문자열 검색");
    await uiClick(dashboard,"#string-paths-only");
    await waitFor(() => evaluate(dashboard,"!document.querySelector('#string-empty').hidden"),"경로 필터에서 일반 문자열 제외");
    await evaluate(dashboard,"const input=document.querySelector('#string-query');input.value='/api/items/export';input.dispatchEvent(new Event('input'))");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#string-list').textContent.includes('/api/items/export')"),"문자열 검색");
    await uiClick(dashboard,"#string-list button");
    await waitFor(() => evaluate(dashboard,"document.querySelectorAll('#occurrence-list button').length === 2"),"문자열 중복 위치");
    assert(await evaluate(dashboard,"document.querySelector('#occurrence-type').textContent==='URL·경로' && document.querySelector('#string-list > button').textContent==='/api/items/export'"));
    const stringHeaders = {"Content-Type":"application/json","X-Webmap-Action":"sync"};
    const stringsUrl = archive + "/" + start.site + "/strings";
    const exportGroup = (await read(stringsUrl, {method:"POST",headers:stringHeaders,
      body:JSON.stringify({query:"/api/items/export"})})).items[0];
    const fileId = exportGroup.positions[0].asset;
    const scriptHits = (await read(stringsUrl,{method:"POST",headers:stringHeaders,
      body:JSON.stringify({selected:exportGroup.id,asset:fileId})})).items[0].positions;
    await evaluate(dashboard,"const asset=document.querySelector('#string-asset');asset.value=" + JSON.stringify(fileId) + ";asset.dispatchEvent(new Event('change'))");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#string-list').textContent.includes('/api/items/export') && document.querySelector('#string-query').value==='/api/items/export'"),"파일 필터에서 검색어 유지");
    await uiClick(dashboard,"#string-list button");
    await waitFor(() => evaluate(dashboard,"document.querySelectorAll('#occurrence-list button').length===2"),"선택한 파일의 등장 위치");
    await evaluate(dashboard,"const all=document.querySelector('#string-asset');all.value='';all.dispatchEvent(new Event('change'))");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#string-list').textContent.includes('/api/items/export') && !document.querySelector('#string-asset').value"),"모든 파일 전환");
    const assetUrl = map.assets.find(asset => asset.id === fileId).url;
    const chunkPath = new URL(assetUrl).pathname;
    const oldFiles = (await read(capture + "/map")).scripts.filter(row => row.url === assetUrl).length;
    await evaluate(browserPage,"fetch(" + JSON.stringify(assetUrl) + ").then(response=>response.text())");
    await waitFor(async () => (await read(capture + "/map")).scripts.filter(row => row.url === assetUrl).length > oldFiles,"같은 파일의 재요청 수집");
    await uiClick(dashboard,"[data-view=scripts]");
    await waitFor(() => evaluate(dashboard,"[...document.querySelectorAll('#js-tree [data-script-path]')].some(node => node.dataset.scriptPath===" + JSON.stringify(chunkPath) + ")"),"경로별 JS 트리 표시");
    await evaluate(dashboard,"[...document.querySelectorAll('#js-tree [data-script-path]')].find(node=>node.dataset.scriptPath===" + JSON.stringify(chunkPath) + ").click()");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#js-requests').options.length>=2"),"JS 요청 기록 두 개 표시");
    await evaluate(dashboard,"const versions=document.querySelector('#js-requests');versions.value=" + JSON.stringify(fileId) + ";versions.dispatchEvent(new Event('change'))");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#js-request-raw').textContent.startsWith('GET ') && document.querySelector('#js-response-raw').textContent.includes('/api/items/export')"),"선택한 JS 요청의 원문 표시");
    assert(await evaluate(dashboard,`!document.querySelector('#js-http-panel').hidden &&
      [...document.querySelectorAll('#js-exchange > section')].every(section=>!section.hidden) &&
      document.querySelector('#js-http-modes [data-message-mode="compare"]').getAttribute('aria-pressed')==='true'`));
    await checkMessageModeOrder(dashboard,"js-http-modes");
    await uiClick(dashboard,'#js-http-modes [data-message-mode="request"]');
    assert(await evaluate(dashboard,"document.querySelector('#js-response-raw').closest('section').hidden"));
    await uiClick(dashboard,"#js-evidence-tab");
    await waitFor(() => evaluate(dashboard,"[...document.querySelectorAll('#js-references .row')].some(row=>row.textContent.includes('/api/items/export') && row.textContent.includes('HTTP 미관찰'))"),"코드에서만 찾은 경로 표시");
    await evaluate(dashboard,"[...document.querySelectorAll('#js-references .row')].find(row=>row.querySelector('code')?.textContent==='/api/items/export').querySelector('button').click()");
    await waitFor(() => evaluate(dashboard,"!!document.querySelector('#js-references .row #source-preview') && document.querySelector('#source-code mark')?.textContent==='/api/items/export' && !document.querySelector('#source-open').disabled"),"JS 트리 근거의 인라인 미리보기");
    await uiClick(dashboard,"#source-open");
    await waitFor(() => evaluate(dashboard,"!document.querySelector('#js-http-panel').hidden && !document.querySelector('#js-response-raw').closest('section').hidden && document.querySelector('#js-response-raw mark')?.textContent==='/api/items/export'"),"요청만 보기 상태에서도 JS 원문 강조 위치로 이동");
    await uiClick(dashboard,"#js-evidence-tab");
    await evaluate(dashboard,"[...document.querySelectorAll('#js-references .row button')].find(button=>button.textContent==='HTTP 관찰 · GET').click()");
    assert(await evaluate(dashboard,"!document.querySelector('#routes').hidden && document.querySelector('#route-title').textContent==='GET /api/items/42/detail'"));
    await uiClick(dashboard,"[data-view=scripts]");
    await evaluate(dashboard,"const records=document.querySelector('#js-requests');records.value=" + JSON.stringify(fileId) + ";records.dispatchEvent(new Event('change'))");
    await waitFor(() => evaluate(dashboard,"!document.querySelector('#js-open-strings').disabled"),"JS 파일에서 문자열 보기 준비");
    await uiClick(dashboard,"#js-open-strings");
    assert(await evaluate(dashboard,"document.querySelector('#string-asset').value===" + JSON.stringify(fileId) + " && !document.querySelector('#strings').hidden"));
    await evaluate(dashboard,"const query=document.querySelector('#string-query');query.value='/api/items/export';query.dispatchEvent(new Event('input'))");
    const offsets = [];
    const original = (await read(capture + "/records/" + fileId)).response_body.text;
    for (const index of [1,2]) {
      await uiClick(dashboard,"[data-view=strings]");
      await waitFor(() => evaluate(dashboard,"document.querySelector('#string-list button')?.textContent==='/api/items/export'"),"JS 문자열 다시 열기");
      await uiClick(dashboard,"#string-list button");
      await waitFor(() => evaluate(dashboard,"document.querySelectorAll('#occurrence-list .row > button').length===2"),"문자열 위치 두 개 표시");
      await evaluate(dashboard,"document.querySelectorAll('#occurrence-list .row > button')[" + (index-1) + "].click()");
      await waitFor(() => evaluate(dashboard,"!document.querySelector('#scripts').hidden && document.querySelector('#js-response-raw mark')?.textContent==='/api/items/export'"),"선택한 원문 위치에 노란 강조");
      const selected = await evaluate(dashboard,`(() => {
        const raw = document.querySelector('#js-response-raw');
        const mark = raw.querySelector('mark');
        return {id:document.querySelector('#js-requests').value,previous:${textBefore}(mark).length,raw:raw.textContent};
      })()`);
      assert.equal(selected.id,fileId);
      const body = selected.raw.indexOf("\r\n\r\n")+4;
      assert.equal(selected.raw.slice(body),original);
      offsets.push(selected.previous - body);
    }
    assert.deepEqual(offsets,scriptHits.map(position => position.range[0]));
    assert.notEqual(offsets[0],offsets[1]);
    assert((await copied("response","js-")).includes("/api/items/export"));

    await evaluate(browserPage,`(async () => {
      await fetch('/api/items/71/filter-proof').then(r=>r.text());
      await fetch('/api/items/72/filter-proof',{method:'POST',body:'{}'}).then(r=>r.text());
    })()`);
    await uiClick(dashboard,"[data-view=routes]");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#route-tree').textContent.includes('GET /api/items/71/filter-proof')"),"같은 경로의 GET 캡처");
    await selectRouteSource(dashboard,"all");
    assert(await evaluate(dashboard,`document.querySelector('#route-tree').textContent.includes('GET /api/items/71/filter-proof') &&
      document.querySelector('#route-tree').textContent.includes('POST /api/items/71/filter-proof') &&
      !document.querySelector('#route-tree').textContent.includes('/api/items/export')`));
    await selectRouteSource(dashboard,"js");
    const filterCandidates = ["POST /api/items/71/filter-proof", "POST /api/items/73/filter-proof"];
    const filterTree = "document.querySelector('#route-tree').textContent";
    for (const candidate of filterCandidates) assert((await evaluate(dashboard,filterTree)).includes(candidate));
    assert(!(await evaluate(dashboard,filterTree)).includes("GET /api/items/71/filter-proof"));
    assert(!(await evaluate(dashboard,filterTree)).includes("/api/items/export"));
    assert(await evaluate(dashboard,"document.querySelector('#graph-route-source').value==='js'"));
    const treeCandidates = await evaluate(dashboard,`[...document.querySelectorAll('#route-tree [data-route]')]
      .map(row=>row.firstChild.textContent + row.childNodes[1].textContent).sort()`);
    await uiClick(dashboard,"[data-view=graph]");
    assert.deepEqual(await evaluate(dashboard,"routeGraph.nodes('[routeId]').map(node=>node.data('label')).sort()"),treeCandidates);
    assert(await evaluate(dashboard,"routeGraph.edges().every(edge=>edge.target().position('x')-edge.source().position('x')===240)"));
    await setGraphQuery("71/filter-proof");
    assert.deepEqual(await evaluate(dashboard,"routeGraph.nodes('[routeId]').map(node=>node.data('label'))"),[filterCandidates[0]]);
    await setGraphQuery("");
    await uiClick(dashboard,"[data-view=routes]");
    await selectRoute(dashboard,filterCandidates[0]);
    const filterReference = "[...document.querySelectorAll('#evidence-list .row')].find(row=>row.querySelector('code')?.textContent==='/api/items/71/filter-proof')?.querySelector('button')";
    await waitFor(() => evaluate(dashboard,"!!(" + filterReference + ")"),"미관찰 호출의 JS 근거");
    await evaluate(dashboard,"(" + filterReference + ").click()");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#source-code mark')?.textContent.includes('/api/items/71/filter-proof') && !document.querySelector('#source-open').disabled"),"미관찰 호출 원문 미리보기");
    await uiClick(dashboard,"#source-open");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#js-response-raw mark')?.textContent.includes('/api/items/71/filter-proof')"),"미관찰 호출의 JS 파일로 이동");
    await uiClick(dashboard,"[data-view=graph]");
    await evaluate(browserPage,"window.submitFilterProof().then(r=>r.text())");
    await waitFor(() => evaluate(dashboard,"routeGraph.nodes('[routeId]').map(node=>node.data('label')).filter(label=>label.endsWith('/filter-proof')).join() === 'POST /api/items/73/filter-proof'"),"실제 POST 관찰 뒤 해당 후보만 제거");
    await uiClick(dashboard,"[data-view=routes]");
    assert(!(await evaluate(dashboard,filterTree)).includes(filterCandidates[0]));
    await selectRouteSource(dashboard,"http");
    assert(await evaluate(dashboard,"document.querySelector('#graph-route-source').value==='http'"));
    await selectRoute(dashboard,filterCandidates[0]);
    await waitFor(() => evaluate(dashboard,"document.querySelector('#request-raw').textContent.startsWith('POST /api/items/71/filter-proof')"),"실제 POST의 요청 원문 표시");

    await evaluate(browserPage, "(async()=>{for(let start=0;start<33;start+=6) await Promise.all(Array.from({length:Math.min(6,33-start)},(_,i)=>new Promise((ok,fail)=>{const s=document.createElement('script');s.src='/fixtures/queue/chunk-'+(start+i)+'.js';s.onload=ok;s.onerror=fail;document.head.append(s);})))})()");
    await uiClick(dashboard,"[data-view=routes]");
    await evaluate(browserPage,"fetch('/api/items/while-analyzing').then(r=>r.text())");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#route-tree').textContent.includes('GET /api/items/while-analyzing')"),"분석 중 HTTP 경로 표시");
    assert((await read(capture + "/map")).assets.some(asset => asset.status === "PENDING"));
    await waitFor(async () => {
      const data = await read(capture + "/map");
      return data.assets.filter(asset => asset.url.includes("/fixtures/queue/") && asset.status === "OK").length === 33;
    },"33개 청크 순차 분석",1000).catch(async error => {
      const assets = (await read(capture + "/map")).assets.filter(asset => asset.url.includes("/fixtures/queue/"));
      const states = {};
      for (const asset of assets) states[asset.status] = (states[asset.status] || 0) + 1;
      const session = (await read(api)).find(item => item.id === start.id);
      throw new Error(error.message + " · " + JSON.stringify({states,recordCount:session.record_count,analyzing:session.analyzing}));
    });

    await evaluate(browserPage,`fetch('/api/items/retention-proof?probe=LOCAL_ONLY_HTTP_QUERY&notify=notice%40example.test',{
      method:'POST',headers:{'Content-Type':'application/json','Authorization':'Bearer LOCAL_ONLY_HTTP_AUTH'},
      body:JSON.stringify({label:'ARCHIVED_HTTP_LABEL',email:'local_only_http_person@example.com'})
    }).then(response=>response.text())`);
    const retention = await waitFor(async () => {
      const route = (await read(capture + "/map")).routes.find(row=>row.path === "/api/items/retention-proof");
      if (route?.records.length) return read(capture + "/records/" + route.records[0].id);
    },"보관 범위 검증용 HTTP 원문 수집");
    assert.match(retention.url,/LOCAL_ONLY_HTTP_QUERY/);
    assert.match(retention.request_body.text,/ARCHIVED_HTTP_LABEL/);
    assert.match(retention.response_body.text,/ARCHIVED_HTTP_LABEL/);
    assert(Object.values(retention.wire_request_headers || retention.request_headers).includes("Bearer LOCAL_ONLY_HTTP_AUTH"));
    const stored = await read(archive + "/" + start.site + "/records/" + retention.id);
    assert.deepEqual(stored,{...retention,archived:true});
    await evaluate(browserPage,`new Promise((resolve,reject)=>{
      const script = document.createElement('script');
      script.src = '/secret-probe.js'; script.onload = ()=>resolve(true); script.onerror = reject;
      document.head.append(script);
    })`);
    await waitFor(async () => (await read(capture + "/map")).scripts.some(row=>row.url.endsWith("/secret-probe.js")),
      "비밀값 합성 JS 캡처");
    await checkPrivacy(dashboard,true);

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
      const state = await evaluate(dashboard,"({status:document.querySelector('#status').textContent,site:siteId,loading:refreshRunning,revision:mapRevision,view:currentView,hasStream:sessionData.routes.some(route=>route.path==='/api/stream-proof')})");
      throw new Error(error.message + " · " + JSON.stringify({dashboard:state,capture:stopped}));
    });
    await evaluate(dashboard,"[...document.querySelectorAll('[data-route]')].find(el => el.textContent.startsWith('GET /api/stream-proof')).click()");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#response-meta').textContent.includes('캡처 종료로 본문 미완료')"),"미완료 응답 상태 표시");
    await uiClick(browserPage,"#after");
    await delay(350);
    assert.equal((await read(api)).find(s => s.id === start.id).record_count, stopped.record_count);

    await evaluate(popup,"refresh()");
    await uiClick(popup,"#start");
    const continued = await waitFor(async () => (await read(api)).find(s => s.state === "active"),"같은 사이트에 새 캡처 시작");
    await waitFor(() => evaluate(popup,"document.querySelector('#status').textContent.includes('캡처 중')"),"새 캡처 준비");
    await evaluate(browserPage,"fetch('/api/items/site-merge').then(response=>response.text())");
    await waitFor(() => evaluate(dashboard,"document.querySelector('#route-tree').textContent.includes('GET /api/items/site-merge') && document.querySelector('#route-tree').textContent.includes('GET /api/stream-proof')"),"새 캡처와 기존 세션 경로를 같은 지도에서 확인");
    await uiClick(popup,"#stop");
    await waitFor(() => evaluate(popup,"!document.querySelector('#start').disabled"),"두 번째 캡처 종료");
    assert.equal((await read(api)).find(session => session.id===continued.id).state,"user");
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
      graphMethodBadges:true, graphDetailMinimizeRestore:true, graphCanvasClickAndPan:true, copiedHttpResponsesParsed:true,
      routeDetailTabs:true, inlineSourcePreview:true, independentResizableTrees:true,
      graphInspectorTabs:true, graphInspectorWidth:true, jsInspectorTabs:true,
      graphSeparateTab:true, graphGroupUsesSearch:true, graphFullPositionsRestored:true,
      graphRoundedConnections:true, graphSelectedPathHighlight:true,
      siteMapMerged:true, configurablePanelWidths:true, routeGraphSelection:true, stringFileFilter:true, copiedHttpMessages:true,
      jsTreeRecords:true, observedRouteFromJs:true, exactStringHighlights:true, jsReferenceFilter:true, routeSourceModes:true,
      observedOnlyTree:true, collapsePreserved:true,
      getPost:true, redirect:true, cache:true, wire304AndBrowser200:true, encodedPath:true,
      interruptedAfterStop:true, requestResponse:true, initiator:true, template:true,
      stringOccurrences:2, sensitive:true, stopped:true, outsideScope:true, routes:map.routes.length,
    }));
  } finally {
    connection.close();
  }
})().catch(error => {console.error(error);process.exitCode=1;});
