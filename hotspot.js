let busy=false,last=null,exportKey='';const $=id=>document.getElementById(id);
function formatDuration(value,estimated){const total=Math.max(0,Math.round(Number(value)));if(!Number.isFinite(total))return '时长未知';const hours=Math.floor(total/3600),minutes=Math.floor(total%3600/60),seconds=total%60;const text=hours?hours+'小时 '+minutes+'分 '+seconds+'秒':minutes?minutes+'分 '+seconds+'秒':seconds+'秒';return (estimated?'约 ':'')+text}
function showRecovery(r){
 r=r||{state:'idle',message:'尚未执行系统恢复'};const running=r.state==='running';
 $('recover').disabled=busy||running;$('recovery').textContent=r.message||'恢复状态未知';
 if(running){$('state').textContent='正在恢复采集系统';$('start').disabled=$('stop').disabled=true}
 else if(r.state==='failed')$('message').textContent=r.message||'系统恢复失败，请查看恢复日志';
 else if(r.state==='succeeded')$('message').textContent='系统已恢复，并已开始新的采集任务。';
 return running
}
async function req(path,data){
 const control=new AbortController(),timer=setTimeout(()=>control.abort(),8000);
 try{
  const r=await fetch(path,{method:data?'POST':'GET',cache:'no-store',headers:data?{'Content-Type':'application/json'}:{},body:data?JSON.stringify(data):undefined,signal:control.signal});
  const d=await r.json();if(!r.ok)throw Error(d.error||'请求失败');return d;
 }catch(e){if(e.name==='AbortError')throw Error(data?'操作结果尚未确认，请等待状态刷新，不要连续点击。':'状态请求超时');throw e}
 finally{clearTimeout(timer)}
}
function render(d){
 last=d;const s=d.session||{},active=s.state==='recording',ready=d.source_readiness?.state==='ready',recovering=d.recovery?.state==='running';
 const topics=(active?s.communication_live?.mirror:s.communication_capture?.last_capture?.mirror)?.topics||{};
 $('state').textContent=active?'正在采集':s.state==='interrupted'?'上次采集意外中断':'准备采集';
 $('ready').textContent=d.source_readiness?.message||'正在检查数据源';
 $('start').hidden=active;$('stop').hidden=!active;
 $('start').disabled=!!(busy||active||!ready||d.battery_stop||recovering);$('stop').disabled=busy||!active||recovering;
 $('video').textContent=s.video||0;$('cloud').textContent=s.complete_cloud_messages||0;
 $('bytes').textContent=((s.bytes_total||s.bytes||0)/1048576).toFixed(1)+' MB';
 $('telemetry').textContent='低频机身状态 '+(topics['rt/lf/lowstate']||0)+' · 运动状态 '+(topics['rt/lf/sportmodestate']||0);
 $('disk').textContent='可用空间 '+(d.disk_free_bytes/1073741824).toFixed(1)+' GiB · 写入错误 '+(s.errors||0);
 const b=d.battery;$('battery').textContent=b?'BMS 上报电量 '+b.soc+'%'+(b.age_seconds>10?'（旧数据，请观察机身电池）':''):'当前无新电量读数，请同时观察机身电池。';
 if(d.battery_stop)$('message').textContent='BMS 上报低电，已停止并保存，请更换电池。';
 else if(s.last_error)$('message').textContent=s.last_error;
 else if(s.state==='interrupted')$('message').textContent='上次任务未正常结束；可下载已有文件，完整性需检查。';
 $('preview').hidden=!s.video;if(s.video)$('preview').src='/api/preview.jpg?v='+s.video;
 const order=new Map((d.tasks||[]).map(t=>[t.id,t.order||0]));
 const runs=(d.session_summaries||[]).slice().sort((a,b)=>
  Number(b.id===s.id)-Number(a.id===s.id)||(order.get(b.task?.task_id)||0)-(order.get(a.task?.task_id)||0)||b.id.localeCompare(a.id)).slice(0,15);
 showRecovery(d.recovery);
 const nextKey=JSON.stringify([active?s.id:null,runs.map(r=>[r.id,r.label,r.state,r.duration_seconds,r.duration_estimated])]);
 if(nextKey===exportKey)return;exportKey=nextKey;
 $('exports').replaceChildren();
 for(const run of runs){
  const row=document.createElement('div');row.className='run';const p=document.createElement('p');p.textContent=(run.state==='interrupted'?'[中断] ':'')+(run.label||run.id)+' · 采集时长 '+formatDuration(run.duration_seconds,run.duration_estimated);row.append(p);
  if(active&&run.id===s.id)row.append(document.createTextNode('采集中，停止后可下载。'));
  else{const a=document.createElement('a');a.href='/export/'+run.id;a.download=run.id+'.tar';a.textContent='下载数据包';row.append(a)}
  $('exports').append(row);
 }
}
async function refresh(){
 try{render(await req('/api/status'))}
 catch(e){
  $('start').disabled=$('stop').disabled=true;$('state').textContent='连接中断，录制状态未确认';$('ready').textContent='等待重新连接';$('message').textContent='关闭网页不会发出停止命令；请重新连接后查看状态并停止。';
  try{showRecovery(await req('/api/recovery/status'))}catch(_){$('recover').disabled=true;$('recovery').textContent='系统恢复入口暂不可用'}
 }
}
async function action(start){
 if(busy)return;busy=true;$('start').disabled=$('stop').disabled=true;$('message').textContent=start?'正在开始…':'正在停止并保存…';
 try{
  if(start){const name=$('name').value.trim()||'采集 '+new Date().toLocaleString('zh-CN',{hour12:false});const task=await req('/api/tasks',{name});await req('/api/tasks/'+task.id+'/start',{});$('name').value='';$('message').textContent='已开始机载采集。'}
  else{await req('/api/stop',{});$('message').textContent='已停止并保存，可在下面下载数据包。'}
 }catch(e){$('message').textContent=e.message}
 finally{busy=false;await refresh()}
}
async function recover(){
 if(busy||!confirm('将封存当前录制，依次重启视频、点云与录制服务，并自动开始一个新任务。热点和机器人控制不会重启。是否继续？'))return;
 busy=true;$('start').disabled=$('stop').disabled=$('recover').disabled=true;$('message').textContent='恢复请求正在提交，请勿重复点击……';
 try{showRecovery(await req('/api/recover',{}));$('message').textContent='恢复已开始，通常在 90 秒内完成。'}
 catch(e){$('message').textContent=e.message}
 finally{busy=false;await refresh()}
}
$('start').onclick=()=>action(true);$('stop').onclick=()=>action(false);$('recover').onclick=recover;refresh();setInterval(()=>{if(!busy)refresh()},2000);
