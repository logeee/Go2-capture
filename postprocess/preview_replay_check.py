"""Offline receipt-time replay check. Never imports a robot SDK or uses network APIs."""
import argparse,bisect,hashlib,json,math,sys
from pathlib import Path
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from prepare_delivery import records,file_hashes

HTML=r'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>GO2 离线回放验证</title>
<style>*{box-sizing:border-box}body{margin:0;background:#101c25;color:#e8f1f2;font:16px system-ui;line-height:1.6}main{max-width:1220px;margin:auto;padding:22px}h1{font-size:25px;margin:0}p{margin:10px 0}.note{padding:10px 14px;background:#293538;color:#ffdb97;border-left:3px solid #e8bd70}.panels{display:grid;grid-template-columns:1fr 1fr;gap:16px}.card{background:#192d38;border-radius:12px;padding:14px}img,canvas{width:100%;height:350px;background:#08151d;object-fit:contain;display:block}button,select{font:inherit;padding:9px 16px;background:#9ae5c2;border:0;border-radius:7px;margin:5px 8px 5px 0;cursor:pointer}input[type=range]{width:100%}.small{font-size:13px;color:#a9c0c9}#qa{color:#9ae5c2}@media(max-width:760px){.panels{grid-template-columns:1fr}img,canvas{height:280px}}</style>
<main><h1>GO2 离线回放验证</h1><p id="summary"></p><p class="note">按同机接收时间近似回放，不是曝光/扫描同步。点云是查看器抽样预览，坐标与标定未独立核实；红点为记录位姿，未验证行走轨迹。本页只在电脑上运行，不连接机器狗。</p>
<div class="panels"><section class="card"><b>视频预览 · JPEG 原帧</b><img id="image" alt="录制视频帧"><p id="videoInfo" class="small"></p></section><section class="card"><b>点云预览与记录轨迹</b><canvas id="scene" width="640" height="380"></canvas><p class="small">拖动画面旋转视角；青色为XYZ点，红色为位姿。仅为显示再抽样，每帧最多1000点；完整预览点在PLY中。</p><p id="cloudInfo" class="small"></p></section></div>
<p><button id="play">播放</button><button id="reset">回到开头</button><select id="speed"><option value="1">1倍</option><option value="0.5">0.5倍</option><option value="2">2倍</option></select><span id="time"></span></p><input id="seek" type="range" min="0" step="0.01" value="0"><p id="poseInfo" class="small"></p><p id="qa" class="small"></p><p class="small">位姿为约1Hz状态快照。共同接收时钟只在相同boot_id内可比较，不能据此验收P95≤10ms。缺少原始IMU、完整通信点云、曝光时间和空间标定。</p></main>
<script>const D=DATA;const $=x=>document.getElementById(x);let t=0,timer=null,last=0,yaw=.6,elev=.85,cloudIndex=-1,poseIndex=-1,videoIndex=-1;const ctx=$('scene').getContext('2d');$('seek').max=D.duration;$('summary').textContent=`视频 ${D.video.length} 帧 · 点云 ${D.clouds.length} 帧 · 位姿 ${D.poses.length} 条 · ${D.duration.toFixed(2)} 秒`;
function latest(a,time){let lo=0,hi=a.length;while(lo<hi){let m=(lo+hi)>>1;if(a[m].t<=time)lo=m+1;else hi=m}return lo-1}
function projection(p){let x=p[0]-D.center[0],y=p[1]-D.center[1],z=p[2]-D.center[2],u=x*Math.cos(yaw)-y*Math.sin(yaw),v=x*Math.sin(yaw)+y*Math.cos(yaw);return [320+u*D.scale,190+(v*Math.sin(elev)-z*Math.cos(elev))*D.scale]}
function draw(){ctx.fillStyle='#08151d';ctx.fillRect(0,0,640,380);if(cloudIndex>=0){ctx.fillStyle='#69c9cf';for(const p of D.clouds[cloudIndex].xyz){const s=projection(p);ctx.fillRect(s[0],s[1],1.8,1.8)}}if(poseIndex>=0){ctx.strokeStyle='#f29e83';ctx.lineWidth=2;ctx.beginPath();for(let i=0;i<=poseIndex;i++){let p=projection(D.poses[i].xyz);i?ctx.lineTo(...p):ctx.moveTo(...p)}ctx.stroke();let p=projection(D.poses[poseIndex].xyz);ctx.fillStyle='#ff8c70';ctx.beginPath();ctx.arc(p[0],p[1],6,0,Math.PI*2);ctx.fill()}ctx.fillStyle='#91aeb9';ctx.font='13px system-ui';ctx.fillText('odom 标签 · 正交三维投影 · 未标定',12,365)}
function show(time){t=Math.max(0,Math.min(D.duration,time));videoIndex=latest(D.video,t);cloudIndex=latest(D.clouds,t);poseIndex=latest(D.poses,t);if(videoIndex>=0){let f=D.video[videoIndex];if($('image').getAttribute('src')!==f.file)$('image').src=f.file;$('videoInfo').textContent=`视频 ${videoIndex+1}/${D.video.length}，接收 t=${f.t.toFixed(3)}s`}if(cloudIndex>=0){let c=D.clouds[cloudIndex];$('cloudInfo').textContent=`点云 ${cloudIndex+1}/${D.clouds.length}，记录版本 ${c.seq}，完整预览 ${c.count} 点，接收 t=${c.t.toFixed(3)}s`}if(poseIndex>=0){let p=D.poses[poseIndex];$('poseInfo').textContent=`位姿 ${poseIndex+1}/${D.poses.length}，XYZ=[${p.xyz.map(x=>x.toFixed(4)).join(', ')}]，接收 t=${p.t.toFixed(3)}s（保持最近已收到的一条，不代表同步）`}$('seek').value=t;$('time').textContent=t.toFixed(2)+' / '+D.duration.toFixed(2)+' s';draw();window.__replayState={t,videoIndex,cloudIndex,poseIndex}}
function pause(){clearInterval(timer);timer=null;$('play').textContent='播放'}$('play').onclick=()=>{if(timer){pause();return}if(t>=D.duration)show(0);last=performance.now();$('play').textContent='暂停';timer=setInterval(()=>{let now=performance.now();show(t+(now-last)/1000*Number($('speed').value));last=now;if(t>=D.duration)pause()},40)};$('seek').oninput=()=>{pause();show(Number($('seek').value))};$('reset').onclick=()=>{pause();show(0)};let drag=null;$('scene').onpointerdown=e=>{drag=[e.clientX,e.clientY];$('scene').setPointerCapture(e.pointerId)};$('scene').onpointermove=e=>{if(!drag)return;yaw+=(e.clientX-drag[0])*.01;elev=Math.max(.1,Math.min(1.55,elev+(e.clientY-drag[1])*.01));drag=[e.clientX,e.clientY];draw()};$('scene').onpointerup=()=>drag=null;
const query=new URLSearchParams(location.search);show(Number(query.get('t')||0));if(query.get('qa')==='1'){const states=[];for(let x of [0,D.duration/2,D.duration]){show(x);states.push({...window.__replayState})}const finish=()=>{let ok=states[2].videoIndex===D.video.length-1&&states[2].cloudIndex===D.clouds.length-1&&states[2].poseIndex===D.poses.length-1&&$('image').naturalWidth>0;const result={passed:ok,states,imageWidth:$('image').naturalWidth,imageHeight:$('image').naturalHeight,cloudDrawn:cloudIndex>=0};$('qa').dataset.result=JSON.stringify(result);$('qa').textContent=ok?'浏览器检查通过：首/中/末时间定位及末帧图像解码':'浏览器检查未通过';document.title=ok?'REPLAY_QA_PASS':'REPLAY_QA_FAIL'};$('image').onload=finish;$('image').onerror=finish;setTimeout(finish,800)}
</script></html>'''

def build(folder):
    folder=Path(folder).resolve();source=folder/'source_records';before=file_hashes(source)
    manifest=json.loads((source/'manifest.json').read_text(encoding='utf-8'));quality=json.loads((source/'quality.json').read_text())
    exported={r['record_id']:r for r in map(json.loads,(folder/'frames/index.jsonl').read_text(encoding='utf-8').splitlines())}
    clouds=[];video=[];poses=[];mins=[];maxs=[];counts=[];times={};point_sequences=[]
    for row,body in records(source):
        ns=row['received_monotonic_ns'];kind=row['kind'];times.setdefault(kind,[]).append(ns)
        if kind=='video':video.append({'ns':ns,'file':exported[row['record_id']]['export_file']})
        elif kind=='points':
            xyz=np.frombuffer(body,dtype='<f4').reshape(-1,3);assert len(xyz)==row['point_count'] and np.isfinite(xyz).all()
            mins.append(xyz.min(axis=0));maxs.append(xyz.max(axis=0));counts.append(len(xyz));point_sequences.append(row['source_sequence'])
            take=np.linspace(0,len(xyz)-1,min(1000,len(xyz)),dtype=int)
            clouds.append({'ns':ns,'seq':row['source_sequence'],'count':len(xyz),'xyz':np.round(xyz[take],3).tolist()})
        elif kind=='status':
            p=json.loads(body)['lidar']['pose'];v=p['pose'];xyz=[v['position'][a] for a in 'xyz'];quat=[v['orientation'][a] for a in 'xyzw']
            assert all(math.isfinite(x) for x in xyz+quat)
            norm=math.sqrt(sum(x*x for x in quat));assert abs(norm-1)<.01
            stamp=p['header']['stamp'];assert isinstance(stamp['sec'],int) and 0<=stamp['nanosec']<10**9
            poses.append({'ns':ns,'xyz':xyz,'quaternion_xyzw':quat,'source_header':p['header'],'norm':norm})
    assert clouds and video and poses
    all_ns=[t for values in times.values() for t in values];zero=min(all_ns);duration=(max(all_ns)-zero)/1e9
    for items in (clouds,video,poses):
        for item in items:item['t']=(item.pop('ns')-zero)/1e9
    lower=np.min(mins,axis=0);upper=np.max(maxs,axis=0);center=(lower+upper)/2
    data={'clouds':clouds,'video':video,'poses':poses,'duration':duration,'center':center.tolist(),'scale':320/max(float(np.max(upper-lower)),.1)}
    page=HTML.replace('DATA',json.dumps(data,separators=(',',':'),allow_nan=False).replace('<','\\u003c'))
    (folder/'后处理回放.html').write_text(page,encoding='utf-8')
    pose_xyz=np.asarray([p['xyz'] for p in poses]);report={'scope':'Offline decode and receipt-time replay of saved preview data only; no device access',
        'records':{k:len(v) for k,v in times.items()},'payload_sha256_records_verified':len(all_ns),'all_point_coordinates_finite':True,
        'point_count_range':[min(counts),max(counts)],'point_xyz_min':lower.tolist(),'point_xyz_max':upper.tolist(),
        'point_sequences_strictly_increasing':all(b>a for a,b in zip(point_sequences,point_sequences[1:])),
        'point_sequence_gaps':sum(max(0,b-a-1) for a,b in zip(point_sequences,point_sequences[1:])),
        'monotonic_receive_times_per_stream':{k:all(b>=a for a,b in zip(v,v[1:])) for k,v in times.items()},
        'duration_seconds':duration,'boot_id':manifest['boot_id'],'wall_clock_trusted':False,
        'pose_quaternion_norm_range':[min(p['norm'] for p in poses),max(p['norm'] for p in poses)],
        'pose_xyz_extent':(pose_xyz.max(axis=0)-pose_xyz.min(axis=0)).tolist(),'walking_trajectory_verified':False,
        'point_frame_label':'odom, assigned by viewer; physical transform unverified','pose_frame_labels':sorted({p['source_header']['frame_id'] for p in poses}),
        'page_display_only_point_limit':1000,'exported_preview_ply_has_all_recorded_points':True,'source_capture_time_available':False,
        'sensor_synchronization_p95_ms':None,'physical_registration_verified':False,'raw_imu_available':False,
        'source_files_unchanged':file_hashes(source)==before,'source_file_sha256':before,'quality_sequence_gaps':{k:v['sequence_gaps'] for k,v in quality['streams'].items()}}
    assert report['source_files_unchanged'];(folder/'replay-check.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k!='source_file_sha256'},ensure_ascii=False,indent=2));return report
if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('folder');build(parser.parse_args().folder)
