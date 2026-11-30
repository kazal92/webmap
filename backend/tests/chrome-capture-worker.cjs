const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const worker = fs.readFileSync(path.join(__dirname,"../../chrome-capture-extension/worker.js"),"utf8");
const site = "http://127.0.0.1:7411";

function harness() {
  const sent = [];
  let listener;
  const ctx = vm.createContext({
    URL, TextEncoder, TextDecoder, AbortSignal, crypto, setTimeout, clearTimeout,
    fetch:async (url,options) => {
      sent.push({type:url.split("/").at(-1), data:JSON.parse(options.body)});
      const record_count = sent.filter(item => item.type === "record").length;
      return {ok:true,json:async () => ({accepted:true, record_count, omitted:0, state:"user"})};
    },
    chrome:{
      debugger:{
        onEvent:{addListener(fn){listener=fn;}}, onDetach:{addListener(){}},
        sendCommand:async () => ({body:"response",base64Encoded:false}), detach:async () => {},
      },
      runtime:{onMessage:{addListener(){}}, onConnect:{addListener(){}}},
    },
  });
  vm.runInContext(worker,ctx);
  vm.runInContext(`active={id:"test", tab:7, scope:"${site}", main:"root",
    server:"http://127.0.0.1:7412",key:"",requests:new Map(),wire:new Map(),pending:new Set(),dropped:0,saved:0,omitted:0}`,ctx);
  const emit = (kind, data) => listener({tabId:7}, "Network." + kind, data);
  function request(id, url, extra = {}) {
    emit("requestWillBeSent",{requestId:id, wallTime:1000, type:"Fetch", documentURL:site+"/",
      request:{url, method:"GET", headers:{}}, ...extra});
  }
  function response(id,status,hasExtraInfo=true) {
    emit("responseReceived",{requestId:id,type:"Fetch",hasExtraInfo,response:{status,headers:{},mimeType:"text/plain"}});
  }
  function wire(id,side,tag,statusCode) {
    const event = side === "request" ? "requestWillBeSentExtraInfo" : "responseReceivedExtraInfo";
    emit(event,{requestId:id,headers:{"X-Fixture-Hop":tag},statusCode});
  }
  const end = id => emit("loadingFinished",{requestId:id});
  const stop = () => vm.runInContext("stop('user')",ctx);
  const records = () => sent.filter(item => item.type === "record").map(item => item.data);
  return {request,response,wire,end,stop,records,sent};
}

test("preserves open responses at stop and ignores events after stop begins", async () => {
  const h = harness();
  for (let index = 0; index < 35; index++) {
    const id = "slow-" + index;
    h.request(id,site+"/"+id);
    h.response(id,200,false);
  }
  const stopping = h.stop();
  h.request("late",site+"/late");
  await stopping;
  assert.equal(h.records().length,35);
  assert(h.records().every(row => row.status === 200 && row.interrupted && row.response_body.state === "interrupted"));
  assert.equal(h.sent.at(-1).type,"stop");
  assert.equal(h.sent.at(-1).data.dropped,0);
});

test("keeps separated redirect extras and delayed wire 304 with effective 200", async () => {
  const h = harness();
  const id = "redirect";
  const outside = "http://127.0.0.1:7413/outside";
  // 첫 요청의 양쪽 정보가 기본 이벤트보다 먼저 왔다.
  h.wire(id,"request","first");
  h.wire(id,"response","first",302);
  h.request(id,site+"/first");
  h.request(id,outside,{redirectHasExtraInfo:true,redirectResponse:{status:302}});
  h.wire(id,"request","outside");
  h.wire(id,"response","outside",302);
  h.request(id,site+"/cached",{redirectHasExtraInfo:true,redirectResponse:{status:302}});
  h.response(id,200);
  h.end(id);
  h.wire(id,"request","final");
  h.wire(id,"response","final",304);
  await h.stop();

  const records = Object.fromEntries(h.records().map(row => [new URL(row.url).pathname,row]));
  assert.deepEqual(Object.keys(records).sort(),["/cached","/first"]);
  assert.equal(records["/first"].wire_request_headers["X-Fixture-Hop"],"first");
  assert.equal(records["/first"].wire_response_headers["X-Fixture-Hop"],"first");
  assert.equal(records["/first"].wire_status,302);
  assert.equal(records["/cached"].wire_request_headers["X-Fixture-Hop"],"final");
  assert.equal(records["/cached"].wire_response_headers["X-Fixture-Hop"],"final");
  assert.equal(records["/cached"].wire_status,304);
  assert.equal(records["/cached"].status,200);
  assert.equal(records["/cached"].response_body.text,"response");
});

test("skips a redirect hop with no extra information", async () => {
  const h = harness();
  const id = "redirect";
  h.request(id,site+"/without-extra");
  h.wire(id,"request","second");
  h.request(id,site+"/with-extra",{redirectHasExtraInfo:false,redirectResponse:{status:302}});
  h.wire(id,"response","second",200);
  h.response(id,200);
  h.end(id);
  await h.stop();
  const [first,second] = h.records();
  assert.equal(first.wire_request_headers,undefined);
  assert.equal(second.wire_request_headers["X-Fixture-Hop"],"second");
  assert.equal(second.wire_response_headers["X-Fixture-Hop"],"second");
});

test("buffers 33 results completed in one event burst", async () => {
  const h = harness();
  for (let number = 0; number < 33; number++) {
    const id = "burst-" + number;
    h.request(id,site+"/"+id);
    h.response(id,200,false);
    h.end(id);
  }
  await h.stop();
  assert.equal(h.records().length,33);
  assert.equal(h.sent.at(-1).data.dropped,0);
});

test("captures sibling subdomains only when scopeMode is subdomains", async () => {
  const ctx = vm.createContext({
    URL, TextEncoder, TextDecoder, AbortSignal, crypto, setTimeout, clearTimeout,
    fetch: async () => ({ok: true, json: async () => ({accepted: true, record_count: 1, omitted: 0, state: "user"})}),
    chrome: {
      debugger: {
        onEvent: {addListener() {}}, onDetach: {addListener() {}},
        sendCommand: async () => ({body: "", base64Encoded: false}), detach: async () => {},
      },
      runtime: {onMessage: {addListener() {}}, onConnect: {addListener() {}}},
    },
  });
  vm.runInContext(worker, ctx);
  assert.equal(vm.runInContext('inCaptureScope("https://smartfarmagent.urbangreenfarm.co.kr", "https://urbangreenfarm.co.kr", "origin")', ctx), false);
  assert.equal(vm.runInContext('inCaptureScope("https://smartfarmagent.urbangreenfarm.co.kr", "https://urbangreenfarm.co.kr", "subdomains")', ctx), true);
  assert.equal(vm.runInContext('inCaptureScope("https://api.example.com", "https://app.example.com", "subdomains")', ctx), true);
  assert.equal(vm.runInContext('inCaptureScope("https://other.co.kr", "https://urbangreenfarm.co.kr", "subdomains")', ctx), false);
  assert.equal(vm.runInContext('inCaptureScope("http://smartfarmagent.urbangreenfarm.co.kr", "https://urbangreenfarm.co.kr", "subdomains")', ctx), false);
});
