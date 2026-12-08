# 后处理端点云与轨迹数据导出

仅整理数据给后处理程序使用；不含机载回放、虚拟自由行走或仿真平台，不访问GO2。
当前实时点云仍停在版本638；本次采集器新录制没有点云，因此不能用于现场点云回放。

## 已生成的真实样本

- `../deliveries/replay-historical.zip`：此前成功试采中135条压缩点云通信消息、344条位姿、同机接收时间索引和3份真实已解码几何PLY样例。
- `../deliveries/replay-current.zip`：本次8秒录制只有9份HTTP状态内的低频位姿，点云为0。validation.json明确pointcloud_playback_inputs_present=false。
- `../deliveries/replay-validation-summary.json`：两个数据包的校验和验证结果。

## 输出格式

- `cloud_data/`：完整保留的压缩通信消息bin，或已抽样的查看器XYZ预览PLY；层级见cloud_index.jsonl，不是原始激光回波。
- `cloud_index.jsonl`：点云文件、记录ID、接收monotonic时间、共享零点秒数、原消息frame_id、origin/resolution/width/stamp等。
- `trajectory.jsonl` / `trajectory.csv`：原位置xyz、四元数xyzw、源header/stamp、接收时间。tracked_body_frame未知，不能当作已标定base_link。
- `receive_associations.jsonl`：按同机接收时间最近邻关联的点云/位姿记录ID。这个关联未做物理同步验证。
- `calibration_missing.json`：缺失的雷达-机体、相机-雷达、相机内参、世界坐标变换和时间映射均显式为null，禁止默认成单位变换。
- `decoded_examples/`：历史真实解码的3份体素通信网格顶点（129184、129088、129120），含重复网格顶点，不等于激光回波点数；并非全部135帧已转换为PLY。

## 实测验证及边界

历史135帧点云消息的接收跨度19.8435秒，344份位姿跨度19.9213秒，来自同一boot_id的同机接收时钟，可以依接收顺序做粗略回看。
源点云stamp在135条消息中只有1个值，不能用它恢复可靠的点云采样时序。最近邻接收时间配对的P95偏移约51.06ms只是记录到达时间差，不是传感器同步误差，不能用于10ms合同验收。

历史点云与位姿均声明odom；位姿四元数范数约0.9999994～1.0000006。
3份NPZ来自先前真实SDK解码，已核对对应wire消息字节完全一致；逐点检查xyz=positions×resolution+origin成立，坐标范围[-3.225,-2.225,-0.575]～[3.175,3.325,0.825]（源坐标单位未独立标定）。近邻位姿落在该范围内，仅是数值检查，不是实地配准证明。

该样本的位姿坐标变化范围约[0.001007,0.001165,0.000163]，主要为静止状态的小变化，未验证行走轨迹覆盖。
完整的空间标定、传感器采样时间关系和同步误差均未验证；当前新录制没有点云。不能宣称现场/行走轨迹回放需求已完成。

两个包均通过文件SHA256与ZIP CRC校验，原输入未改动。

## 重现命令（在工程根目录执行）

```
python postprocess/replay_export.py deliveries/historical-demo deliveries/replay-new --examples-from-archive maintenance/ingress-window-20261116-01/capture-and-analysis.tar
python postprocess/replay_export.py deliveries/mvp-today deliveries/replay-current-new
```

输出目录必须不存在。处理解码样例/XYZ预览需要现有numpy，不加载机器人SDK、不创建连接。压缩消息的全部离线解码仍需后处理端使用匹配SDK。

后续只有在实时点云恢复后，才能录制新的连续点云与轨迹数据并复核回放效果；采集端继续只负责记录与导出。
