# UAV Insight Android Companion

这是大疆安卓遥控器/普通安卓设备使用的局域网伴侣端。第一版包含：

- UDP 自动发现电脑端（端口 `47777`）；
- 一键配对并在本机安全保存设备令牌；
- WebSocket 长连接与 2 秒心跳；
- 断线自动重连；
- 电脑网页与安卓端同时显示连接状态；
- 一键创建 Android 本地局域网热点并显示 SSID/密码；
- 与 DJI Pilot 2 同时运行，不初始化也不抢占 DJI MSDK；
- 飞行位置、速度、高度、航向和电量由电脑端通过 DJI Pilot 2 Cloud API 接收；
- 自动发现失败时手动输入 `电脑IP:8000`。

## 构建

本工程面向 **Mavic 3E、DJI RC Pro Enterprise**，但不链接 DJI MSDK，因此无需 Mobile SDK App Key，也不会与 Pilot 2 争用飞控连接。使用 Android Studio 打开本目录，等待 Gradle 同步后运行 `app`，或生成 APK：

```text
Build > Build Bundle(s) / APK(s) > Build APK(s)
```

构建仅输出 `arm64-v8a`，最低 Android 8.0（API 26）。首次版本允许局域网 HTTP 明文通信，只应在遥控器热点等可信隔离网络内使用。

## 连接

1. 电脑和安卓遥控器加入同一局域网；
2. 电脑执行 `python run.py`；
3. 打开 App，点击“一键搜索并连接”；
4. 若未发现，输入电脑的局域网地址，如 `192.168.43.20:8000`；
5. 配对成功后，电脑网页右上角将显示遥控器在线。

Windows 首次运行时，需要允许 Python/UAV Insight 通过专用网络防火墙，并放行 TCP 8000 与 UDP 47777。

## 热点说明

App 使用 Android 官方 `LocalOnlyHotspot`。Android 15/API 35 及以下的普通第三方 App 不能指定固定 SSID/密码，系统可能在重新创建热点时更换凭据。电脑端可运行仓库根目录的 `连接遥控器热点.cmd`：首次录入 App 显示的凭据，当前配置不变时以后可一键连接；凭据变化时删除 `data_runtime/hotspot_profile.json` 后重新录入。

若遥控器自带“网络共享/便携热点”且凭据固定，实机部署更推荐使用该热点：只需首次让 Windows 保存网络，此后热点开启时电脑通常会自动连接。第三方 App 能否直接切换该系统热点取决于遥控器固件是否授予系统级权限。

## DJI 遥测接入

服务器通过 DJI Pilot 2 Cloud API 订阅 `thing/product/{aircraft_sn}/osd`，接收并校验飞机经纬度、相对高度、速度、航向、卫星数、电量和飞行模式，并自动把 15 秒内的最新数据加入语义推理提示词。安卓伴侣端在配对连接成功后，还会自动请求电脑端向 Pilot 2 下发 `live_start_push`，把当前局域网 RTMP 地址写入 Pilot 2，不需要在电脑网页上手动复制地址。

Cloud API 接入需要单独申请 App ID、App Key 与 App License，并为 Pilot 2 配置 MQTT Broker。Mobile SDK 的 App Key 与这里的 Cloud API 凭据不是同一种授权。
