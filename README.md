# UAV Insight

UAV Insight 是一个面向无人机巡检场景的本地智能分析平台。它通过 Django Web 工作台接入视频、摄像头或 DJI Pilot 2 图传，结合 YOLO 目标检测、目标跟踪、RapidOCR/HyperLPR3 文字与车牌识别，以及 OpenAI 兼容接口完成语义研判。

## 主要功能

- 实时视频目标检测、跟踪、类别统计和结果叠加；
- 图片、视频文件与网络视频流分析；
- OCR 与车牌识别，检测记录和历史视频回放；
- DeepSeek、OpenAI 等兼容服务的语义分析与连接配置；
- DJI Pilot 2 Cloud API、MQTT、RTMP/MediaMTX 图传接入；
- 安卓遥控器伴侣端：局域网发现、配对、心跳和一键开始作业；
- Windows 一键初始化、启动、重启和发行版构建脚本。

## 下载

- 使用 Git 克隆：

  ```powershell
  git clone https://github.com/qm1m1/UAV_Insight.git
  cd UAV_Insight
  ```

- 不使用 Git：[下载源码 ZIP](https://github.com/qm1m1/UAV_Insight/archive/refs/heads/main.zip)
- Windows 安装包或预编译程序：前往 [Releases](https://github.com/qm1m1/UAV_Insight/releases) 下载（如暂时没有附件，请按下方源码方式运行）。

## 快速开始

建议使用 Windows 10/11、Python 3.10+ 和 NVIDIA GPU（也可使用 CPU，但实时性能较低）。

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python manage.py migrate
python run.py
```

打开终端显示的地址，通常为 `http://127.0.0.1:8000/`。也可以运行 `python manage.py runserver` 进行基础开发调试。

首次启动前：

1. 将 YOLO 权重放在 `models/yolo11s.pt`，或设置环境变量 `UAV_YOLO_MODEL` 指向模型文件；
2. 如需语义分析，在网页的 API 配置中填写服务地址、模型和密钥，或设置 `DEEPSEEK_API_KEY`；
3. 根据需要修改 `config.yaml` 中的检测阈值、输入源和输出目录。

模型权重、数据库、上传文件、API 密钥和证书均不会提交到仓库。请勿把真实密钥写入源码或提交 `api_config.json`、`dji_cloud_config.json`。

## Windows 一键部署

首次以管理员身份运行 `首次安装-初始化电脑端.cmd`，再运行 `配置DJI云平台.cmd` 填写 DJI Cloud API 凭据。日常使用直接运行 `start.cmd`，脚本会启动 Django/Daphne、Mosquitto 和 MediaMTX 等组件。

DJI Pilot 2 在“云服务 → 开放平台”中填写：

```text
http://<电脑局域网IP>:8000/recognition/dji-cloud/pilot/
```

电脑与遥控器需位于同一局域网。直播默认推送到 `rtmp://<电脑IP>:1935/live/drone`。Cloud API 需要单独申请 App ID、App Key 和 App License，不能用 Mobile SDK App Key 替代。

## 安卓伴侣端

使用 Android Studio 打开 `android-companion/` 并构建 `app`。应用最低支持 Android 8.0（API 26），通过 UDP `47777` 发现电脑并连接 TCP `8000`；自动发现失败时可手动填写 `电脑IP:8000`。更多信息见 [安卓伴侣端说明](android-companion/README.md)。

## 项目结构

```text
UAV_Semantic_Detection/  Django 配置与入口
recognition/             检测、跟踪、OCR、直播与语义分析
users/                   登录与用户管理
templates/ static/       Web 界面和静态资源
android-companion/       安卓遥控器伴侣端
streaming/               MediaMTX 与 Mosquitto 配置
deployment/              Windows 初始化、打包与安装脚本
docs/                    技术说明
```

## 开发检查

```powershell
python manage.py check
python manage.py test
```

生产部署请使用外部数据库、Redis Channel Layer、反向代理和独立密钥管理，不要直接使用开发服务器、SQLite 或内存 Channel Layer。
