# GO2 Capture

## Replaceable capture disks

The recorder does not bind to one filesystem UUID. On every boot and full
recovery, `storage_manager.py` selects the single attached USB mass-storage
filesystem of at least 100 GiB, mounts it at `/mnt/go2-capture`, and creates
`GO2-Capture/sessions` when needed. The internal NVMe and small USB installer
media are excluded. With no eligible disk, or with two eligible disks attached,
recording fails closed instead of falling back to internal storage.

Operators may alternate two capture disks: stop the current session, safely
disconnect the current disk, attach the other disk, then use the full recovery
button. No UUID edit is required.

The recorder never falls back to the internal NVMe. If the external disk is
late after boot, `go2-capture-storage-watch.timer` retries discovery and starts
the recorder automatically as soon as exactly one eligible disk appears. Until
then the mobile page stays available and shows an explicit external-storage
blocker instead of presenting a non-functional Start button.

## Space-saving capture profile

The deployed viewer patch records visible-light preview frames as JPEG at
640x360, about 2 FPS, quality 65. Preview point snapshots are polled at 1 Hz;
complete retained point-cloud communication messages remain enabled at their
available rate. A 73.798-second live acceptance run wrote 24,860,659 bytes,
which extrapolates to about 1.13 GiB/hour. This is a short-run estimate, not an
endurance guarantee.

GO2 机载多模态采集服务。它通过本地网页创建任务、开始/停止录制、查看状态并按会话导出数据包。

## 当前能力

- 手机连接 GO2 专用 Wi-Fi 后，通过固定网页一键开始/停止。
- 机载保存 JPEG 预览、采样点云、状态 JSON，以及接收链路中的完整通信消息。
- 保存可获得的低频 IMU/关节/位姿遥测，并保留接收时间和上游时间字段。
- 每个数据包显示采集时长、大小、视频帧数和点云计数。
- 手机页面提供固定范围的“一键恢复系统并开始新采集”：封存当前任务，恢复视频、点云和录制链路，再自动创建新任务；不重启热点或机器人控制。
- 录制停止后以 TAR 数据包导出，包含提取与交付脚本。
- 单个损坏任务元数据不会导致整个网页状态接口失效。

## 数据边界

- “完整通信点云消息”不是原始激光回波。
- JPEG 是现有查看器提供的可见光预览，不是原始相机码流。
- 当前 IMU/关节字段是设备上报遥测，不等同于已验证的高频原始传感器采样。
- 传感器源时间戳和跨模态同步仍未通过合同要求的 P95 ≤ 10 ms 验收。

## 主要文件

- `recorder.py`：会话、分段写盘、状态和导出 API。
- `hotspot_gateway.py`：仅向专用 Wi-Fi 暴露允许的采集接口。
- `hotspot.html` / `hotspot.js`：手机采集页面。
- `index.html` / `ui.js`：本机管理页面。
- `offline_ingress/`：查看器接收回调中的被动通信镜像。
- `extract.py` / `prepare_delivery.py`：电脑端提取和交付整理。
- `OPERATOR_GUIDE.md`：现场操作说明。
- `recovery.py` / `docs/RECOVERY_DEPLOYMENT.md`：固定范围恢复执行器、权限边界和实机验收步骤。

## 测试

```bash
python -m pip install -r requirements-dev.txt
python -m unittest test_recorder.py test_hotspot_gateway.py test_system_recovery.py
node test_hotspot_ui.js
node --check ui.js
```

## 部署说明

运行中的 GO2 还依赖板端的查看器服务、systemd 单元、USB Wi-Fi 驱动和热点配置。这些硬件相关内容应在目标设备上备份后受控部署，不要直接在未知 GO2 上运行历史维护脚本。

远程维护设计见 [`docs/REMOTE_MAINTENANCE.md`](docs/REMOTE_MAINTENANCE.md)。

## 安全

仓库不包含采集数据、设备密码、访问令牌、Wi-Fi 口令、SSH 私钥、办公网络地址或第三方 SDK/驱动源码。不要将运行设备上的 `access-token`、热点配置或会话目录提交到 Git。
