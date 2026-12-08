"""Expose saved state envelopes as JSONL without fusing clocks or changing fields."""
import hashlib,json,pathlib,sys
TOPICS=frozenset(('rt/lf/lowstate','rt/lf/sportmodestate','rt/utlidar/robot_pose','rt/utlidar/lidar_state'))
def shape(value,depth=0):
    if isinstance(value,dict):return {k:shape(v,depth+1) for k,v in value.items()} if depth<3 else list(value)
    if isinstance(value,list):return {'length':len(value),'element':shape(value[0],depth+1) if value else None}
    return type(value).__name__
def export_states(session):
    session=pathlib.Path(session);dest=session/'telemetry.jsonl';meta=session/'telemetry-fields.json'
    if dest.exists() or meta.exists():raise ValueError('State export already exists; preserving it')
    temporary=session/'telemetry.jsonl.tmp';counts={};fields={};samples={}
    with temporary.open('x',encoding='utf-8') as output:
        for index in sorted((session/'communication').glob('segment-*.jsonl')):
            with index.with_suffix('.bin').open('rb') as data:
                for line in index.read_text(encoding='utf-8').splitlines():
                    row=json.loads(line);topic=row.get('topic')
                    if topic not in TOPICS or row.get('framing')!='json_text':continue
                    data.seek(row['offset']);body=data.read(row['length'])
                    if len(body)!=row['length'] or hashlib.sha256(body).hexdigest()!=row['payload_sha256']:raise ValueError('State source payload mismatch')
                    envelope=json.loads(body)
                    if envelope.get('type')!='msg':continue
                    record={'topic':topic,'envelope':envelope,'received_monotonic_ns':row['received_monotonic_ns'],
                        'received_wall_ns_untrusted':row.get('received_wall_ns'),'stream_id':row.get('stream_id'),
                        'original_record':{'index':str(index.relative_to(session)),'record_id':row['record_id'],'offset':row['offset'],'length':row['length'],'payload_sha256':row['payload_sha256']}}
                    output.write(json.dumps(record,ensure_ascii=False,separators=(',',':'))+'\n');counts[topic]=counts.get(topic,0)+1
                    if topic not in fields:
                        value=envelope.get('data');fields[topic]=shape(value)
                        if topic.startswith('rt/lf/') and isinstance(value,dict):
                            samples[topic]={k:(v[:1] if isinstance(v,list) and len(v)>8 else v) for k,v in value.items()}
    temporary.replace(dest)
    report={'schema':'go2-state-jsonl-v1','counts':counts,'fields_as_reported':fields,
        'source':'Existing WebRTC received state messages; original bytes retained in communication/',
        'semantics':'No units conversion, clock alignment, interpolation or trajectory processing; sensor meanings as reported',
        'raw_high_rate_imu_verified':False,'synchronization_p95_ms':None}
    meta.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    return report,samples
if __name__=='__main__':
    report,samples=export_states(pathlib.Path(sys.argv[1]));print(json.dumps({'report':report,'first_low_frequency_samples':samples},ensure_ascii=True))
