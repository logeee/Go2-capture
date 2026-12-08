"""Optional, bounded mirror; no SDK imports, network, subscriptions or motion APIs.

Only explicit enablement creates a writer. Queue limits account for payload plus
encoded metadata; one in-flight item and Python object overhead are additional.
Callbacks never wait for queue space and never perform disk I/O. This is not a
hard-real-time guarantee: Python scheduling and short internal mutexes remain.
"""
import atexit
from collections import Counter, deque
import hashlib
import json
import os
from pathlib import Path
import struct
import threading
import time
import uuid

ALLOWED_TOPICS=frozenset(('rt/utlidar/voxel_map','rt/utlidar/voxel_map_compressed',
    'rt/utlidar/lidar_state','rt/utlidar/robot_pose','rt/lf/lowstate','rt/lf/sportmodestate','rt/lowstate','rt/utlidar/imu'))

class MessageError(ValueError):
    def __init__(self,code,protocol_type=None):
        super().__init__(code);self.code=code;self.protocol_type=protocol_type

def safe_protocol_type(value):
    allowed={'heartbeat','validation','rtc_inner_req','inner_req','msg','req','res','err','errors'}
    return value if isinstance(value,str) and value in allowed else 'other_or_unknown'

def parse_json(data):
    try:return json.loads(data)
    except (json.JSONDecodeError,UnicodeDecodeError):raise MessageError('invalid_json_or_encoding')

def describe_message(message, max_bytes=2*1024*1024):
    if not isinstance(message,(str,bytes,bytearray,memoryview)):
        raise MessageError('unsupported_input_type')
    if len(message)>max_bytes:raise MessageError('message_size_limit')
    body=message.encode('utf-8') if isinstance(message,str) else bytes(message)
    if len(body)>max_bytes:raise MessageError('message_size_limit')
    if isinstance(message,str):
        header=parse_json(message); framing='json_text';offset=None
    else:
        if len(body)<4:raise MessageError('truncated_envelope')
        first,second=struct.unpack_from('<HH',body)
        if (first,second)==(2,0):
            if len(body)<12:raise MessageError('truncated_extended_envelope')
            size=struct.unpack_from('<I',body,4)[0];start=12;framing='sdk_extended_lidar'
        else:size=first;start=4;framing='sdk_normal'
        if not 0<size<=65536:raise MessageError('metadata_size_limit')
        if start+size>len(body):raise MessageError('metadata_out_of_bounds')
        header=parse_json(body[start:start+size]);offset=start+size
    if not isinstance(header,dict):raise MessageError('json_not_object')
    if header.get('topic') is None:
        raise MessageError('json_without_topic',safe_protocol_type(header.get('type')))
    if not isinstance(header['topic'],str):raise MessageError('invalid_topic_type')
    if not header['topic']:raise MessageError('json_empty_topic',safe_protocol_type(header.get('type')))
    return body,{'topic':header['topic'],'framing':framing,'payload_offset':offset,
        'data_level':'post-DTLS WebRTC application message',
        'source_capture_timestamp_verified':False,'sensor_scan_completeness_verified':False}

class DiskSink:
    def __init__(self,path,segment_bytes=64*1024*1024):
        self.path=Path(path);self.path.mkdir(parents=True,exist_ok=False)
        self.limit=segment_bytes;self.number=0;self.body=self.index=None;self.size=0;self.seq=0
        boot=Path('/proc/sys/kernel/random/boot_id')
        self.clock={'boot_id':boot.read_text().strip() if boot.exists() else None,
            'created_wall_ns_untrusted':time.time_ns(),'created_monotonic_ns':time.monotonic_ns(),
            'cross_boot_alignment_verified':False}
        self.provenance={'mirror_file_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'host_receipt_clock':'time.monotonic_ns on receiver host; compare within recorded boot only',
            'source_timestamp_policy':'retain original message bytes and reported AVFrame PTS/rational time_base; no rescaling',
            'raw_rtp_or_rtcp_captured':False}
        self._manifest({'state':'open','warning':'Live sensor semantics and performance unverified'})

    def _manifest(self,data):
        report=dict(data,schema='go2-ingress-mirror-v1',clock=self.clock,time_provenance=self.provenance,
            raw_laser_scans_verified=False,raw_imu_samples_verified=False,
            exposure_times_verified=False,synchronization_p95_ms=None)
        temp=self.path/'capture.tmp';temp.write_text(json.dumps(report,indent=2),encoding='utf-8')
        os.replace(str(temp),str(self.path/'capture.json'))

    def _close_segment(self):
        errors=[]
        for file in (self.body,self.index):
            if file:
                try:file.flush();os.fsync(file.fileno())
                except Exception as error:errors.append(error)
                finally:
                    try:file.close()
                    except Exception as error:errors.append(error)
        self.body=self.index=None
        if errors:raise errors[0]

    def write(self,metadata,body):
        if self.body is None or self.size+len(body)>self.limit:
            self._close_segment();stem='segment-%05d'%self.number;self.number+=1;self.size=0
            self.body=(self.path/(stem+'.bin')).open('xb')
            self.index=(self.path/(stem+'.jsonl')).open('x',encoding='utf-8')
        row=dict(metadata,record_id=self.seq,offset=self.size,length=len(body),
                 payload_sha256=hashlib.sha256(body).hexdigest())
        self.body.write(body);self.body.flush()
        self.index.write(json.dumps(row,ensure_ascii=False)+'\n');self.index.flush()
        self.size+=len(body);self.seq+=1

    def finish(self,stats):
        error=None
        try:self._close_segment()
        except Exception as caught:error=caught
        report=dict(stats)
        if error:
            report.update(sink_failed=True,finalize_error=type(error).__name__+': '+str(error))
        report['state']='failed' if report.get('sink_failed') else 'closed'
        self._manifest(report)
        if error:raise error

class DeferredDiskSink:
    """Directory/open/flush work also belongs to the writer, never producer startup."""
    def __init__(self,path):self.path=Path(path);self.sink=None
    def _get(self):
        if self.sink is None:self.sink=DiskSink(self.path)
        return self.sink
    def write(self,metadata,body):self._get().write(metadata,body)
    def finish(self,stats):self._get().finish(stats)

class Mirror:
    def __init__(self,sink,max_records=128,max_bytes=8*1024*1024,max_message_bytes=2*1024*1024,max_seconds=0):
        if min(max_records,max_bytes,max_message_bytes)<=0:raise ValueError('Invalid queue limits')
        if not 0<=float(max_seconds)<=3600:raise ValueError('Invalid bounded trial duration')
        self.max_seconds=float(max_seconds);self.deadline=None;self.close_reason=None
        self.sink=sink;self.max_records=max_records;self.max_bytes=max_bytes;self.max_message_bytes=max_message_bytes
        self.condition=threading.Condition();self.queue=deque();self.queued_bytes=0;self.inflight_bytes=0
        self.closed=False;self.failed=False;self.complete=False;self.counts=Counter();self.topics=Counter()
        self.diagnostic_codes=Counter();self.protocol_types=Counter()
        self.stream_id=uuid.uuid4().hex;self.last_error=None
        self.worker=threading.Thread(target=self._run,name='ingress-mirror-writer',daemon=True);self.worker.start()

    def _note(self,key):
        with self.condition:self.counts[key]+=1

    def new_stream(self):
        with self.condition:
            if not self._available_locked():return None
            self.stream_id=uuid.uuid4().hex;self.counts['streams']+=1;return self.stream_id

    def _available_locked(self):
        if self.deadline is not None and time.monotonic()>=self.deadline:
            self.closed=True;self.close_reason='duration_limit';self.condition.notify_all()
        if self.closed:self.counts['rejected_closed']+=1;return False
        if self.failed:self.counts['rejected_sink_failed']+=1;return False
        return True

    def _available(self):
        with self.condition:return self._available_locked()

    def snapshot(self):
        with self.condition:
            return {'counts':dict(self.counts),'topics':dict(self.topics),'queued_records':len(self.queue),
                'diagnostic_codes':dict(self.diagnostic_codes),'protocol_types':dict(self.protocol_types),
                'queued_bytes':self.queued_bytes,'inflight_bytes':self.inflight_bytes,
                'max_records':self.max_records,'max_bytes':self.max_bytes,
                'max_message_bytes':self.max_message_bytes,'closed':self.closed,
                'max_seconds':self.max_seconds,'close_reason':self.close_reason,
                'sink_failed':self.failed,'writer_complete':self.complete,'last_error':self.last_error,
                'clock_scope':'recorder process host receive clock; not sensor capture time'}

    def _enqueue(self,metadata,body):
        encoded=json.dumps(metadata,separators=(',',':')).encode('utf-8')
        if len(encoded)>4096 or len(body)>self.max_message_bytes:
            self._note('oversize');return False
        charge=len(body)+len(encoded)
        with self.condition:
            if not self._available_locked():return False
            if len(self.queue)>=self.max_records or self.queued_bytes+charge>self.max_bytes:
                self.counts['queue_full']+=1;return False
            self.queue.append((encoded,body,charge));self.queued_bytes+=charge
            if self.deadline is None and self.max_seconds:self.deadline=time.monotonic()+self.max_seconds
            self.counts['accepted']+=1;self.topics[metadata.get('topic',metadata['kind'])]+=1
            self.counts['peak_queued_bytes']=max(self.counts['peak_queued_bytes'],self.queued_bytes)
            self.condition.notify();return True

    def observe_message(self,message,stream_id=None):
        try:
            if not self._available():return False
            mono=time.monotonic_ns();wall=time.time_ns()
            body,metadata=describe_message(message,self.max_message_bytes)
            if metadata['topic'] not in ALLOWED_TOPICS:self._note('filtered');return False
            metadata.update(kind='webrtc_message',stream_id=stream_id or self.stream_id,
                received_monotonic_ns=mono,received_wall_ns=wall)
            return self._enqueue(metadata,body)
        except MessageError as error:
            with self.condition:
                no_topic=error.code in ('json_without_topic','json_empty_topic')
                self.counts['unclassified_no_topic' if no_topic else 'malformed']+=1
                self.diagnostic_codes[error.code]+=1
                if error.protocol_type:self.protocol_types[error.protocol_type]+=1
            return False
        except Exception:
            self._note('unexpected_parser_error');return False

    def video_ticket(self,frame,track):
        try:
            if not self._available():return None
            # Read scalar metadata only; never retain frame/track or call recv().
            mono=time.monotonic_ns();wall=time.time_ns();pts=frame.pts;base=frame.time_base
            if pts is not None and (not isinstance(pts,int) or abs(pts)>2**63-1):raise ValueError('Invalid PTS')
            num=int(base.numerator) if base is not None else None
            den=int(base.denominator) if base is not None else None
            if base is not None and (den<=0 or abs(num)>2**63-1 or den>2**63-1):raise ValueError('Invalid time base')
            return {'media_pts':pts,'time_base_num':num,'time_base_den':den,
                'media_time_available':pts is not None and base is not None,
                'timestamp_semantics':'relative media presentation time; exposure/UTC mapping unverified',
                'media_clock_domain':'decoded AVFrame as reported by track.recv; not raw RTP or exposure clock',
                'host_receive_clock_domain':'receiver host monotonic; see capture boot_id',
                'frame_received_monotonic_ns':mono,'frame_received_wall_ns':wall,
                'width':int(frame.width),'height':int(frame.height),
                'track_id':str(getattr(track,'id','unknown'))[:160],
                'datachannel_stream_hint':self.stream_id,'stream_association_verified':False}
        except Exception:
            self._note('video_metadata_error');return None

    def observe_video(self,jpeg,sequence,ticket):
        try:
            if ticket is None:return False
            if not self._available():return False
            if not isinstance(sequence,int) or not isinstance(jpeg,(bytes,bytearray)):raise ValueError('Invalid video record')
            if len(jpeg)>self.max_message_bytes:self._note('oversize');return False
            body=bytes(jpeg)
            if not body.startswith(b'\xff\xd8') or not body.endswith(b'\xff\xd9'):raise ValueError('Invalid JPEG')
            metadata=dict(ticket,kind='video_jpeg_with_media_time',source_sequence=sequence,
                encoding='existing viewer JPEG preview',source_capture_timestamp_verified=False,
                jpeg_ready_monotonic_ns=time.monotonic_ns())
            return self._enqueue(metadata,body)
        except Exception:
            self._note('video_record_error');return False

    def _run(self):
        try:
            while True:
                with self.condition:
                    if self.deadline is not None and time.monotonic()>=self.deadline:
                        self.closed=True;self.close_reason='duration_limit'
                    while not self.queue and not self.closed:
                        remaining=max(0,self.deadline-time.monotonic()) if self.deadline is not None else None
                        self.condition.wait(timeout=remaining)
                        if self.deadline is not None and time.monotonic()>=self.deadline:
                            self.closed=True;self.close_reason='duration_limit'
                    if not self.queue:break
                    encoded,body,charge=self.queue.popleft();self.queued_bytes-=charge;self.inflight_bytes=charge
                try:self.sink.write(json.loads(encoded),body)
                except Exception as error:
                    with self.condition:
                        self.failed=True;self.last_error=type(error).__name__+': '+str(error)
                        self.counts['write_failed']+=1;self.counts['discarded_after_sink_failure']+=len(self.queue)
                        self.queue.clear();self.queued_bytes=0;self.inflight_bytes=0
                    break
                with self.condition:self.counts['written']+=1;self.counts['written_bytes']+=len(body);self.inflight_bytes=0
        finally:
            with self.condition:self.complete=True
            try:self.sink.finish(self.snapshot())
            except Exception as error:
                with self.condition:
                    self.failed=True;self.counts['finish_failed']+=1;self.last_error=type(error).__name__+': '+str(error)

    def close(self,timeout=.5):
        with self.condition:
            self.closed=True
            if self.close_reason is None:self.close_reason='explicit_close'
            self.condition.notify_all()
        self.worker.join(timeout=max(0,timeout))
        return not self.worker.is_alive()

def from_environment(environment=None):
    env=os.environ if environment is None else environment
    if env.get('GO2_INGRESS_ENABLE')!='1':return None
    # Never opened by default. Future live use requires a separate approved switch.
    root=Path(env.get('GO2_INGRESS_ROOT',str(Path(__file__).parent/'offline-captures')))
    if not root.is_absolute():raise ValueError('Mirror root must be absolute')
    sink=DeferredDiskSink(root/('capture-'+uuid.uuid4().hex))
    mirror=Mirror(sink,max_seconds=float(env.get('GO2_INGRESS_SECONDS','0')));atexit.register(mirror.close)
    return mirror
