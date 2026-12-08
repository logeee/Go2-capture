"""Offline integrity and receipt-quality checks; never a synchronization test."""
import json
import hashlib
import math
from pathlib import Path

def percentile(values, fraction):
    if not values: return None
    values=sorted(values); return values[min(len(values)-1,math.ceil(len(values)*fraction)-1)]

def assess_session(path):
    path=Path(path); streams={}; errors=[]; total=0
    manifest={}
    if (path/'manifest.json').is_file():
        try:manifest=json.loads((path/'manifest.json').read_text(encoding='utf-8'))
        except (ValueError,OSError) as exc:errors.append('Invalid manifest: '+str(exc))
    for index in sorted(path.glob('segment-*.jsonl')):
        size=index.with_suffix('.bin').stat().st_size; expected=0
        payload=index.with_suffix('.bin').open('rb')
        for line_number,line in enumerate(index.read_text(encoding='utf-8').splitlines(),1):
            try:
                row=json.loads(line); kind=row['kind']; offset=int(row['offset']);length=int(row['length'])
                if offset!=expected or length<0 or offset+length>size: raise ValueError('payload offset/length mismatch')
                expected=offset+length;total+=1
                d=streams.setdefault(kind,{'count':0,'bytes':0,'sequence_gaps':0,'sequence_resets':0,
                    'payload_checksums_verified':0,'legacy_records_without_checksum':0,
                    'duplicate_sequences':0,'missing_source_capture_timestamps':0,'receipt_clock_reversals':0,
                    '_times':[],'_walls':[],'_durations':[],'_previous':None})
                d['count']+=1;d['bytes']+=length
                if row.get('payload_sha256'):
                    payload.seek(offset);digest=hashlib.sha256();remaining=length
                    while remaining:
                        chunk=payload.read(min(remaining,1024*1024))
                        if not chunk:raise ValueError('Truncated payload')
                        digest.update(chunk);remaining-=len(chunk)
                    if digest.hexdigest()!=row['payload_sha256']:raise ValueError('Payload checksum mismatch')
                    d['payload_checksums_verified']+=1
                else:d['legacy_records_without_checksum']+=1
                stamp=int(row['received_monotonic_ns']);d['_times'].append(stamp)
                if row.get('received_wall_ns') is not None:d['_walls'].append(int(row['received_wall_ns']))
                sequence=row.get('source_sequence');previous=d['_previous']
                if sequence is not None and previous is not None:
                    d['sequence_gaps']+=max(0,sequence-previous-1)
                    d['sequence_resets']+=int(sequence<previous)
                    d['duplicate_sequences']+=int(sequence==previous)
                if sequence is not None:d['_previous']=sequence
                d['missing_source_capture_timestamps']+=int(row.get('source_capture_timestamp') is None)
                start=row.get('request_start_monotonic_ns',row.get('part_headers_received_monotonic_ns'))
                end=row.get('body_end_monotonic_ns')
                if start is not None and end is not None:d['_durations'].append((end-start)/1e6)
            except (ValueError,KeyError,TypeError) as exc:
                errors.append('%s:%d: %s'%(index.name,line_number,exc))
        if expected!=size:errors.append(index.name+': unindexed payload bytes')
        payload.close()
    for kind in ('video','points','status'):
        if manifest.get(kind) is not None and manifest[kind]!=streams.get(kind,{}).get('count',0):
            errors.append('Manifest record count mismatch: '+kind)
    legacy=sum(d['legacy_records_without_checksum'] for d in streams.values())
    for d in streams.values():
        times=d.pop('_times');walls=d.pop('_walls');durations=d.pop('_durations');d.pop('_previous')
        d['wall_clock_regressions']=sum(b<a for a,b in zip(walls,walls[1:]))
        intervals=[(b-a)/1e6 for a,b in zip(times,times[1:])]
        d['receipt_clock_reversals']=sum(x<0 for x in intervals)
        d['receipt_interval_ms_p50']=percentile(intervals,.5);d['receipt_interval_ms_p95']=percentile(intervals,.95)
        d['read_duration_ms_p95']=percentile(durations,.95)
        d['observed_receipt_hz']=(len(times)-1)*1e9/(times[-1]-times[0]) if len(times)>1 and times[-1]>times[0] else None
    missing=[kind for kind in ('video','points','status') if kind not in streams]
    report={'schema':'go2-preview-quality-v1','records':total,'integrity_ok':not errors,
        'payload_integrity_verified':total>0 and not errors and legacy==0,
        'legacy_records_without_checksum':legacy,
        'session_id':manifest.get('id'),'task':manifest.get('task',{}),
        'recording_mode':manifest.get('recording_mode','preview_only'),
        'session_ended_cleanly':manifest.get('state')=='stopped',
        'session_error_count':manifest.get('errors'),
        'contract_requirements_met':False,
        'unmet_requirements':['Raw lidar data not recorded','High-rate raw IMU stream not verified',
            'Video source capture time not available','P95 synchronization error not measured'],
        'wall_clock_trusted':manifest.get('wall_clock_trusted',False),
        'clock_scope':{'host':manifest.get('host'),'boot_id':manifest.get('boot_id'),
            'monotonic_comparison_rule':'Compare host monotonic times only within the same boot ID',
            'cross_boot_time_alignment_verified':False},
        'missing_streams':missing,
        'quality_flags':(['MISSING_STREAMS'] if missing else [])+
            (['WALL_CLOCK_REGRESSION'] if any(d['wall_clock_regressions'] for d in streams.values()) else [])+
            (['LEGACY_RECORDS_WITHOUT_CHECKSUM'] if legacy else [])+
            (['SEQUENCE_GAPS'] if any(d['sequence_gaps'] for d in streams.values()) else [])+
            (['SEQUENCE_RESETS'] if any(d['sequence_resets'] for d in streams.values()) else [])+
            ['PREVIEW_ONLY','SOURCE_CAPTURE_TIMES_UNAVAILABLE','SYNCHRONIZATION_NOT_VERIFIED'],
        'integrity_errors':errors,'streams':streams,'synchronization_p95_ms':None,
        'synchronization_status':'NOT_MEASURED',
        'notes':['Receipt intervals and read durations are NOT cross-modal synchronization errors',
                 'Sequence gaps count only observed gaps between received records',
                 'Top-level data are preview; communication data may include low-frequency reported IMU/joints, not verified raw lidar/high-rate IMU or exposure timestamps']}
    if manifest.get('recording_mode')=='communication_plus_preview':
        checked=0;topics={};faults=[];timing={};folder=path/'communication'
        try:
            for index in sorted(folder.glob('segment-*.jsonl')):
                with index.with_suffix('.bin').open('rb') as payload:
                    for line in index.read_text().splitlines():
                        row=json.loads(line);payload.seek(row['offset']);body=payload.read(row['length'])
                        if len(body)!=row['length'] or hashlib.sha256(body).hexdigest()!=row['payload_sha256']:raise ValueError('Communication payload mismatch')
                        checked+=1;topic=row.get('topic',row['kind']);topics[topic]=topics.get(topic,0)+1
                        d=timing.setdefault(topic,{'receipt_count':0,'missing_receipt_times':0,'receipt_clock_reversals':0,'max_receipt_gap_ms':None,'first_receipt_monotonic_ns':None,'last_receipt_monotonic_ns':None,'video_media_time_records':0,'video_missing_media_time_records':0})
                        stamp=row.get('received_monotonic_ns',row.get('frame_received_monotonic_ns'))
                        if stamp is None:d['missing_receipt_times']+=1
                        else:
                            previous=d['last_receipt_monotonic_ns']
                            if previous is not None:
                                gap=(stamp-previous)/1e6
                                d['receipt_clock_reversals']+=int(gap<0)
                                d['max_receipt_gap_ms']=max(d['max_receipt_gap_ms'] or 0,gap)
                            if d['first_receipt_monotonic_ns'] is None:d['first_receipt_monotonic_ns']=stamp
                            d['last_receipt_monotonic_ns']=stamp;d['receipt_count']+=1
                        if topic=='video_jpeg_with_media_time':
                            d['video_media_time_records' if row.get('media_pts') is not None and row.get('time_base_den',0) else 'video_missing_media_time_records']+=1
            capture=json.loads((folder/'capture.json').read_text())
            if capture.get('sink_failed') or capture.get('counts',{}).get('queue_full',0):faults.append('Communication writer failed or dropped queued messages')
            if not checked:faults.append('Communication records missing')
        except (OSError,ValueError,KeyError) as exc:faults.append(str(exc))
        required_missing=[t for t in ('rt/utlidar/voxel_map_compressed','video_jpeg_with_media_time') if not topics.get(t)]
        report['communication']={'payload_hashes_verified':checked,'topics':topics,'errors':faults,'integrity_ok':not faults,
            'receipt_timing_by_topic':timing,'required_streams_missing':required_missing,
            'timing_scope':'Receiver monotonic delivery gaps only; NOT exposure times or cross-modal synchronization errors'}
        if required_missing:report['quality_flags'].append('COMMUNICATION_REQUIRED_STREAMS_MISSING')
        if manifest.get('stop_reason')=='required_stream_stalled':report['quality_flags'].append('REQUIRED_STREAM_STALLED')
        report['integrity_ok']=report['integrity_ok'] and not faults
        report['quality_flags']=[f for f in report['quality_flags'] if f!='PREVIEW_ONLY']+['COMMUNICATION_NOT_RAW_LASER_RETURNS']
    return report

if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('session');a=p.parse_args()
    print(json.dumps(assess_session(a.session),ensure_ascii=False,indent=2))
