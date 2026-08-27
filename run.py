# -*- coding: utf-8 -*-
"""
@project: UAV_Semantic_Detection_System
@Author: qmm
@file: run.py
@date: 2026-08-28
@desc: 一键启动入口 —— 自动拉起 MediaMTX（接收无人机 RTMP 推流）和本地 Mosquitto
       MQTT Broker（DJI Cloud API）后，在当前进程内启动 daphne 服务。
       后续可作为 PyInstaller 打包成 exe 的入口脚本。

       用法：
           python run.py                    # 默认 0.0.0.0:8000，自动启动 MediaMTX
           python run.py -p 8081            # 指定 daphne 端口
           python run.py --no-mediamtx      # 不自动启动 MediaMTX
           python run.py --no-mqtt          # 不自动启动本地 MQTT Broker
"""

import argparse
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Optional

# 必须在导入任何 Django 模块之前设置好 settings 环境变量
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "UAV_Semantic_Detection.settings")

# ``BASE_DIR`` is read-only application content in a packaged build, while
# ``WORK_DIR`` is the install directory.  Runtime logs/configs live below the
# latter so a normal desktop user can run the app from Program Files.
FROZEN = bool(getattr(sys, "frozen", False))
BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
WORK_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent
PID_FILE = WORK_DIR / ".uav-insight.pid"
os.environ.setdefault("UAV_DATA_DIR", str(WORK_DIR / "data_runtime"))
MEDIAMTX_EXE = BASE_DIR / "streaming" / "mediamtx" / "mediamtx.exe"
MEDIAMTX_SOURCE_CONFIG = MEDIAMTX_EXE.parent / "mediamtx.yml"
MEDIAMTX_DIR = (WORK_DIR / "runtime" / "mediamtx") if FROZEN else MEDIAMTX_EXE.parent
MEDIAMTX_CONFIG = MEDIAMTX_DIR / "mediamtx.yml"
MEDIAMTX_LOG = MEDIAMTX_DIR / "mediamtx.log"
RTMP_PORT = 1935

MOSQUITTO_SOURCE_DIR = BASE_DIR / "streaming" / "mosquitto"
MOSQUITTO_DIR = (WORK_DIR / "runtime" / "mosquitto") if FROZEN else MOSQUITTO_SOURCE_DIR
MOSQUITTO_EXE = MOSQUITTO_SOURCE_DIR / "mosquitto.exe"
MOSQUITTO_SOURCE_CONFIG = MOSQUITTO_SOURCE_DIR / "mosquitto.conf"
MOSQUITTO_CONFIG = MOSQUITTO_DIR / "mosquitto.conf"
MOSQUITTO_LOG = MOSQUITTO_DIR / "mosquitto.log"
MQTT_PORT = 1883
INSTALLED_MOSQUITTO_EXE = Path("C:/Program Files/mosquitto/mosquitto.exe")
INSTALLED_MOSQUITTO_EXE_X86 = Path("C:/Program Files (x86)/mosquitto/mosquitto.exe")
DAPHNE_APP = "UAV_Semantic_Detection.asgi:application"


def prepare_runtime_assets() -> None:
    """Create writable stream-server configs for a packaged installation."""
    if not FROZEN:
        return
    for source, target in (
        (MEDIAMTX_SOURCE_CONFIG, MEDIAMTX_CONFIG),
        (MOSQUITTO_SOURCE_CONFIG, MOSQUITTO_CONFIG),
    ):
        if not source.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        # Preserve a field engineer's runtime edit across application updates.
        if not target.exists():
            shutil.copy2(source, target)


def prepare_dji_cloud_config() -> None:
    """Ensure Pilot 2 MQTT has a local endpoint before Django apps import it."""
    from common.dji_cloud_config import ensure_local_broker_config

    ensure_local_broker_config()


def _port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    """探测端口是否已被监听（用于判断 MediaMTX 是否已在运行）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def start_mediamtx() -> Optional[subprocess.Popen]:
    """
    拉起 MediaMTX 子进程并返回 Popen 句柄。

    - 若 1935 端口已被占用，认为 MediaMTX 已在运行，直接跳过；
    - 若缺少 mediamtx.exe，打印提示并跳过（此时 RTMP 推流将不可用）。
    """
    if _port_in_use(RTMP_PORT):
        print(f"[启动器] 端口 {RTMP_PORT} 已被占用，跳过 MediaMTX 启动（可能已在运行）")
        return None

    if not MEDIAMTX_EXE.exists():
        print(f"[启动器] 未找到 {MEDIAMTX_EXE}，跳过 MediaMTX 启动（RTMP 推流将不可用）")
        return None

    # Windows 下用 CREATE_NO_WINDOW 避免弹出黑色控制台窗口
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    log_handle = open(MEDIAMTX_LOG, "ab")

    proc = subprocess.Popen(
        [str(MEDIAMTX_EXE), str(MEDIAMTX_CONFIG)],
        cwd=str(MEDIAMTX_DIR),
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        creationflags=creationflags,
    )
    # 把日志句柄挂到 proc 上，进程退出时统一关闭
    proc._log_handle = log_handle  # type: ignore[attr-defined]

    # 轮询等待 RTMP 端口就绪（最多 5 秒）
    for _ in range(50):
        if _port_in_use(RTMP_PORT):
            print(f"[启动器] MediaMTX 已启动，RTMP 推流端口 {RTMP_PORT} 就绪")
            return proc
        time.sleep(0.1)

    print(f"[启动器] 警告：MediaMTX 已拉起但 {RTMP_PORT} 端口尚未就绪，日志见 {MEDIAMTX_LOG}")
    return proc


def stop_mediamtx(proc: Optional[subprocess.Popen]) -> None:
    """安全停止 MediaMTX 子进程并关闭日志句柄。"""
    if proc is None:
        return
    print("[启动器] 正在停止 MediaMTX…")
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    log_handle = getattr(proc, "_log_handle", None)
    if log_handle is not None:
        log_handle.close()


def _mosquitto_executable() -> Optional[Path]:
    configured = os.getenv("MOSQUITTO_EXE", "").strip()
    candidates = [
        Path(configured) if configured else None,
        MOSQUITTO_EXE,
        INSTALLED_MOSQUITTO_EXE,
        INSTALLED_MOSQUITTO_EXE_X86,
    ]
    for candidate in candidates:
        if candidate and candidate.exists():
            return candidate
    which_mosquitto = shutil.which("mosquitto")
    return Path(which_mosquitto) if which_mosquitto else None


def start_mosquitto() -> Optional[subprocess.Popen]:
    """Start a local MQTT 5 broker, preferring a bundled Mosquitto executable."""
    if _port_in_use(MQTT_PORT):
        print(f"[启动器] 端口 {MQTT_PORT} 已被占用，跳过 MQTT Broker 启动（可能已由安装服务提供）")
        return None

    executable = _mosquitto_executable()
    if executable is None:
        print(
            "[启动器] 未找到 mosquitto.exe，跳过本地 MQTT Broker 启动；"
            "首次安装脚本会自动安装，Pilot 2 推流写入将不可用"
        )
        return None
    if not MOSQUITTO_CONFIG.exists():
        print(f"[启动器] 未找到 {MOSQUITTO_CONFIG}，跳过本地 MQTT Broker 启动")
        return None

    MOSQUITTO_DIR.mkdir(parents=True, exist_ok=True)
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    log_handle = open(MOSQUITTO_LOG, "ab")
    proc = subprocess.Popen(
        [str(executable), "-c", str(MOSQUITTO_CONFIG)],
        cwd=str(MOSQUITTO_DIR),
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        creationflags=creationflags,
    )
    proc._log_handle = log_handle  # type: ignore[attr-defined]

    for _ in range(50):
        if _port_in_use(MQTT_PORT):
            print(f"[启动器] MQTT Broker 已启动，端口 {MQTT_PORT} 就绪")
            return proc
        time.sleep(0.1)

    print(f"[启动器] 警告：MQTT Broker 已拉起但 {MQTT_PORT} 端口尚未就绪，日志见 {MOSQUITTO_LOG}")
    return proc


def stop_mosquitto(proc: Optional[subprocess.Popen]) -> None:
    if proc is None:
        return
    print("[启动器] 正在停止本地 MQTT Broker…")
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    log_handle = getattr(proc, "_log_handle", None)
    if log_handle is not None:
        log_handle.close()


def run_daphne(host: str, port: int) -> None:
    """在当前进程内启动 daphne（阻塞，直到服务器退出）。"""
    from daphne.cli import CommandLineInterface

    CommandLineInterface().run(["-b", host, "-p", str(port), DAPHNE_APP])


def run_daphne_safely(host: str, port: int) -> None:
    """Record a server-thread exception that a windowed EXE cannot display."""
    try:
        run_daphne(host, port)
    except Exception as exc:
        write_launch_error(exc)


def prepare_application() -> None:
    """初始化交付环境；首次运行时自动创建或升级数据库。"""
    os.chdir(BASE_DIR)
    import django
    django.setup()
    from django.core.management import call_command
    call_command("migrate", interactive=False, verbosity=0)


def connect_controller_hotspot() -> None:
    """Ask Windows to join the pre-provisioned controller hotspot.

    Failure is deliberately non-fatal: the web application still starts and
    its delivery UI can show the simplified recovery flow.
    """
    if os.name != "nt":
        return
    try:
        from connect_hotspot import connect_hotspot
        result = connect_hotspot()
        message = result.get("message") or result.get("error") or "热点连接请求已完成"
        print(f"[启动器] {message}")
    except Exception as exc:
        print(f"[启动器] 遥控器热点暂未连接，系统继续启动：{exc}")


def show_desktop_window(port: int) -> None:
    """Show the web platform in an application window, never a browser tab."""
    for _ in range(100):
        if _port_in_use(port):
            break
        time.sleep(0.1)
    else:
        raise RuntimeError("本地平台服务未能在 10 秒内启动")

    import webview

    window = webview.create_window(
        "无人机智能识别平台",
        f"http://127.0.0.1:{port}/recognition/kiosk/",
        width=1440,
        height=920,
        min_size=(1080, 720),
    )
    # Edge Chromium is used when the Windows WebView2 Runtime is present;
    # pywebview falls back to the system WebBrowser control on older machines.
    webview.start(gui="edgechromium", debug=False)


def write_launch_error(exc: BaseException) -> None:
    """Persist an unexpected frozen-app startup error for field support."""
    try:
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        with (WORK_DIR / "launch-error.log").open("a", encoding="utf-8") as handle:
            handle.write(time.strftime("%Y-%m-%d %H:%M:%S "))
            traceback.print_exception(exc, file=handle)
            handle.write("\n")
    except OSError:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="无人机语义识别系统一键启动")
    parser.add_argument("-b", "--host", default="0.0.0.0", help="daphne 监听地址（默认 0.0.0.0）")
    parser.add_argument("-p", "--port", type=int, default=8000, help="daphne 监听端口（默认 8000）")
    parser.add_argument("--no-mediamtx", action="store_true", help="不自动启动 MediaMTX")
    parser.add_argument("--no-mqtt", action="store_true", help="不自动启动本地 MQTT Broker")
    parser.add_argument("--no-window", action="store_true", help="仅启动本地服务，不显示桌面窗口")
    parser.add_argument("--no-hotspot", action="store_true", help="不自动连接遥控器热点")
    args = parser.parse_args()
    os.environ["UAV_HTTP_PORT"] = str(args.port)

    prepare_runtime_assets()
    prepare_dji_cloud_config()

    if not args.no_hotspot:
        connect_controller_hotspot()

    try:
        prepare_application()
    except Exception as exc:
        print(f"[启动器] 初始化失败：{exc}")
        write_launch_error(exc)
        return 1

    PID_FILE.write_text(str(os.getpid()), encoding="ascii")
    mediamtx_proc: Optional[subprocess.Popen] = None
    if not args.no_mediamtx:
        mediamtx_proc = start_mediamtx()

    mosquitto_proc: Optional[subprocess.Popen] = None
    if not args.no_mqtt:
        mosquitto_proc = start_mosquitto()

    try:
        print(f"[启动器] 系统启动中：http://127.0.0.1:{args.port}")
        # Daphne remains a daemon so closing the app window cleanly releases
        # the video and MQTT child processes in the finally block below.
        server_thread = threading.Thread(
            target=run_daphne_safely,
            args=(args.host, args.port),
            daemon=True,
            name="uav-daphne",
        )
        server_thread.start()
        if args.no_window:
            server_thread.join()
        else:
            show_desktop_window(args.port)
    except KeyboardInterrupt:
        print("\n[启动器] 收到中断信号，正在退出…")
    finally:
        stop_mosquitto(mosquitto_proc)
        stop_mediamtx(mediamtx_proc)
        try:
            if PID_FILE.read_text(encoding="ascii").strip() == str(os.getpid()):
                PID_FILE.unlink(missing_ok=True)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        write_launch_error(exc)
        raise
