// 验证固定上游接线、只读限制、未知结果不重放和登录失效前不写入。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {loadUpstream, makeTransport, run} = require('../adapters/didi_adapter.cjs');
const source = path.join(__dirname, '..', '.runtime/sources/didi-hudiemon/index.js');
function temp(t) {const dir=fs.mkdtempSync(path.join(os.tmpdir(),'didi-test-'));t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));return path.join(dir,'state.json');}
function reply(data) {return new Response(JSON.stringify(data), {status:200,headers:{'content-type':'application/json'}});}
function config(endpoint, data={}) {return {url:'https://'+endpoint,method:'post',data:JSON.stringify(data),headers:{}};}
const sign='ut.xiaojukeji.com/ut/welfare/api/action/dailySign';
test('只读不发送写请求', async t=>{
 let sent=0;const io=makeTransport({token:'test'},temp(t),true,async()=>{sent++;});
 await assert.rejects(io.adapter(config(sign)),/readonly/);assert.equal(sent,0);
});
test('未知写请求持久记录，重启不重放', async t=>{
 const file=temp(t);let sent=0;
 const network=async()=>{sent++;throw Error('secret URL');};
 await assert.rejects(makeTransport({token:'test'},file,false,network).adapter(config(sign)),/request_unconfirmed/);
 await assert.rejects(makeTransport({token:'test'},file,false,network).adapter(config(sign)),/already_attempted_today|previous_request_unconfirmed/);
 assert.equal(sent,1);
});
test('未核对报名和充值动作禁止发送', async t=>{
 const io=makeTransport({token:'test'},temp(t),false,async()=>{throw Error('must not send');});
 await assert.rejects(io.adapter(config('ut.xiaojukeji.com/ut/welfare/api/action/joinDivide')),/unapproved_action/);
});
test('已确认签到同日复跑只引用回执，不再请求', async t=>{
 const file=temp(t);let sent=0;
 const network=async()=>{sent++;return reply({errno:0,data:{}});};
 await makeTransport({token:'test'},file,false,network).adapter(config(sign));
 const io=makeTransport({token:'test'},file,false,network);
 await assert.rejects(io.adapter(config(sign)),/already_confirmed_today/);
 assert.equal(sent,1);
});
test('HTTP 404 查询记录为接口错误，不误作未知写结果', async t=>{
 const io=makeTransport({token:'test'},temp(t),false,async()=>new Response('not found',{status:404}));
 await assert.rejects(io.adapter(config('game.xiaojukeji.com/api/game/coaster/hall')));
 assert.equal(io.calls[0].state,'http_error');assert.equal(io.calls[0].http,404);
});
test('固定上游登录失败时不执行领券签到', {skip: !fs.existsSync(source) && '请先 prepare didi-hudiemon'}, async t=>{
 const io=makeTransport({token:'test'},temp(t),false,async(url)=>reply(url.pathname.endsWith('/init')?{errno:0,data:{}}:{errno:6001,errmsg:'expired'}));
 const upstream=loadUpstream(source,{token:'test'},io.adapter);
 const report=await run(upstream,io,false);
 assert.equal(report.state,'LOGIN');assert.equal(io.calls.filter(x=>x.write).length,0);
});
test('原始领券和签到模块走适配器，记录业务失败并回查余额', {skip: !fs.existsSync(source) && '请先 prepare didi-hudiemon'}, async t=>{
 let reads=0;
 const io=makeTransport({token:'test'},temp(t),false,async(url,options)=>{
  const body=JSON.parse(options.body);
  if(url.pathname.endsWith('/init'))return reply({errno:0,data:{}});
  assert.equal(body.token,'test');
  if(url.pathname.endsWith('/getBubble'))return reply({errno:0,data:{bubble_list:[],bonus_info:{total_amount:++reads>2?2:1}}});
  if(url.pathname.endsWith('/receive')){assert.equal(body.env.cityId,'123');return reply({errno:1000010006,errmsg:'当前城市无活动',data:{rewards:[]}});}
  if(url.pathname.endsWith('/dailySign')){assert.ok(url.searchParams.get('wsgsig'));return reply({errno:0,data:{subsidy_state:{subsidy_amount:1}}});}
  if(url.pathname.endsWith('/divideData'))return reply({errno:0,data:{divide_data:{divide:{}}}});
  throw Error('unexpected endpoint');
 });
 const report=await run(loadUpstream(source,{token:'test',location:{cityId:'123',lat:'',lng:''}},io.adapter),io,false);
 assert.equal(report.state,'PARTIAL');assert.equal(report.parts.coupons.ok,false);assert.equal(report.parts.sign.ok,true);
 assert.equal(report.balance_delta,1);assert.equal(io.calls.filter(x=>x.endpoint.endsWith('/receive')).length,4);
});
