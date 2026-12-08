"""Package an unpacked stopped session locally. No device/network access."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import shutil
import zipfile
from video_export import write_avi,make_pseudocolor

def sha(path):
    digest=hashlib.sha256()
    with Path(path).open('rb') as file:
        for block in iter(lambda:file.read(1024**2),b''):digest.update(block)
    return digest.hexdigest()

def file_hashes(root):
    result={}
    for path in sorted(Path(root).rglob('*')):
        if path.is_symlink():raise ValueError('Symlinks are not allowed in a delivery source')
        if path.is_file():result[path.relative_to(root).as_posix()]=sha(path)
    return result

def records(root):
    for index in sorted(Path(root).glob('segment-*.jsonl')):
        with index.with_suffix('.bin').open('rb') as file:
            for line in index.read_text(encoding='utf-8').splitlines():
                row=json.loads(line);offset=int(row['offset']);length=int(row['length'])
                if offset<0 or not 0<length<=8*1024**2:raise ValueError('Invalid record bounds')
                file.seek(offset);body=file.read(length)
                if len(body)!=length:raise ValueError('Incomplete payload')
                if not row.get('payload_sha256') or hashlib.sha256(body).hexdigest()!=row['payload_sha256']:
                    raise ValueError('Payload SHA256 missing or mismatched')
                yield dict(row,source_index=index.name),body

def viewer(output,files,pseudo,fps):
    paths=[p.relative_to(output).as_posix() for p in files]
    page='''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>采集回看</title>
<style>body{font:17px system-ui;background:#142029;color:#f3f5f4;max-width:1000px;margin:24px auto;padding:16px}img{width:100%;background:black}button,select,input{font:inherit;padding:9px;margin:6px}p{line-height:1.6}.notice{color:#ffdb84}input{width:70%}</style>
<h1>采集回看</h1><p class="notice">原视频也是相机预览。模拟伪彩仅由可见光灰度映射生成，非热红外，不可测温，不代表真实热分布。</p>
<select id="mode"><option value="original">原视频预览</option>OPTION</select><button id="play">播放</button><span id="position"></span><img id="frame" alt="采集帧"><input id="seek" type="range" min="0" max="MAX" value="0"><p>这是离线逐帧回看；播放速度不代表已验证的曝光时序或多模态同步。完整记录、帧索引和说明均保留在本包。</p>
<script>const files=FILES,fps=FPS;let i=0,timer=null;const $=id=>document.getElementById(id);function show(){let p=files[i];if($('mode').value==='pseudo')p=p.replace('frames/video/','derived/pseudocolor_frames/');$('frame').src=p;$('position').textContent=(i+1)+' / '+files.length;$('seek').value=i}function pause(){clearInterval(timer);timer=null;$('play').textContent='播放'}$('play').onclick=()=>{if(timer)return pause();$('play').textContent='暂停';timer=setInterval(()=>{if(i===files.length-1){pause();return}i++;show()},1000/fps)};$('seek').oninput=()=>{pause();i=Number($('seek').value);show()};$('mode').onchange=show;show();</script></html>'''
    page=page.replace('OPTION','<option value="pseudo">模拟伪彩（非热红外）</option>' if pseudo else '').replace('MAX',str(len(files)-1)).replace('FILES',json.dumps(paths)).replace('FPS',str(fps))
    (output/'回看.html').write_text(page,encoding='utf-8')

def prepare(source,output,pseudocolor=False,fps=None):
    source=Path(source).resolve();output=Path(output).resolve()
    if not source.is_dir() or not list(source.glob('segment-*.jsonl')):raise ValueError('Choose an unpacked session with segment indexes')
    if output==source or source in output.parents:raise ValueError('Output must be outside the source folder')
    if output.exists() or output.with_suffix('.zip').exists():raise ValueError('Output already exists; choose a new name')
    if pseudocolor:
        try:import PIL
        except ImportError:raise ValueError('Pillow is needed only for --pseudocolor; no files were changed')
    before=file_hashes(source)
    manifest_path=source/'manifest.json'
    manifest=json.loads(manifest_path.read_text(encoding='utf-8-sig')) if manifest_path.is_file() else {}
    if manifest.get('state')=='recording':raise ValueError('Stop the session before export')
    capture=source/'capture.json'
    if capture.is_file() and json.loads(capture.read_text()).get('state')=='open':raise ValueError('Close communication capture before export')
    output.mkdir(parents=True);shutil.copytree(source,output/'source_records')
    if file_hashes(output/'source_records')!=before:raise ValueError('Source copy verification failed')
    frames=output/'frames';counts=Counter();topics=Counter();video=[];times=[]
    try:
        frames.mkdir()
        with (frames/'index.jsonl').open('x',encoding='utf-8') as index:
            for number,(row,body) in enumerate(records(source)):
                kind=row['kind'];counts[kind]+=1;name='%08d'%number
                if kind in ('video','video_jpeg_with_media_time'):
                    folder=frames/'video';suffix='.jpg';times.append(row.get('received_monotonic_ns',row.get('frame_received_monotonic_ns')))
                elif kind=='points':
                    folder=frames/'point_preview';suffix='.ply'
                    if len(body)%12:raise ValueError('Invalid point preview payload')
                    body=('ply\nformat binary_little_endian 1.0\ncomment sampled voxel preview; not raw laser returns\nelement vertex %d\nproperty float x\nproperty float y\nproperty float z\nend_header\n'%(len(body)//12)).encode()+body
                elif kind=='status':folder=frames/'status';suffix='.json'
                elif kind=='webrtc_message':folder=frames/'communication_messages';suffix='.bin';topics[row.get('topic','unknown')]+=1
                else:raise ValueError('Unsupported record kind: '+kind)
                folder.mkdir(exist_ok=True);path=folder/(name+suffix);path.write_bytes(body)
                if kind in ('video','video_jpeg_with_media_time'):video.append(path)
                index.write(json.dumps(dict(row,export_file=path.relative_to(output).as_posix()),ensure_ascii=False)+'\n')
        valid_times=[t for t in times if isinstance(t,int)]
        span=(valid_times[-1]-valid_times[0])/1e9 if len(valid_times)>1 else 0
        rate=float(fps) if fps is not None else min(60,max(1,(len(valid_times)-1)/span)) if span>0 else 15
        videos={}
        if video:
            videos['original_preview']=write_avi(video,output/'original_preview.avi',rate)
            if pseudocolor:
                derived=output/'derived/pseudocolor_frames';derived.mkdir(parents=True);colored=[]
                for path in video:
                    target=derived/path.name;make_pseudocolor(path,target);colored.append(target)
                videos['simulated_pseudocolor']=write_avi(colored,output/'derived/SIMULATED_pseudocolor_NOT_THERMAL.avi',rate)
                videos['simulated_pseudocolor'].update(simulated=True,thermal_sensor=False,temperature_measurement=False,
                    transformation='visible-light grayscale -> fixed Jet-like LUT -> permanent simulation watermark -> JPEG',jpeg_payloads_reencoded=True)
            viewer(output,video,pseudocolor,round(rate,3))
        report={'schema':'go2-offline-delivery-v1','source_session':source.name,'task':dict(manifest.get('task',{}),name=manifest.get('label','')),
            'records':dict(counts),'communication_topics':dict(topics),'payload_checksums_verified':sum(counts.values()),'videos':videos,
            'source_file_sha256':before,'source_files_unchanged':file_hashes(source)==before,
            'pseudocolor_requested':pseudocolor,'raw_imu_verified':False,'synchronization_p95_ms':None,
            'contract_accepted':False,'playback_rate_source':'operator specified' if fps is not None else 'first-to-last host receive span estimate; not sensor capture rate'}
        if not report['source_files_unchanged']:raise ValueError('Input changed during processing')
        (output/'delivery.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        (output/'先读我.txt').write_text('GO2 离线数据交付\n\n双击“回看.html”查看视频逐帧播放；无需网络。AVI是MJPEG视频，无音轨，需支持该格式的播放器。\nsource_records/ 是未改动的输入记录副本；frames/ 有JPEG、预览PLY或完整保留的通信消息和索引。完整通信消息不是激光原始回波，不自动解码为PLY。\noriginal_preview.avi只封装原JPEG字节，不重编码；原JPEG逐帧保留。播放速率按接收间隔估计，仅用于回看。\nderived/若存在，是可见光灰度映射的模拟伪彩，不是热红外、不可测温、不能代表真实热分布。模拟字样已写入每一帧。\n原始IMU未验证，源曝光时间与跨模态同步未验证，不能据此进行合同同步验收。\n校验见delivery.json与SHA256SUMS.txt，任务信息见delivery.json。\n',encoding='utf-8')
        checks=file_hashes(output)
        (output/'SHA256SUMS.txt').write_text(''.join(v+'  '+k+'\n' for k,v in checks.items()),encoding='utf-8')
        archive=output.with_suffix('.zip')
        # TAR helper entries may carry mtime=0; ZIP represents these as 1980.
        with zipfile.ZipFile(archive,'x',compression=zipfile.ZIP_STORED,strict_timestamps=False) as bundle:
            for path in sorted(output.rglob('*')):
                if path.is_file():bundle.write(path,arcname=output.name+'/'+path.relative_to(output).as_posix())
        return dict(report,zip_file=str(archive),zip_sha256=sha(archive))
    except Exception as error:
        (output/'EXPORT_FAILED.txt').write_text(str(error),encoding='utf-8');raise

if __name__=='__main__':
    parser=argparse.ArgumentParser(description='Offline export; does not connect to GO2')
    parser.add_argument('session');parser.add_argument('output');parser.add_argument('--pseudocolor',action='store_true');parser.add_argument('--fps',type=float)
    args=parser.parse_args()
    print(json.dumps(prepare(args.session,args.output,args.pseudocolor,args.fps),ensure_ascii=False,indent=2))
