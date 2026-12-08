"""Extract IMU-derived orientation telemetry, never relabel it raw gyro/accel."""
import math

def extract_orientation(row,header):
    if header.get('topic')!='rt/utlidar/lidar_state':return None
    data=header.get('data',{})
    if not isinstance(data,dict):return None
    rpy=data.get('imu_rpy')
    if not isinstance(rpy,list) or len(rpy)!=3:return None
    if any(isinstance(value,bool) or not isinstance(value,(float,int)) or not math.isfinite(value) for value in rpy):return None
    return {'kind':'lidar_state_imu_orientation_telemetry','source_topic':header['topic'],
        'source_field':'data.imu_rpy','source_record_id':row['record_id'],'imu_rpy':list(rpy),
        'angle_unit':'UNVERIFIED','coordinate_frame':'UNVERIFIED','raw_gyro_accel_sample':False,
        'source_stamp_unverified':data.get('stamp'),'serial_recv_stamp_unverified':data.get('serial_recv_stamp'),
        'device_reported_imu_frequency':data.get('imu_frequency'),
        'received_monotonic_ns':row['received_monotonic_ns'],'received_wall_ns':row['received_wall_ns'],
        'source_capture_timestamp_verified':False}
