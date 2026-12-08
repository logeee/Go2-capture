const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const nodes={},posts=[];let offline=false,task=0;
function el(){return {value:'',textContent:'',hidden:false,disabled:false,children:[],append(x){this.children.push(x)},replaceChildren(){this.children=[]}}}
const state={session:null,source_readiness:{state:'ready',message:'视频与点云正在更新，可以开始采集'},storage_external:true,session_summaries:[],disk_free_bytes:2**31,recovery:{state:'idle',message:'idle'}};
const context=vm.createContext({location:{hash:'',pathname:'/',search:''},history:{replaceState(){}},window:{addEventListener(){}},confirm:()=>true,URLSearchParams,document:{getElementById:id=>nodes[id]||(nodes[id]=el()),createElement:el,createTextNode:text=>({textContent:text})},AbortController,setTimeout,clearTimeout,setInterval:()=>0,fetch:async(path,q)=>{
 if(offline)throw Error('offline');if(!q.body)return {ok:true,json:async()=>JSON.parse(JSON.stringify(state))};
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
 assert.equal(nodes.start.disabled,false,'Ready source and external storage enable start');
 await vm.runInContext('Promise.all([action(true),action(true)])',context);
 assert.equal(posts.filter(p=>p[0]==='/api/tasks').length,1,'Double click creates one task');
 assert.match(posts[0][1].name,/^采集 /,'Blank name is generated automatically');
 assert.equal(posts.filter(p=>p[0].endsWith('/start')).length,1);
 await vm.runInContext('action(false)',context);assert.equal(posts.filter(p=>p[0]==='/api/stop').length,1);
 const row=nodes.exports.children[0],link=row.children[1];assert.equal(link.textContent,'下载数据包');
 await vm.runInContext('refresh()',context);assert.equal(nodes.exports.children[0],row,'Polling preserves download link');
 state.storage_external=false;await vm.runInContext('refresh()',context);assert.equal(nodes.start.disabled,true);assert.match(nodes.message.textContent,/外置采集硬盘/);
 state.storage_external=true;state.battery_stop=true;await vm.runInContext('refresh()',context);assert.equal(nodes.start.disabled,true);assert.match(nodes.message.textContent,/低电/);
 state.battery_stop=false;state.source_readiness.state='points_not_advancing';await vm.runInContext('refresh()',context);assert.equal(nodes.start.disabled,true);
 offline=true;await vm.runInContext('refresh()',context);assert.match(nodes.state.textContent,/不可用/);assert.equal(nodes.start.disabled,true);
 offline=false;state.source_readiness.state='ready';state.recovery={state:'idle',message:'idle'};await vm.runInContext('recover()',context);assert.equal(posts.filter(p=>p[0]==='/api/recover').length,1);
 state.recovery={state:'succeeded',message:'complete'};await vm.runInContext('refresh()',context);assert.match(nodes.message.textContent,/已恢复/);
 state.tasks=[{id:'older',order:1},{id:'newer',order:2}];state.session=null;
 state.session_summaries=[{id:'20261118T220000-00000001',label:'old clock',state:'stopped',duration_seconds:65,task:{task_id:'older'}},{id:'20261118T180000-00000002',label:'new task',state:'stopped',duration_seconds:3723,task:{task_id:'newer'}}];
 await vm.runInContext('refresh()',context);assert.match(nodes.exports.children[0].children[0].textContent,/^new task/);assert.match(nodes.exports.children[0].children[0].textContent,/1小时 2分 3秒/);
 console.log('PASS mobile UI blockers, one-click capture, recovery, duration and export');
})().catch(e=>{console.error(e);process.exitCode=1});
