# 一键恢复采集链路

## 行为边界

手机页面的“恢复系统并开始新采集”执行固定流程：

1. 停止并封存当前任务；若录制后端已失联则继续恢复，不覆盖旧目录。
2. 只重启 `go2-sensor-viewer.service`，连续观察视频帧和点云版本均实际递增两次。
3. 只重启 `go2-preview-recorder.service`，等待数据源就绪。
4. 自动创建新任务、开始录制，并确认新任务已收到视频和点云。
5. 全流程最多 90 秒；失败时停止本轮新任务并保证录制服务处于可连接的空闲状态。

它不会重启热点、DHCP、网页网关、SSH、机器人控制服务或整机，也不会发送运动指令。USB 网卡、内核或整机失效时，网页本身不可访问，这个按钮无法处理。

## 权限设计

网页请求没有命令、服务名或参数。非特权网关只能通过 `/etc/sudoers.d/go2-capture-recovery` 启动固定的 `go2-capture-recovery.service`。root 执行器内部也只接受固定的 viewer/recorder 两个单元。

状态写入 `/run/go2-capture-recovery/status.json`。即使录制后端重启中，热点网关仍能显示当前步骤。重复点击由网关、systemd 和执行器文件锁三层合并。

## 设备部署

GO2 目前不在开发现场，仓库内变更只完成了离线自动测试。首次部署必须在维护窗口执行：

```bash
cd /home/unitree/go2-preview-recorder
sudo python3 install_recovery.py
```

脚本会备份被替换文件、校验 Python、systemd 单元和 sudoers，然后安装并执行 `systemctl daemon-reload`；它不会重启任何服务。备份位于 `/var/backups/go2-capture-recovery/<UTC时间>/`。

要让当前热点网关载入新代码，需要在没有正式录制时对现有热点网关做一次受控重启，或随 GO2 下次正常开机载入。不要为了部署此按钮重启机器人控制服务。

## 实机验收

1. 正常状态点击恢复，确认页面逐步显示封存、viewer 恢复、recorder 恢复和新任务号。
2. 确认手机始终连接同一 `GO2-Capture` 热点。
3. 确认旧任务仍可导出，新任务的视频帧和点云消息持续增长。
4. 连续点击两次，确认只发生一次恢复。
5. 模拟停止录制后端但保持网关在线，确认按钮仍可触发恢复。
6. 失败测试后确认录制服务空闲、历史数据未覆盖，查看 `journalctl -u go2-capture-recovery.service`。

只有以上实机检查通过后，才能把该功能标记为设备端已验收。
