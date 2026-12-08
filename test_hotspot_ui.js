const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const nodes={},posts=[];let offline=false,unauthorized=false,task=0;
function el(){return {value:'',textContent:'',hidden:false,disabled:false,children:[],append(x){this.children.push(x)},replaceChildren(){this.children=[]}}}
const state={session:null,source_readiness:{state:'ready',message:'ready'},session_summaries:[],disk_free_bytes:2**31,recovery:{state:'idle',message:'idle'}};
const context=vm.createContext({location:{hash:'',pathname:'/',search:''},history:{replaceState(){}},window:{addEventListener(){}},confirm:()=>true,URLSearchParams,document:{getElementById:id=>nodes[id]||(nodes[id]=el()),createElement:el,createTextNode:text=>({textContent:text})},AbortController,setTimeout,clearTimeout,setInterval:()=>0,fetch:async(path,q)=>{
 if(offline)throw Error('offline');if(unauthorized)return {ok:false,status:401,json:async()=>({error:'Login required'})};if(!q.body)return {ok:true,json:async()=>JSON.parse(JSON.stringify(state))};
 const data=JSON.parse(q.body);posts.push([path,data]);
 if(path==='/api/recover'){state.recovery={state:'running',step:'requested',message:'recovering'};return {ok:true,json:async()=>state.recovery}}
 if(path==='/api/tasks')return {ok:true,json:async()=>({id:'task-'+(++task).toString(16).padStart(16,'0')})};
 if(path.endsWith('/start')){state.session={id:'20261118T000000-00000001',label:'auto',state:'recording',video:1,complete_cloud_messages:1};state.session_summaries=[state.session]}
 if(path==='/api/stop')state.session.state='stopped';
 return {ok:true,json:async()=>state.session};
}});
vm.runInContext(fs.readFileSync(process.argv[2]||'hotspot.js','utf8'),context);
(async()=>{
 await new Promise(setImmediate);
 assert.equal(nodes.start.disabled,false,'Ready source enables start');
 await vm.runInContext('Promise.all([action(true),action(true)])',context);
 assert.equal(posts.filter(p=>p[0]==='/api/tasks').length,1,'Double click creates one task');
 assert.match(posts[0][1].name,/^采集 /,'Blank name is generated automatically');
 assert.equal(posts.filter(p=>p[0].endsWith('/start')).length,1);
 assert.equal(nodes.stop.hidden,false);assert.equal(nodes.start.hidden,true);
 await vm.runInContext('action(false)',context);assert.equal(posts.filter(p=>p[0]==='/api/stop').length,1);
 const row=nodes.exports.children[0],link=row.children[1];assert.equal(link.textContent,'下载数据包');
 await vm.runInContext('refresh()',context);assert.equal(nodes.exports.children[0],row,'Status polling preserves download link and focus');
 offline=true;await vm.runInContext('refresh()',context);assert.match(nodes.state.textContent,/未确认/);assert.equal(nodes.start.disabled,true);assert.equal(nodes.stop.disabled,true);
 offline=false;state.session.state='recording';await vm.runInContext('refresh()',context);assert.equal(nodes.stop.disabled,false);
 state.battery_stop=true;await vm.runInContext('refresh()',context);assert.equal(nodes.stop.disabled,false,'Low battery must not disable manual stop');
 state.session.state='interrupted';state.battery_stop=false;await vm.runInContext('refresh()',context);assert.match(nodes.state.textContent,/中断/);
 state.source_readiness.state='points_not_advancing';await vm.runInContext('refresh()',context);assert.equal(nodes.start.disabled,true);
 state.recovery={state:'idle',message:'idle'};await vm.runInContext('recover()',context);
 assert.equal(posts.filter(p=>p[0]==='/api/recover').length,1,'Recovery click submits one fixed request');assert.equal(nodes.recover.disabled,true);
 state.recovery={state:'succeeded',message:'complete'};await vm.runInContext('refresh()',context);assert.match(nodes.message.textContent,/已恢复/);
 state.tasks=[{id:'older',order:1},{id:'newer',order:2}];state.session=null;
 state.session_summaries=[{id:'20261118T220000-00000001',label:'old clock',state:'stopped',duration_seconds:65,task:{task_id:'older'}},{id:'20261118T180000-00000002',label:'new task',state:'stopped',duration_seconds:3723,task:{task_id:'newer'}}];
 await vm.runInContext('refresh()',context);assert.match(nodes.exports.children[0].children[0].textContent,/^new task/,'Task order survives device wall-clock rollback');
 assert.match(nodes.exports.children[0].children[0].textContent,/1小时 2分 3秒/,'Saved package shows capture duration');
 if(process.argv[2]){unauthorized=true;await vm.runInContext('refresh()',context);assert.equal(nodes.auth.hidden,false);assert.equal(nodes.workspace.hidden,true,'Unauthorized UI cannot present recording controls')}
 console.log('PASS mobile UI: automatic name, double-click guard, stop, stable export link, offline/recovery, low battery stop, interrupted and stale source (DOM simulation)');
})().catch(e=>{console.error(e);process.exitCode=1});
