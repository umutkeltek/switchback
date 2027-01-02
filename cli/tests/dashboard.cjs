const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const vm = require('node:vm');
const html = readFileSync(process.argv[2] || 'crates/sb-server/src/dashboard.html','utf8');
const js = html.split('<script>').pop().split('</script>')[0];
const dom = {}, listeners = {}, calls = [], cache = new Map();
const document = { addEventListener(){}, getElementById(id) {
  return dom[id] ??= {dataset:{},value:'',addEventListener(type,fn){ listeners[id+type]=fn; }};
}};
const env={window:{addEventListener(){}},document, URL, AbortSignal, location:{origin:'http://localhost'}, console, localStorage:{
 getItem:k=>cache.get(k),setItem:(k,v)=>cache.set(k,v)},fetch:(path,opts)=>new Promise(done=>calls.push({path,done,opts}))};
vm.runInNewContext(js.slice(0,js.lastIndexOf('\ntick();'))+'\nrender=()=>{};globalThis.api={app,tick,runRoutePreview,nativeInitCommand};',env);
const {app,tick,runRoutePreview} = env.api;
const starter = env.api.nativeInitCommand().split('\n');
assert.deepEqual(starter.slice(-2), [
 'SWITCHBACK_BASE_URL="http://${SWITCHBACK_HOST:-localhost}:${SWITCHBACK_PORT:-8765}"',
 'open "${SWITCHBACK_BASE_URL%/}/"',
]);
function finish(batch,value,ok=true) {
 batch.forEach(({done})=>done({ok,status:ok?200:401,json:async()=>({value})}));
}
(async()=>{
 let a=tick(); finish(calls.splice(0),'old'); await a;
 assert.equal(app.data.providers.value,'old');
 a=tick(); finish(calls.splice(0),'denied',false); await a;
 assert.ok(!app.data.providers,'old provider data survived an access error');
 assert.ok(app.endpointErrors.providers);
 a=tick(); const old=calls.splice(0);
 const prev=runRoutePreview();const preview=calls.splice(0);
 listeners.apiKeychange({target:{value:'new'}});
 assert.ok(!app.data.providers);
 const fresh=calls.splice(0);assert.equal(fresh.length,9);
 finish(fresh,'new');finish(old,'old');finish(preview,'old');
 await Promise.all([prev,a]);await new Promise(setImmediate);
 assert.equal(app.data.providers.value,'new');assert.equal(app.routePreview,null);
 a=tick();const b=tick();assert.equal(calls.length,9);
 finish(calls.splice(0),'current'); await Promise.all([a,b]);
 a=runRoutePreview();listeners.clearPreviewclick();finish(calls.splice(0),'gone');await a;
 assert.equal(app.routePreview,null);
 a=runRoutePreview();listeners.routeModelinput();finish(calls.splice(0),'gone');await a;
 assert.equal(app.routePreview,null);
 console.log('PASS access loss, overlap, key changes, preview clear and model edit');
})().catch(error=>{console.error(error);process.exitCode=1;});
