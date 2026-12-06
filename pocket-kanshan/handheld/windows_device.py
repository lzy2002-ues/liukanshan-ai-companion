import ctypes
import os
import re
import subprocess

from fastapi import HTTPException


def wlan(*args: str) -> str:
    try:
        result = subprocess.run(["netsh", "wlan", *args], capture_output=True, timeout=10,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(503, "无法读取 Windows 无线网卡。") from exc
    if result.returncode:
        raise HTTPException(503, "无线操作失败，请检查 Wi-Fi 开关、位置权限和系统网络设置。")
    try:
        return result.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return result.stdout.decode(f"cp{ctypes.windll.kernel32.GetOEMCP()}", errors="replace")


def wifi_state():
    current = re.search(r"(?m)^\s*SSID\s*:\s*([^\r\n]+)", wlan("show", "interfaces"))
    visible = re.findall(r"(?m)^\s*SSID\s+\d+\s*:[ \t]*([^\r\n]*)", wlan("show", "networks"))
    profiles = set(re.findall(r"(?im)^\s*(?:All User Profile|Current User Profile|所有用户配置文件|当前用户配置文件)\s*:\s*([^\r\n]+)", wlan("show", "profiles")))
    return {"ssid": current[1].strip() if current else "",
            "networks": [{"name": name, "saved": name in profiles} for name in dict.fromkeys(s.strip() for s in visible if s.strip())]}


def connect_wifi(name: str):
    network = next((n for n in wifi_state()["networks"] if n["name"] == name), None)
    if network is None:
        raise HTTPException(409, "这个网络已不在扫描列表中，请重新扫描。")
    if network["saved"]:
        wlan("connect", "name=" + name, "ssid=" + name)
        return {"message": "已向 Windows 请求连接，请稍候查看当前网络。"}
    os.startfile("ms-availablenetworks:")
    return {"message": "请在 Windows 无线网络面板中选择该网络并完成验证。"}


def speaker(level: int | None = None):
    import comtypes
    from pycaw.pycaw import AudioUtilities
    comtypes.CoInitialize()
    try:
        endpoint = AudioUtilities.GetSpeakers().EndpointVolume
        if level is not None:
            endpoint.SetMasterVolumeLevelScalar(level / 100, None)
        return {"volume": round(endpoint.GetMasterVolumeLevelScalar() * 100), "muted": bool(endpoint.GetMute())}
    except (AttributeError, OSError) as exc:
        raise HTTPException(503, "Windows 当前没有可用的扬声器。") from exc
    finally:
        comtypes.CoUninitialize()
