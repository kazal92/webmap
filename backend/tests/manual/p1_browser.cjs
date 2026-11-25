// p1_browser.py의 임시 대시보드에서 실제 Chrome DOM을 관찰한다.
const {spawn, execFileSync} = require('node:child_process');
const assert = require('node:assert/strict');
const path = require('node:path');
const [url, dir, source] = process.argv.slice(2);
const child = spawn('/opt/google/chrome/chrome', [
  '--headless','--no-sandbox','--disable-dev-shm-usage','--disable-background-networking',
  '--disable-component-update','--no-first-run','--remote-debugging-pipe',
  '--proxy-server=http://127.0.0.1:1','--proxy-bypass-list=127.0.0.1',
  '--user-data-dir='+path.join(dir,'chrome')
], {stdio:['ignore','ignore','ignore','pipe','pipe']});
let sequence=0, buffer='';
const pending=new Map();
function send(method,params={},sessionId) {
  return new Promise((resolve,reject)=>{
    const id=++sequence;
    pending.set(id,{resolve,reject});
    child.stdio[3].write(JSON.stringify({id,method,params,sessionId})+'\0');
  });
}
child.stdio[4].setEncoding('utf8').on('data',chunk=>{
  buffer+=chunk;
  let end;
  while((end=buffer.indexOf('\0'))>=0){
    const message=JSON.parse(buffer.slice(0,end));
    buffer=buffer.slice(end+1);
    const call=pending.get(message.id);
    if(!call) continue;
    pending.delete(message.id);
    if(message.error) call.reject(Error(message.error.message));
    else call.resolve(message.result);
  }
});
const timeout=setTimeout(()=>{child.kill();process.exitCode=1},30000);
(async()=>{
  const {targetId}=await send('Target.createTarget',{url:'about:blank'});
  const {sessionId}=await send('Target.attachToTarget',{targetId,flatten:true});
  const run=(method,params)=>send(method,params,sessionId);
  const evaluate=async expression=>(await run('Runtime.evaluate',{expression,returnByValue:true})).result.value;
  async function until(expression){
    for(let i=0;i<70;i++){
      if(await evaluate(expression)) return;
      await new Promise(r=>setTimeout(r,200));
    }
    throw Error('화면 대기 시간 초과: '+expression);
  }
  await run('Network.enable');
  await run('Page.navigate',{url});
  await until("document.querySelectorAll('#items tr[data-id]').length===1");
  await evaluate("document.querySelector('#items tr[data-id]').click()");
  await until("document.querySelector('#detail').textContent.includes('recent_evidence')");
  execFileSync('gori',['run','import','--db='+source,'--urls=-'],{input:'https://p0.invalid/second\n',stdio:['pipe','ignore','pipe']});
  await until("document.querySelectorAll('#items tr[data-id]').length===2");
  assert(await evaluate("document.querySelector('#items').textContent.includes('/second') && document.querySelector('#detail').textContent.includes('recent_evidence')"));
  console.log('Chrome: 새로고침 없이 목록 1→2행, 선택한 상세 유지');
})().catch(e=>{console.error(e.message);process.exitCode=1}).finally(()=>{clearTimeout(timeout);child.kill()});
