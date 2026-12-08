"""Postprocessing data export only. No viewer, simulation, SDK or network calls."""
import argparse,bisect,csv,hashlib,io,json,math,shutil,struct,sys,tarfile,zipfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from prepare_delivery import records,file_hashes

def header(row,body):
    if row['framing']=='json_text':return json.loads(body)
    if row['framing']=='sdk_normal':start=4;size=int.from_bytes(body[:2],'little')
    elif row['framing']=='sdk_extended_lidar':start=12;size=int.from_bytes(body[4:8],'little')
    else:raise ValueError('Unknown message framing')
    return json.loads(body[start:start+size])

def finite_vector(values):return all(isinstance(v,(float,int)) and not isinstance(v,bool) and math.isfinite(v) for v in values)
def save_json(path,value):path.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
def save_lines(path,items):path.write_text(''.join(json.dumps(v,ensure_ascii=False)+'\n' for v in items),encoding='utf-8')
def ply(path,xyz,comment='decoded communication mesh vertices; not raw laser returns'):
    with path.open('xb') as file:
        file.write(('ply\nformat binary_little_endian 1.0\ncomment %s\nelement vertex %d\nproperty float x\nproperty float y\nproperty float z\nend_header\n'%(comment,len(xyz))).encode())
        file.write(xyz.astype('<f4').tobytes())

def export(source,output,examples_archive=None):
    source=Path(source).resolve();output=Path(output).resolve()
    if (source/'source_records').is_dir():source=source/'source_records'
    if output.exists() or output.with_suffix('.zip').exists() or source in output.parents:raise ValueError('Choose a new output outside the input')
    original_hashes=file_hashes(source)
    clock=json.loads((source/'capture.json').read_text()).get('clock',{}) if (source/'capture.json').exists() else json.loads((source/'manifest.json').read_text())
    clouds=[];poses=[];invalid_poses=0;wire_by_id={}
    output.mkdir(parents=True);(output/'cloud_data').mkdir()
    for row,body in records(source):
        kind=row['kind'];data=None;frame_origin=None
        if kind=='webrtc_message':
            packet=header(row,body);topic=packet.get('topic');data=packet.get('data',{})
            if topic in ('rt/utlidar/voxel_map_compressed','rt/utlidar/voxel_map'):
                name='cloud_data/%08d.bin'%row['record_id'];(output/name).write_bytes(body);wire_by_id[row['record_id']]=(row,body,data)
                clouds.append({'record_id':row['record_id'],'file':name,'data_level':'retained post-DTLS compressed communication message',
                    'sha256':hashlib.sha256(body).hexdigest(),'received_monotonic_ns':row['received_monotonic_ns'],
                    'frame_id':data.get('frame_id'),'source_metadata':data,'frame_label_origin':'source message'})
            if topic!='rt/utlidar/robot_pose':continue
            frame_origin='source message'
        elif kind=='points':
            import numpy as np
            xyz=np.frombuffer(body,dtype='<f4').reshape(-1,3);name='cloud_data/%08d.ply'%row['record_id'];ply(output/name,xyz,'sampled viewer XYZ preview; not raw laser returns')
            clouds.append({'record_id':row['record_id'],'file':name,'data_level':'sampled viewer XYZ preview',
                'received_monotonic_ns':row['received_monotonic_ns'],'frame_id':row.get('frame_id'),
                'frame_label_origin':'viewer label; physical transform unverified','source_metadata':row})
            continue
        elif kind=='status':
            data=json.loads(body).get('lidar',{}).get('pose',{});frame_origin='pose embedded in HTTP status; lower-rate snapshot'
        else:continue
        if not isinstance(data,dict):invalid_poses+=1;continue
        pose=data.get('pose',{});position=pose.get('position',{});orientation=pose.get('orientation',{})
        position_values=[position.get(k) for k in ('x','y','z')];quaternion=[orientation.get(k) for k in ('x','y','z','w')]
        if not finite_vector(position_values+quaternion):invalid_poses+=1;continue
        poses.append({'record_id':row['record_id'],'received_monotonic_ns':row['received_monotonic_ns'],
            'frame_id':data.get('header',{}).get('frame_id'),'source_header':data.get('header',{}),
            'position_xyz':position_values,'quaternion_xyzw':quaternion,'quaternion_norm':math.sqrt(sum(x*x for x in quaternion)),
            'tracked_body_frame':None,'source_units_independently_verified':False,'data_origin':frame_origin})
    all_times=[r['received_monotonic_ns'] for r in clouds+poses];zero=min(all_times) if all_times else None
    for row in clouds+poses:row['receive_t_seconds']=(row['received_monotonic_ns']-zero)/1e9
    poses.sort(key=lambda r:r['received_monotonic_ns']);clouds.sort(key=lambda r:r['received_monotonic_ns'])
    stamps=[r['received_monotonic_ns'] for r in poses];associations=[];pose_lookup={}
    for cloud in clouds:
        if not poses:break
        i=bisect.bisect_left(stamps,cloud['received_monotonic_ns']);choices={max(0,i-1),min(len(poses)-1,i)}
        nearest=min(choices,key=lambda k:abs(stamps[k]-cloud['received_monotonic_ns']));pose_lookup[cloud['record_id']]=poses[nearest]
        associations.append({'cloud_record_id':cloud['record_id'],'pose_record_id':poses[nearest]['record_id'],
            'pose_minus_cloud_receive_ms':(stamps[nearest]-cloud['received_monotonic_ns'])/1e6,
            'rule':'nearest same-host receive time; NOT sensor-time synchronization','association_physically_verified':False})
    save_lines(output/'cloud_index.jsonl',clouds);save_lines(output/'trajectory.jsonl',poses);save_lines(output/'receive_associations.jsonl',associations)
    with (output/'trajectory.csv').open('w',newline='',encoding='utf-8') as file:
        writer=csv.writer(file);writer.writerow(['record_id','receive_t_seconds','frame_id','x','y','z','qx','qy','qz','qw','source_sec','source_nanosec'])
        for row in poses:
            stamp=row['source_header'].get('stamp',{});writer.writerow([row['record_id'],row['receive_t_seconds'],row['frame_id'],*row['position_xyz'],*row['quaternion_xyzw'],stamp.get('sec'),stamp.get('nanosec')])
    geometry=[]
    if examples_archive:
        import numpy as np
        (output/'decoded_examples').mkdir()
        analysis_path=Path(examples_archive).parent/'real-data-analysis.json';analysis=json.loads(analysis_path.read_text())
        with tarfile.open(examples_archive) as archive:
            for number,sample in enumerate(analysis['decoded_communication_mesh_samples']):
                record_id=sample['record_id'];row,body,metadata=wire_by_id[record_id]
                assert archive.extractfile('maintenance/wire-sample-%02d.bin'%number).read()==body
                with np.load(io.BytesIO(archive.extractfile('maintenance/decoded-sample-%02d.npz'%number).read()),allow_pickle=False) as arrays:
                    positions=arrays['positions'].reshape(-1,3);xyz=arrays['xyz_full'];expected=positions.astype(np.float32)*float(metadata['resolution'])+np.asarray(metadata['origin'],dtype=np.float32)
                    assert np.isfinite(xyz).all() and np.allclose(xyz,expected,atol=1e-6)
                    name='decoded_examples/%08d.ply'%record_id;ply(output/name,xyz)
                    nearest=pose_lookup[record_id];inside=bool(np.all(np.asarray(nearest['position_xyz'])>=xyz.min(axis=0)) and np.all(np.asarray(nearest['position_xyz'])<=xyz.max(axis=0)))
                    geometry.append({'record_id':record_id,'file':name,'mesh_vertices':len(xyz),'xyz_min':xyz.min(axis=0).tolist(),'xyz_max':xyz.max(axis=0).tolist(),
                        'wire_bytes_identical_to_saved_record':True,'xyz_matches_positions_resolution_origin':True,
                        'nearest_receive_pose_inside_xyz_bounds':inside,'physical_registration_verified':False})
    offsets=sorted(abs(r['pose_minus_cloud_receive_ms']) for r in associations)
    cloud_frames=sorted({str(r['frame_id']) for r in clouds});pose_frames=sorted({str(r['frame_id']) for r in poses})
    source_stamps={str(c['source_metadata'].get('stamp')) for c in clouds if c['data_level'].startswith('retained')}
    calibration={'source_frame_labels':{'clouds':cloud_frames,'poses':pose_frames},'lidar_to_body':None,'camera_to_lidar':None,'camera_intrinsics':None,
        'world_frame_transform':None,'tracked_body_frame':None,'clock_offset_model':None,'physical_units_and_transforms_verified':False}
    save_json(output/'calibration_missing.json',calibration)
    report={'schema':'go2-postprocess-replay-input-v1','cloud_frames':len(clouds),'pose_frames':len(poses),'invalid_pose_records':invalid_poses,
        'common_receive_zero_ns':zero,'host_boot_id':clock.get('boot_id'),'clock_scope':'same recorder-host monotonic receive clock within one boot only',
        'cloud_receive_span_seconds':clouds[-1]['receive_t_seconds']-clouds[0]['receive_t_seconds'] if len(clouds)>1 else None,
        'pose_receive_span_seconds':poses[-1]['receive_t_seconds']-poses[0]['receive_t_seconds'] if len(poses)>1 else None,
        'cloud_source_stamp_distinct':len(source_stamps),'source_stamp_suitable_for_cloud_playback':len(source_stamps)>1,
        'cloud_frame_labels':cloud_frames,'pose_frame_labels':pose_frames,'declared_frame_labels_match':bool(clouds and poses and cloud_frames==pose_frames),
        'quaternion_norm_range':[min(p['quaternion_norm'] for p in poses),max(p['quaternion_norm'] for p in poses)] if poses else None,
        'nearest_receive_pose_abs_offset_ms_p95':offsets[min(len(offsets)-1,math.ceil(len(offsets)*.95)-1)] if offsets else None,
        'receive_offset_is_not_sensor_sync_error':True,'decoded_real_geometry_examples':geometry,
        'pointcloud_playback_inputs_present':bool(clouds and poses),'physical_space_registration_verified':False,
        'sensor_synchronization_p95_ms':None,'contract_accepted':False,'calibration_complete':False,
        'source_files_unchanged':file_hashes(source)==original_hashes,'source_file_sha256':original_hashes,
        'scope':'postprocessing export and numeric validation only; no playback UI, robot, simulator or live acquisition'}
    assert report['source_files_unchanged'];save_json(output/'validation.json',report)
    (output/'README.txt').write_text('后处理端点云/轨迹回放输入\ncloud_index.jsonl与trajectory.csv/jsonl共享接收时间零点，可按同机接收顺序粗略回看。receive_associations仅按接收时间最近邻，不能证明曝光/激光/位姿同步。\ncloud_data中bin是完整保留的压缩体素通信消息，不是原始激光回波；需用匹配SDK离线解码。若有PLY，则其数据层级见索引。decoded_examples仅3个真实解码几何样例，不能当作全部连续点云已转换。\ncalibration_missing.json的空值表示缺失，不能假设为单位变换。odom标签一致、点坐标公式和数值范围通过，不代表实地标定或轨迹精度已验证。\n本工具不含机载回放或自由行走仿真。当前采集如cloud_frames=0，不能用于现场点云回放。\n',encoding='utf-8')
    save_json(output/'files_sha256.json',file_hashes(output))
    with zipfile.ZipFile(output.with_suffix('.zip'),'x',compression=zipfile.ZIP_STORED) as bundle:
        for path in output.rglob('*'):
            if path.is_file():bundle.write(path,arcname=output.name+'/'+path.relative_to(output).as_posix())
    return report

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('source');parser.add_argument('output');parser.add_argument('--examples-from-archive');args=parser.parse_args()
    print(json.dumps(export(args.source,args.output,args.examples_from_archive),ensure_ascii=False,indent=2))
