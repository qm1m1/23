# -*- coding: utf-8 -*-
"""
@project: UAV_Semantic_Detection_System
@Author: qmm
@file: restart.py
@date: 2026-08-28
@desc: 一键重启服务 —— 根据监听端口找到占用进程并强制结束，然后重新拉起 run.py。
       避免每次手动去任务管理器里找 daphne / python 进程。

       用法：
           python restart.py                  # 重启默认服务（0.0.0.0:8000）
           python restart.py -p 8081          # 重启指定端口
           python restart.py --no-mediamtx    # 重启时不自动拉起 MediaMTX
"""

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
RUN_SCRIPT = BASE_DIR / "run.py"
PID_FILE = BASE_DIR / ".uav-insight.pid"

# 调用 Windows 自带的 netstat / taskkill；非 Windows 平台直接提示不支持
IS_WINDOWS = os.name == "nt"


def _run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    """统一的子进程调用封装，屏蔽控制台窗口。"""
    creationflags = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        creationflags=creationflags,
        **kwargs,
    )


def find_pids_by_port(port: int) -> list[int]:
    """
    通过 netstat 查找占用指定端口的 PID 列表。
    返回去重后的 PID 列表（可能为空）。
    """
    if not IS_WINDOWS:
        print("[重启器] 当前仅支持 Windows 平台的端口探测")
        return []

    result = _run(["netstat", "-ano"])
    if result.returncode != 0:
        print(f"[重启器] netstat 执行失败：{result.stderr.strip()}")
        return []

    pids: set[int] = set()
    needle = f":{port}"
    for line in result.stdout.splitlines():
        # 只关心 LISTENING 行，例如：TCP    0.0.0.0:8000    0.0.0.0:0    LISTENING    1234
        if "LISTENING" not in line:
            continue
        if needle not in line:
            continue
        parts = line.split()
        if len(parts) < 5:
            continue
        try:
            pids.add(int(parts[-1]))
        except ValueError:
            continue
    return sorted(pids)


def kill_pids(pids: list[int]) -> None:
    """强制结束一组 PID，失败时打印但不影响后续流程。"""
    for pid in pids:
        print(f"[重启器] 正在结束进程 PID={pid} …")
        result = _run(["taskkill", "/PID", str(pid), "/F"])
        if result.returncode == 0:
            print(f"[重启器] PID={pid} 已结束")
        else:
            print(f"[重启器] 结束 PID={pid} 失败：{result.stderr.strip() or result.stdout.strip()}")


def read_managed_pid() -> int | None:
    """只读取本系统写入的 PID，避免误关占用相同端口的其他程序。"""
    try:
        pid = int(PID_FILE.read_text(encoding="ascii").strip())
        return pid if pid > 0 else None
    except (OSError, ValueError):
        return None


def wait_port_free(port: int, timeout: float = 5.0) -> bool:
    """轮询等待端口释放，最多 timeout 秒；返回是否已释放。"""
    import socket

    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            if sock.connect_ex(("127.0.0.1", port)) != 0:
                return True
        time.sleep(0.1)
    return False


def kill_mediamtx() -> None:
    """
    顺手清理 mediamtx.exe，避免重启后残留旧实例。
    不影响 RTMP 端口探测不到的场景（找不到进程直接跳过）。
    """
    if not IS_WINDOWS:
        return
    result = _run(["tasklist", "/FI", "IMAGENAME eq mediamtx.exe"])
    if result.returncode != 0:
        return
    if "mediamtx.exe" not in result.stdout:
        return
    print("[重启器] 检测到残留的 mediamtx.exe，正在结束 …")
    kill_result = _run(["taskkill", "/IM", "mediamtx.exe", "/F"])
    if kill_result.returncode == 0:
        print("[重启器] mediamtx.exe 已结束")
    else:
        print(f"[重启器] 结束 mediamtx.exe 失败：{kill_result.stderr.strip()}")


def launch_run_py(extra_args: list[str]) -> int:
    """在新进程中拉起 run.py，并把它的退出码原样返回。"""
    if not RUN_SCRIPT.exists():
        print(f"[重启器] 找不到入口脚本：{RUN_SCRIPT}")
        return 1

    print(f"[重启器] 正在启动 {RUN_SCRIPT.name} …")
    creationflags = subprocess.CREATE_NEW_CONSOLE if IS_WINDOWS else 0
    proc = subprocess.Popen(
        [sys.executable, str(RUN_SCRIPT), *extra_args],
        creationflags=creationflags,
    )
    return proc.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description="无人机语义识别系统一键重启")
    parser.add_argument("-b", "--host", default="0.0.0.0", help="透传给 run.py 的监听地址")
    parser.add_argument("-p", "--port", type=int, default=8000, help="要重启的端口（默认 8000）")
    parser.add_argument("--no-mediamtx", action="store_true", help="透传给 run.py，跳过 MediaMTX 启动")
    parser.add_argument("--keep-mediamtx", action="store_true", help="不结束已有的 MediaMTX 进程")
    args = parser.parse_args()

    # 1) 优先结束由启动器登记的进程；旧版本才回退到端口定位。
    managed_pid = read_managed_pid()
    pids = [managed_pid] if managed_pid else find_pids_by_port(args.port)
    if pids:
        print(f"[重启器] 端口 {args.port} 被以下进程占用：{pids}")
        kill_pids(pids)
        if not wait_port_free(args.port, timeout=5.0):
            print(f"[重启器] 端口 {args.port} 在 5 秒内仍未释放，请手动检查")
            return 1
        print(f"[重启器] 端口 {args.port} 已释放")
    else:
        print(f"[重启器] 端口 {args.port} 当前空闲，无需结束进程")
    PID_FILE.unlink(missing_ok=True)

    # 2) 顺手清掉 mediamtx（可选）
    if not args.keep_mediamtx:
        kill_mediamtx()

    # 3) 透传参数给 run.py，重新拉起服务
    extra = ["-b", args.host, "-p", str(args.port)]
    if args.no_mediamtx:
        extra.append("--no-mediamtx")

    return launch_run_py(extra)


if __name__ == "__main__":
    sys.exit(main())
