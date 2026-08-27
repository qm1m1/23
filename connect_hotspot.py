"""Configure once, then connect Windows to the controller hotspot with one click."""

import getpass
import html
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "data_runtime" / "hotspot_profile.json"
DEFAULT_SSID = "DJI RC Pro Enterprise"
DEFAULT_PASSWORD = "88888888"


def _creationflags():
    """Return Windows flags that keep subprocess console windows hidden."""
    return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def _run_netsh(*args):
    return subprocess.run(
        ["netsh", "wlan", *args],
        check=False,
        creationflags=_creationflags(),
    ).returncode == 0


def _netsh_output(*args):
    result = subprocess.run(
        ["netsh", "wlan", *args],
        check=False,
        capture_output=True,
        creationflags=_creationflags(),
    )
    return result.stdout.decode("mbcs", errors="replace")


def _powershell_json(script, timeout=8):
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=_creationflags(),
    )
    try:
        return json.loads(result.stdout.strip() or "{}")
    except (ValueError, TypeError):
        return {}


def wifi_adapter_state():
    """Return the first Wi-Fi adapter state without assuming it is enabled."""
    if os.name != "nt":
        return {"present": False, "enabled": False}
    script = (
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
        "$a = Get-NetAdapter | Where-Object { "
        "$_.PhysicalMediaType -eq 'Native 802.11' -or "
        "$_.InterfaceDescription -match '802\\.11|wifi|wireless|wlan|无线' -or "
        "$_.Name -match 'wlan|wi-fi|wifi|无线' "
        "} | Select-Object -First 1; "
        "if ($null -eq $a) { '{}' } else { "
        "[PSCustomObject]@{Name=$a.Name;Status=[string]$a.Status} "
        "| ConvertTo-Json -Compress }"
    )
    payload = _powershell_json(script)
    if not isinstance(payload, dict) or not payload.get("Name"):
        return {"present": False, "enabled": False}
    status = str(payload.get("Status") or "").casefold()
    return {
        "present": True,
        "enabled": status != "disabled",
        "name": str(payload.get("Name") or ""),
        "status": str(payload.get("Status") or ""),
    }


def _hotspot_visible(ssid):
    """Return True/False/None when scan visibility is known or unavailable."""
    output = _netsh_output("show", "networks", "mode=bssid")
    if not output.strip():
        return None
    return ssid.casefold() in output.casefold()


def _profile_exists(ssid):
    """Return True when Windows already knows this WLAN profile name."""
    output = _netsh_output("show", "profiles")
    if not output.strip():
        return False
    return ssid.casefold() in output.casefold()


def _set_private_network():
    if os.name != "nt":
        return
    script = (
        "Get-NetConnectionProfile | Where-Object { "
        "$_.InterfaceAlias -match 'wlan|wi-fi|wifi|无线' } | "
        "ForEach-Object { Set-NetConnectionProfile -InterfaceIndex "
        "$_.InterfaceIndex -NetworkCategory Private -ErrorAction SilentlyContinue }"
    )
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        timeout=10,
        creationflags=_creationflags(),
    )


def _install_profile(ssid, password):
    # Re-adding an existing profile fails on Windows ("already exists ... and
    # cannot be overwritten"), so a profile that is already provisioned is a
    # success and must be reused instead of treated as a configuration error.
    if _profile_exists(ssid):
        return True

    ssid_xml = html.escape(ssid)
    password_xml = html.escape(password)
    ssid_hex = ssid.encode("utf-8").hex().upper()
    profile = f"""<?xml version="1.0"?>
<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
  <name>{ssid_xml}</name>
  <SSIDConfig><SSID><hex>{ssid_hex}</hex><name>{ssid_xml}</name></SSID></SSIDConfig>
  <connectionType>ESS</connectionType>
  <connectionMode>auto</connectionMode>
  <MSM><security>
    <authEncryption><authentication>WPA2PSK</authentication><encryption>AES</encryption><useOneX>false</useOneX></authEncryption>
    <sharedKey><keyType>passPhrase</keyType><protected>false</protected><keyMaterial>{password_xml}</keyMaterial></sharedKey>
  </security></MSM>
</WLANProfile>"""
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".xml", encoding="utf-8", delete=False) as handle:
            handle.write(profile)
            temp_path = Path(handle.name)
        if _run_netsh("add", "profile", f"filename={temp_path}", "user=current"):
            return True
        # The profile may have appeared between the check above and this call.
        return _profile_exists(ssid)
    finally:
        if temp_path:
            temp_path.unlink(missing_ok=True)


def _save_ssid(ssid):
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps({"ssid": ssid}, ensure_ascii=False), encoding="utf-8")


def _load_ssid():
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8")).get("ssid", "").strip()
    except (OSError, ValueError, TypeError):
        return ""


def windows_wifi_network(ssid=""):
    """Return the IPv4 route of the active Windows Wi-Fi profile.

    PowerShell networking objects are used instead of parsing localized
    ``ipconfig`` output.  The command is static; SSID matching happens in
    Python so hotspot names can never become shell input.
    """
    if os.name != "nt":
        return {}
    script = (
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
        "Get-NetConnectionProfile | ForEach-Object { "
        "$p=$_; "
        "$ip=(Get-NetIPAddress -InterfaceIndex $p.InterfaceIndex -AddressFamily IPv4 "
        "-ErrorAction SilentlyContinue | Where-Object {$_.IPAddress -notlike '169.254.*'} | "
        "Select-Object -First 1).IPAddress; "
        "$gw=(Get-NetRoute -InterfaceIndex $p.InterfaceIndex -DestinationPrefix '0.0.0.0/0' "
        "-ErrorAction SilentlyContinue | Sort-Object RouteMetric | Select-Object -First 1).NextHop; "
        "[PSCustomObject]@{Name=$p.Name;InterfaceAlias=$p.InterfaceAlias;"
        "InterfaceIndex=$p.InterfaceIndex;IPv4Address=$ip;Gateway=$gw} "
        "} | ConvertTo-Json -Compress"
    )
    payload = _powershell_json(script)
    if not payload:
        return {}
    profiles = payload if isinstance(payload, list) else [payload]
    profiles = [item for item in profiles if isinstance(item, dict) and item.get("IPv4Address")]
    wanted = str(ssid or "").strip().casefold()
    if wanted:
        for item in profiles:
            name = str(item.get("Name") or "").strip().casefold()
            if name == wanted or name.startswith(wanted):
                return item
    # A Wi-Fi profile without internet can be renamed by Windows. Prefer the
    # WLAN adapter before falling back to another connected interface.
    for item in profiles:
        alias = str(item.get("InterfaceAlias") or "").casefold()
        if any(word in alias for word in ("wlan", "wi-fi", "wifi", "无线")):
            return item
    return profiles[0] if profiles else {}


def hotspot_status():
    configured = _load_ssid() or DEFAULT_SSID
    output = _netsh_output("show", "interfaces")
    match = re.search(r"^\s*SSID\s*:\s*(.+?)\s*$", output, re.MULTILINE)
    current = match.group(1).strip() if match else ""
    network = windows_wifi_network(configured)
    adapter = wifi_adapter_state()
    return {
        "configured": True,
        "ssid": configured,
        "current_ssid": current,
        "connected": bool(configured and current == configured),
        "interface_ip": network.get("IPv4Address", ""),
        "gateway": network.get("Gateway", ""),
        "interface_alias": network.get("InterfaceAlias", ""),
        "adapter_present": adapter.get("present", False),
        "adapter_enabled": adapter.get("enabled", False),
    }


def connect_hotspot(ssid="", password=""):
    ssid = str(ssid or "").strip()
    password = str(password or "").strip()
    if ssid or password:
        if not ssid or len(password) < 8:
            return {"ok": False, "requires_configuration": True, "error": "热点名称不能为空，密码至少 8 位"}
        if not _install_profile(ssid, password):
            return {"ok": False, "error": "Windows 无法写入热点配置，请以管理员身份运行系统"}
        _save_ssid(ssid)
    else:
        ssid = _load_ssid() or DEFAULT_SSID
        if not _load_ssid():
            if not _install_profile(ssid, DEFAULT_PASSWORD):
                return {"ok": False, "error": "Windows 无法写入热点配置，请以管理员身份运行系统"}
            _save_ssid(ssid)

    adapter = wifi_adapter_state()
    if adapter.get("present") is False:
        return {"ok": False, "error": "电脑没有检测到无线网卡"}
    if adapter.get("enabled") is False:
        return {"ok": False, "error": "电脑无线网卡已禁用，请先开启 WLAN"}

    for _ in range(4):
        if _run_netsh("connect", f"name={ssid}", f"ssid={ssid}"):
            _set_private_network()
            return {"ok": True, "ssid": ssid, "message": f"已连接遥控器热点 {ssid}"}
        time.sleep(1.5)

    visible = _hotspot_visible(ssid)
    if visible is False:
        return {"ok": False, "error": f"没有搜索到热点 {ssid}，请确认遥控器热点已经开启"}
    if visible is True:
        return {"ok": False, "error": f"已找到热点 {ssid}，但连接失败，请在 Windows 网络列表里重试"}
    return {"ok": False, "error": f"连接 {ssid} 失败，请确认遥控器热点已开启后重试"}


def main():
    ssid = _load_ssid() or DEFAULT_SSID
    if not ssid:
        print("首次使用：请输入安卓端显示的热点名称和密码。")
        ssid = input("热点名称: ").strip()
        password = getpass.getpass("热点密码: ").strip()
        if not ssid or len(password) < 8:
            print("热点名称不能为空，WPA2 密码至少需要 8 位。")
            return 2
        if not _install_profile(ssid, password):
            print("Windows Wi-Fi 配置写入失败。请确认电脑有无线网卡并已开启 WLAN。")
            return 1
        _save_ssid(ssid)

    print(f"正在连接遥控器热点：{ssid}")
    if not _run_netsh("connect", f"name={ssid}", f"ssid={ssid}"):
        print("连接请求失败。若安卓热点凭据已变化，请删除 data_runtime/hotspot_profile.json 后重新配置。")
        return 1
    print("连接请求已发送；Windows 将在热点可见后自动完成连接。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
