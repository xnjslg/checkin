// 复用固定上游签到函数，保留真实网页会话并通过官方账户状态回查结果。
const fs=require('fs'),path=require('path'),vm=require('vm'),{createRequire}=require('module');
const root=path.resolve(__dirname, '..'),source=process.cwd();
const deps=createRequire(path.join(root,'.runtime/deps/smzdm/package.json'));
const got=deps('got');
const events=[];
const silent={log(){},error(){},warn(){}};
function load(name,extra={}){
 const file=path.join(source,name);
 let code=fs.readFileSync(file,'utf8');
 if(name==='smzdm_checkin.js') code=code.slice(0,code.indexOf('!(async () => {'))+'\nmodule.exports={SmzdmCheckinBot};';
 if(name==='smzdm_task.js') code=code.slice(0,code.indexOf('!(async () => {'))+'\nmodule.exports={SmzdmNormalTaskBot};';
 const module={exports:{}};
 const req=(id)=>{
  if(id in extra)return extra[id];
  if(id==='got')return (url,opts)=>got(url,{...opts,retry:{limit:0},timeout:{request:20000}});
  if(id==='./env')return class {log(){} logErr(){} };
  if(id==='./sendNotify')return {};
  if(id==='crypto-js')return deps(id);
  return require(id);
 };
 vm.runInNewContext(code,{require:req,module,exports:module.exports,process,console:silent,setTimeout,URL,Buffer},{filename:file});
 return module.exports;
}
const raw=load('bot.js');
const allowed=new Set(['/vip','/checkin/show_view_v2','/checkin','/checkin/all_reward','/checkin/extra_reward','/task/list_v2','/task/event_view_article_sync','/robot/token','/getcaptcha/switch','/task/activity_task_receive']);
const requestApi=async(url,opts)=>{
 const u=new URL(url);
 const isAllowed=(u.hostname==='user-api.smzdm.com'&&allowed.has(u.pathname))||
  (u.hostname==='article-api.smzdm.com'&&(u.pathname==='/ranking_list/article_and_biji'||/^\/article_detail\/\w+$/.test(u.pathname)))||
  (u.hostname==='haojia-api.smzdm.com'&&/^\/detail\/\w+$/.test(u.pathname))||
  (u.hostname==='app-api.smzdm.com'&&u.pathname==='/common/config_data');
 if(!isAllowed)throw new Error('Unexpected endpoint: '+u.hostname+u.pathname);
 const r=await raw.requestApi(url,opts);
 events.push({path:u.pathname,ok:r.isSuccess,code:r.data?.error_code,message:r.data?.error_msg||''});
 return r;
};
const wrapped={...raw,requestApi};
function compact(v){
 if(!v)return null;
 return {signed:v.checkin?.client_has_checkin===true||v.checkin?.web_has_checkin==='1',
   checkin_days:v.checkin?.daily_checkin_num,experience:v.vip?.exp_current,
   level:v.vip?.exp_level};
}
function taskRows(v,rows=[]){
 if(Array.isArray(v))for(const x of v)taskRows(x,rows);
 else if(v&&typeof v==='object'){
  if('task_name'in v)rows.push({name:v.task_name,type:v.task_event_type,status:v.task_status});
  for(const x of Object.values(v))taskRows(x,rows);
 }return rows;
}
(async()=>{
 const {SmzdmCheckinBot}=load('smzdm_checkin.js',{'./bot':wrapped});
 const bot=new SmzdmCheckinBot(process.env.SMZDM_COOKIE,process.env.SMZDM_SK||'');
 bot.token=decodeURIComponent(process.env.SMZDM_COOKIE.match(/(?:^|;\s*)sess=([^;]+)/)?.[1]||'');
 bot.getHeaders=()=>({Cookie:process.env.SMZDM_COOKIE,'User-Agent':process.env.SMZDM_USER_AGENT_WEB||'Mozilla/5.0'});
 const before=compact(await bot.getVipInfo());
 let status='LOGIN';
 if(before){
  if(!before.signed){await bot.getCheckinCard();await bot.checkin();}
  const checked=compact(await bot.getVipInfo());
  if(checked?.signed){await bot.allReward();await bot.extraReward();status=before.signed?'ALREADY':'COMPLETED';}
  else status='FAILED';
 }
 const library=load('library_task.js',{'./bot':wrapped});
 const {SmzdmNormalTaskBot}=load('smzdm_task.js',{'./bot':wrapped,'./library_task':library});
 const taskBot=new SmzdmNormalTaskBot(process.env.SMZDM_COOKIE);
 taskBot.getHeaders=bot.getHeaders;taskBot.token=bot.token;
 const available=await taskBot.getTaskList();const taskResults=[];
 if(process.env.SMZDM_BROWSE==='true'&&['ALREADY','COMPLETED'].includes(status)){
  for(const task of available.tasks){
   if(task.task_event_type!=='interactive.view.article')continue;
   let outcome;
   try{
    if(task.task_status==='2')outcome=await taskBot.doViewTask(task);
    else if(task.task_status==='3')outcome=await taskBot.receiveReward(task.task_id);
   }catch(error){outcome={isSuccess:false,msg:'任务执行中断：'+error.name};}
   if(outcome)taskResults.push({name:task.task_name,ok:outcome.isSuccess,message:outcome.msg||''});
  }
 }
 const after=compact(await bot.getVipInfo());
 const refreshed=await taskBot.getTaskList();
 if(taskResults.some(v=>!v.ok))status='PARTIAL';
 const report={status,before,after,events,tasks:taskRows(refreshed.tasks),taskResults,scope:'签到及签到奖励；开启 SMZDM_BROWSE 时执行免费文章浏览任务'};
 const day=new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Shanghai'}).format(new Date()).replaceAll('-','');
 const dir=path.join(root,'.runtime/reports','smzdm-'+day);fs.mkdirSync(dir,{recursive:true,mode:0o700});
 fs.writeFileSync(path.join(dir,Date.now()+'.json'),JSON.stringify(report,null,2),{mode:0o600});
 console.log(JSON.stringify(report));console.log('SMZDM '+status);
 if(status==='PARTIAL'){console.log('SMZDM ALREADY');console.log('SMZDM FAILED');}
 process.exitCode=['COMPLETED','ALREADY','PARTIAL'].includes(status)?0:1;
})().catch(e=>{
 fs.writeFileSync(path.join(root,'secrets/smzdm-error-private.json'),JSON.stringify({type:e.name,message:e.message,events}),{mode:0o600});
 console.log('SMZDM FAILED');console.log('Execution error: '+e.name);process.exitCode=1;
});
