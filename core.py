# -*- coding: utf-8 -*-
"""PhoneRemote 核心公共模块。

包含 GUI 主程序与后台守护共用的能力：
- 路径与配置（config.json 与本机无关，首次运行自动生成）
- 工具链定位（项目内 tools/ 目录、PATH）与 scrcpy / 剪贴板助手的在线获取
- Windows 开机自启（登录启动项）
- 后台守护进程的启动、停止与状态查询
- Win32 剪贴板读写（纯标准库 ctypes）

本项目面向 Windows 10/11，适配任意可通过 ADB 调试的 Android 手机。
"""

from __future__ import annotations

import copy
import ctypes
import glob
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime

APP_NAME = "PhoneRemote"
APP_VERSION = "2.1.5"
PROJECT_REPO = "klwmx/PhoneRemote"  # 用于在线检查更新（fork 后可改为自己的仓库）

# 关闭 adb server 的 mDNS 自动发现扫描（ADB_MDNS=0 由本进程传给所有 adb 子进程）。
# adb server 的 mDNS 后台扫描在部分无线环境下会造成 scrcpy 投屏周期性卡顿；
# 本程序连接与配对均为手动填写 IP:端口，不依赖 mDNS 自动发现，默认关闭。
# 注意：对本程序启动之前就已存在的 adb server 不生效，重启电脑或重启 adb 后生效。
os.environ.setdefault("ADB_MDNS", "0")

if getattr(sys, "frozen", False):
    # PyInstaller 打包后的 exe：配置、日志与工具链放在 exe 同级目录
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
LOG_DIR = os.path.join(APP_DIR, "logs")
TOOLS_DIR = os.path.join(APP_DIR, "tools")
VENDOR_DIR = os.path.join(APP_DIR, "vendor")
RECORD_DIR = os.path.join(LOG_DIR, "recordings")
SHOT_DIR = os.path.join(LOG_DIR, "screenshots")
SNACK_DIR = os.path.join(LOG_DIR, "snapshots")

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# 在线获取工具链时使用的版本与下载源（镜像优先，GitHub 直连兜底）
SCRCPY_VERSION = "v5.2"
ADB_CLIP_VERSION = "v0.0.3"
SCRCPY_REPO = "Genymobile/scrcpy"
ADB_CLIP_REPO = "polygraphene/adb-clip"

# 内置官方发布资产的 SHA256（取自 GitHub Release asset digest）。
# 镜像仅用于传输加速，完整性以此固定值为准，避免镜像同时替换安装包与校验文件。
SCRCPY_SHA256 = {
    "scrcpy-win64-v5.2.zip": "f5f70ed1f7fa09577f1b6d79743623bfd52f325c5e4d3c37eec6771d8234e0fa",
    "scrcpy-win32-v5.2.zip": "4b2b02cf94ff2d8357bd68def2316c613c68ec0229612bbce76253c246129a56",
}
ADB_CLIP_SHA256 = {
    "clip.jar": "59cb16fabeddcb7a0b5835ce4b8223d4520057334acd2e19b06994342db65fd1",
    "clip": "07ca1a86c839d27ef34a133e65cd4c055f472c1fce29097b798af8b3281fd861",
}
GITHUB_BASES = [
    "https://gh-proxy.com/https://github.com",
    "https://ghproxy.net/https://github.com",
    "https://ghfast.top/https://github.com",
    "https://github.com",
]

DEFAULT_CONFIG = {
    # 连接
    "serial": "",
    "wifi_ip": "",
    "wifi_port": 5555,
    "last_wifi_addr": "",
    "prefer_wifi": True,
    # scrcpy 画面与行为
    "max_size": 1080,
    "max_fps": 30,
    "video_bit_rate": "4M",
    "video_codec": "auto",          # auto | h264 | h265
    "no_audio": True,
    "turn_screen_off": False,
    "show_touches": True,
    "legacy_paste": False,
    "clipboard_autosync": True,
    "record_on_start": False,
    "adaptive_bitrate": True,       # 网络差时自动降码率，恢复后自动升回
    # 守护
    "watchdog_enabled": True,
    "watchdog_interval": 10,        # 秒，最小 5
    "auto_tcpip_cooldown": 300,    # 无线断开后经 USB 自动开启 5555 的冷却秒数（防频繁重启 adbd）
    "auto_relaunch_scrcpy": False,
    # 多设备记忆：[{"addr": "192.168.1.50:5555", "model": "BON_AL00", "serial": "..."}]
    "saved_devices": [],
    # 界面体验
    "minimize_to_tray": True,       # 关闭主窗口时最小化到系统托盘
    "onboarding_done": False,       # 是否已看过首次运行引导
    # 文件
    "push_target": "/sdcard/Download/",
    "remote_path": "/sdcard/Download/",
    "last_local_dir": "",
    # 高级（一般无需修改）
    "adb_override": "",
    "tool_dir": "",
    "vendor_dir": "",
}


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def safe_int(value, default: int, minimum: int | None = None) -> int:
    """容错整数读取：非法或空值回退 default，低于 minimum 时钳制到 minimum。"""
    try:
        if isinstance(value, bool) or value is None:
            raise ValueError("invalid int")
        if isinstance(value, (int, float)):
            iv = int(value)
        else:
            iv = int(str(value).strip())
    except Exception:
        iv = int(default)
    if minimum is not None and iv < minimum:
        iv = minimum
    return iv


def safe_float(value, default: float) -> float:
    """容错浮点读取：非法或空值回退 default。"""
    try:
        if isinstance(value, bool) or value is None:
            raise ValueError("invalid float")
        return float(str(value).strip())
    except Exception:
        return float(default)


# ---------------------------------------------------------------------------
# RTT 测量（网络质量检测）
# ---------------------------------------------------------------------------
_PING_RTT_RE = re.compile(r"(?:平均|Average|时间|time)\s*[=<]?\s*(\d+)\s*ms", re.IGNORECASE)


def parse_ping_output(text: str) -> float | None:
    """从 Windows ping 输出解析往返延迟（毫秒）；无匹配返回 None。"""
    m = _PING_RTT_RE.search(str(text or ""))
    return float(m.group(1)) if m else None


def ping_rtt(ip: str, timeout_ms: int = 1500) -> float | None:
    """对目标 IP 发送一次 ping 并解析往返延迟（毫秒）；失败返回 None。"""
    try:
        p = subprocess.run(
            ["ping", "-n", "1", "-w", str(safe_int(timeout_ms, 1500, 1)), ip],
            capture_output=True, timeout=3, creationflags=NO_WINDOW,
        )
    except Exception:
        return None
    raw = p.stdout or b""
    # Windows 中文系统 ping 输出为 GBK 编码，包含"平均"等关键字
    try:
        text = raw.decode("gbk")
    except (UnicodeDecodeError, LookupError):
        text = raw.decode("utf-8", errors="replace")
    return parse_ping_output(text)


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
def _read_config_from_disk() -> dict:
    """读取磁盘上的现有配置；文件不存在或损坏时返回空字典（仅内部合并用）。"""
    if not os.path.exists(CONFIG_PATH):
        return {}
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_config() -> dict:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg.update(data)
        except Exception as e:  # 配置损坏时回退默认值
            print(f"[config] 读取失败，使用默认配置: {e}")
    return cfg


def save_config(cfg: dict, base: dict | None = None) -> dict:
    """原子写回配置，返回实际写入的合并结果。

    - base 不为 None 时做扁平三方合并：本地相对 base 未改动、但磁盘已被其它进程
      （如后台守护）更新的字段，保留磁盘的新值；本地改动优先。
    - 以 "_" 开头的运行态字段（如守护的自动 tcpip 冷却时间戳）在缺少时从磁盘保留，
      避免界面用旧快照保存配置时抹掉守护状态。
    - 临时文件名带 PID/线程号并在 replace 冲突时短暂重试，避免 GUI 与守护同时保存时
      共用 config.json.tmp 造成半截文件。
    """
    result = dict(cfg)
    disk = _read_config_from_disk()
    if base is not None:
        for k, v in disk.items():
            if k in result and k in base and result[k] == base[k] and v != base[k]:
                result[k] = v
    for k, v in disk.items():
        if str(k).startswith("_") and k not in result:
            result[k] = v

    tmp = f"{CONFIG_PATH}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        last_err: Exception | None = None
        for attempt in range(5):
            try:
                os.replace(tmp, CONFIG_PATH)
                last_err = None
                break
            except PermissionError as e:
                last_err = e
                time.sleep(0.05 * (attempt + 1))
        if last_err is not None:
            raise last_err
    except Exception as e:
        print(f"[config] 保存失败: {e}")
        try:
            os.remove(tmp)
        except Exception:
            pass
    return result


def ensure_log_dirs() -> None:
    for d in (LOG_DIR, RECORD_DIR, SHOT_DIR, SNACK_DIR):
        try:
            os.makedirs(d, exist_ok=True)
        except Exception:
            pass


LOG_MAX_BYTES = 2 * 1024 * 1024  # 单个日志文件超过 2MB 时滚动，保留 .1 / .2 两份历史


def append_log_line(path: str, line: str, max_bytes: int = LOG_MAX_BYTES, backups: int = 2) -> None:
    """追加一行日志到文件；超过 max_bytes 时轮转为 .1/.2 备份，避免日志无限增长。"""
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        try:
            if os.path.isfile(path) and os.path.getsize(path) >= max_bytes:
                for i in range(backups, 1, -1):
                    src = f"{path}.{i - 1}"
                    dst = f"{path}.{i}"
                    if os.path.isfile(src):
                        if os.path.isfile(dst):
                            os.remove(dst)
                        os.replace(src, dst)
                b1 = f"{path}.1"
                if os.path.isfile(b1):
                    os.remove(b1)
                os.replace(path, b1)
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as f:
            f.write(line.rstrip("\n") + "\n")
    except Exception:
        pass


def export_config(cfg: dict, path: str) -> None:
    """导出配置到 JSON 文件（去掉以下划线开头的内部运行状态字段）。"""
    data = {k: v for k, v in cfg.items() if not str(k).startswith("_")}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def import_config(path: str) -> dict:
    """读取配置 JSON 并与默认配置合并；格式非法时抛出 ValueError。"""
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("配置文件内容不是 JSON 对象")
    merged = dict(DEFAULT_CONFIG)
    merged.update({k: v for k, v in data.items() if isinstance(k, str) and not k.startswith("_")})
    return merged


# ---------------------------------------------------------------------------
# 多设备记忆（saved_devices）
# ---------------------------------------------------------------------------
def parse_addr(addr: str) -> tuple[str, int]:
    """把 'IP:端口' 解析为 (IP, 端口)，端口非法或缺省时回退 5555。"""
    addr = str(addr or "").strip()
    if ":" in addr:
        host, _, p = addr.rpartition(":")
        if host and str(p).isdigit():
            return host, int(p)
    return addr, 5555


def set_active_addr(cfg: dict, addr: str) -> None:
    """把某个无线地址设为当前活动设备（同步 serial / wifi_ip / last_wifi_addr）。"""
    addr = str(addr or "").strip()
    host, port = parse_addr(addr)
    cfg["wifi_ip"] = host
    cfg["wifi_port"] = port
    cfg["last_wifi_addr"] = addr
    cfg["serial"] = addr


def saved_devices(cfg: dict) -> list[dict]:
    """返回规范化后的已保存设备列表；旧配置没有该字段时把当前记忆地址视为一台设备。"""
    raw = cfg.get("saved_devices")
    out: list[dict] = []
    seen: set[str] = set()
    if isinstance(raw, list):
        for it in raw:
            if isinstance(it, dict):
                addr = str(it.get("addr") or "").strip()
                if addr and addr not in seen:
                    seen.add(addr)
                    out.append({"addr": addr,
                                "model": str(it.get("model") or "").strip(),
                                "serial": str(it.get("serial") or "").strip()})
    if not out:
        addr = str(cfg.get("last_wifi_addr") or "").strip()
        if not addr and cfg.get("wifi_ip"):
            addr = f"{cfg['wifi_ip']}:{cfg.get('wifi_port', 5555)}"
        if addr:
            out.append({"addr": addr, "model": "", "serial": ""})
    return out


def remember_device(cfg: dict, addr: str, model: str = "", serial: str = "") -> list[dict]:
    """新增或更新一台已保存设备（按 addr 去重）并写回 cfg["saved_devices"]。"""
    addr = str(addr or "").strip()
    items = saved_devices(cfg)
    if addr:
        found = next((it for it in items if it["addr"] == addr), None)
        if found:
            if model:
                found["model"] = str(model).strip()
            if serial:
                found["serial"] = str(serial).strip()
        else:
            items.append({"addr": addr, "model": str(model or "").strip(),
                          "serial": str(serial or "").strip()})
    cfg["saved_devices"] = items
    return items


def forget_device(cfg: dict, addr: str) -> list[dict]:
    """从已保存设备列表中删除指定地址并写回 cfg["saved_devices"]。"""
    addr = str(addr or "").strip()
    items = [it for it in saved_devices(cfg) if it["addr"] != addr]
    cfg["saved_devices"] = items
    if not items:
        # 列表已空时同步清掉旧式单地址字段，否则 saved_devices() 的兼容回退会把它重新变回一台设备
        cfg["last_wifi_addr"] = ""
        cfg["wifi_ip"] = ""
        cfg["serial"] = ""
    return items


# ---------------------------------------------------------------------------
# 工具链定位
# ---------------------------------------------------------------------------
def tool_roots(cfg: dict) -> list[str]:
    roots = []
    custom = str(cfg.get("tool_dir") or "").strip()
    if custom and os.path.isdir(custom):
        roots.append(custom)
    roots.append(APP_DIR)
    out: list[str] = []
    for r in roots:
        if r not in out:
            out.append(r)
    return out


def _first_existing(patterns: list[str]) -> str | None:
    for pat in patterns:
        hits = sorted(glob.glob(pat), reverse=True)
        for h in hits:
            if os.path.isfile(h):
                return h
    return None


def _tool_patterns(roots: list[str], exe: str) -> list[str]:
    pats: list[str] = []
    for r in roots:
        pats += [
            os.path.join(r, "tools", "scrcpy-win*", exe),
            os.path.join(r, "scrcpy", "scrcpy-win*", exe),
            os.path.join(r, "tools", exe),
            os.path.join(r, "tools", "platform-tools", exe),
            os.path.join(r, exe),
        ]
    return pats


def find_adb(cfg: dict) -> str | None:
    override = str(cfg.get("adb_override") or "").strip()
    if override and os.path.isfile(override):
        return override
    found = _first_existing(_tool_patterns(tool_roots(cfg), "adb.exe"))
    return found or shutil.which("adb")


def find_scrcpy(cfg: dict) -> str | None:
    found = _first_existing(_tool_patterns(tool_roots(cfg), "scrcpy.exe"))
    return found or shutil.which("scrcpy")


def vendor_paths(cfg: dict) -> tuple[str, str]:
    """返回本地剪贴板助手（clip.jar, clip）路径；不存在时返回默认期望路径。"""
    dirs = []
    custom = str(cfg.get("vendor_dir") or "").strip()
    if custom:
        dirs.append(custom)
    dirs.append(VENDOR_DIR)
    for r in tool_roots(cfg)[:1]:
        dirs.append(os.path.join(r, "vendor"))
    for d in dirs:
        jar = os.path.join(d, "clip.jar")
        script = os.path.join(d, "clip")
        if os.path.isfile(jar) and os.path.isfile(script):
            return jar, script
    return os.path.join(VENDOR_DIR, "clip.jar"), os.path.join(VENDOR_DIR, "clip")


def scrcpy_asset_name() -> str:
    bits = 64 if sys.maxsize > 2 ** 32 else 32
    return f"scrcpy-win{bits}-{SCRCPY_VERSION}.zip"


def build_scrcpy_args(scrcpy: str, serial: str, cfg: dict, title: str = APP_NAME,
                      read_only: bool = False, record_path: str | None = None) -> list[str]:
    def _int(key: str, default: int) -> int:
        try:
            return int(cfg.get(key, default))
        except Exception:
            return default

    args = [
        scrcpy,
        "--serial", serial,
        "--window-title", title or APP_NAME,
        "--max-size", str(_int("max_size", 1080)),
        "--max-fps", str(_int("max_fps", 30)),
        "--video-bit-rate", str(cfg.get("video_bit_rate") or "4M"),
    ]
    if not cfg.get("clipboard_autosync", True):
        args.append("--no-clipboard-autosync")
    if cfg.get("no_audio", True):
        args.append("--no-audio")
    if cfg.get("show_touches", True):
        args.append("--show-touches")
    if cfg.get("turn_screen_off", False):
        args.append("--turn-screen-off")
    if cfg.get("legacy_paste", False):
        args.append("--legacy-paste")
    codec = str(cfg.get("video_codec") or "auto").lower()
    if codec in ("h264", "h265"):
        args.append("--video-codec=" + codec)
    if read_only:
        args.append("--no-control")
    if record_path:
        args.append("--record=" + record_path)
    return args


# ---------------------------------------------------------------------------
# Win32 剪贴板
# ---------------------------------------------------------------------------
class WinClipboard:
    """纯标准库 Win32 剪贴板读写（CF_UNICODETEXT）。"""

    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002

    @classmethod
    def get_text(cls) -> str:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_bool
        opened = False
        for _ in range(4):
            if user32.OpenClipboard(None):
                opened = True
                break
            time.sleep(0.05)
        if not opened:
            return ""
        try:
            user32.IsClipboardFormatAvailable.argtypes = [ctypes.c_uint]
            if not user32.IsClipboardFormatAvailable(cls.CF_UNICODETEXT):
                return ""
            user32.GetClipboardData.argtypes = [ctypes.c_uint]
            user32.GetClipboardData.restype = ctypes.c_void_p
            h = user32.GetClipboardData(cls.CF_UNICODETEXT)
            if not h:
                return ""
            kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
            kernel32.GlobalLock.restype = ctypes.c_void_p
            kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
            ptr = kernel32.GlobalLock(h)
            if not ptr:
                return ""
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(h)
        finally:
            user32.CloseClipboard()

    @classmethod
    def set_text(cls, text: str) -> bool:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        user32.EmptyClipboard.argtypes = []
        user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        user32.SetClipboardData.restype = ctypes.c_void_p

        data = (text + "\0").encode("utf-16-le")
        h = kernel32.GlobalAlloc(cls.GMEM_MOVEABLE, len(data))
        if not h:
            return False
        ptr = kernel32.GlobalLock(h)
        if not ptr:
            kernel32.GlobalFree(h)
            return False
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(h)
        if not user32.OpenClipboard(None):
            kernel32.GlobalFree(h)
            return False
        try:
            user32.EmptyClipboard()
            if not user32.SetClipboardData(cls.CF_UNICODETEXT, h):
                kernel32.GlobalFree(h)
                return False
            return True
        finally:
            user32.CloseClipboard()


# ---------------------------------------------------------------------------
# 开机自启（当前用户登录启动项）
# ---------------------------------------------------------------------------
AUTOSTART_FILE = "PhoneRemoteWatchdog.bat"


def startup_dir() -> str:
    appdata = os.environ.get("APPDATA", "")
    return os.path.join(appdata, r"Microsoft\Windows\Start Menu\Programs\Startup")


def autostart_path() -> str:
    return os.path.join(startup_dir(), AUTOSTART_FILE)


def autostart_installed() -> bool:
    return os.path.isfile(autostart_path())


def _console_python(exe: str) -> str:
    return exe


def _windowed_python() -> str:
    """优先使用 pythonw.exe（无控制台窗口）。"""
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return pyw if os.path.isfile(pyw) else exe


def watchdog_command() -> list[str]:
    """返回后台守护启动命令：exe 版复用自身 --watchdog，源码版使用 pythonw 运行 watchdog.py。"""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--watchdog"]
    return [_windowed_python(), os.path.join(APP_DIR, "watchdog.py")]


def _write_batch(path: str, text: str) -> None:
    """以 cmd 可正确解析的编码写入批处理（含非 ASCII 路径时用系统 ANSI 代码页）。"""
    data = text.replace("\r\n", "\n").replace("\n", "\r\n")
    try:
        raw = data.encode("ascii")
    except UnicodeEncodeError:
        raw = data.encode("mbcs", errors="replace")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(raw)


def install_autostart() -> tuple[bool, str]:
    """写入当前用户登录启动项，返回 (是否成功, 启动项路径或错误信息)。"""
    try:
        content = (
            "@echo off\n"
            "rem PhoneRemote wireless watchdog - generated by the app, safe to delete\n"
        )
        if getattr(sys, "frozen", False):
            content += f'start "" "{sys.executable}" --watchdog\n'
        else:
            exe = _windowed_python()
            script = os.path.join(APP_DIR, "watchdog.py")
            content += f'start "" "{exe}" "{script}"\n'
        path = autostart_path()
        _write_batch(path, content)
        return True, path
    except Exception as e:
        return False, str(e)


def remove_autostart() -> tuple[bool, str]:
    path = autostart_path()
    try:
        if os.path.isfile(path):
            os.remove(path)
        return True, path
    except Exception as e:
        return False, str(e)


# ---------------------------------------------------------------------------
# 后台守护进程管理
# ---------------------------------------------------------------------------
WATCHDOG_PID_FILE = os.path.join(LOG_DIR, "watchdog.pid")
SCRCPY_DAEMON_PID_FILE = os.path.join(LOG_DIR, "scrcpydaemon.pid")


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        h = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        kernel32.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def terminate_pid(pid: int) -> bool:
    if os.name == "nt":
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        h = kernel32.OpenProcess(0x0001, False, int(pid))  # PROCESS_TERMINATE
        if not h:
            return False
        ok = kernel32.TerminateProcess(h, 0)
        kernel32.CloseHandle(h)
        return bool(ok)
    try:
        os.kill(pid, 15)
        return True
    except Exception:
        return False


def process_create_time(pid: int) -> float | None:
    """返回进程创建时间（Unix 秒）；失败或非 Windows 返回 None。"""
    if os.name != "nt":
        return None
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.c_void_p] * 4
        kernel32.GetProcessTimes.restype = ctypes.c_bool
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        h = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]

        ct, et, kt, ut = FILETIME(), FILETIME(), FILETIME(), FILETIME()
        try:
            if not kernel32.GetProcessTimes(h, ctypes.byref(ct), ctypes.byref(et),
                                            ctypes.byref(kt), ctypes.byref(ut)):
                return None
            ticks = (ct.dwHighDateTime << 32) | ct.dwLowDateTime
            return ticks / 1e7 - 11644473600.0
        finally:
            kernel32.CloseHandle(h)
    except Exception:
        return None


def process_image_name(pid: int) -> str:
    """返回进程映像文件名（如 pythonw.exe）；失败返回空字符串。"""
    if os.name != "nt":
        return ""
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)]
        kernel32.QueryFullProcessImageNameW.restype = ctypes.c_bool
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        h = kernel32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_ulong(len(buf))
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value)
        finally:
            kernel32.CloseHandle(h)
    except Exception:
        pass
    return ""


def write_pid_file(path: str, pid: int | None = None) -> None:
    """写入 PID 文件：第一行 PID，第二行进程创建时间（用于防 PID 复用误判）。"""
    pid = os.getpid() if pid is None else int(pid)
    stamp = process_create_time(pid)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(str(pid) + "\n")
        f.write(("" if stamp is None else f"{stamp:.3f}") + "\n")


def _read_pid_info(path: str) -> tuple[int, float | None]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = [ln.strip() for ln in f.read().splitlines() if ln.strip()]
        if not lines:
            return -1, None
        pid = int(lines[0])
        stamp = float(lines[1]) if len(lines) > 1 else None
        return pid, stamp
    except Exception:
        return -1, None


def _read_pid_file(path: str) -> int:
    return _read_pid_info(path)[0]


# 兼容旧版纯 PID 文件：进程映像在这些名称内才认为是本项目的守护进程
_PID_IMAGE_ALLOWLIST = {"python.exe", "pythonw.exe", "phoneremote.exe"}


def pid_file_alive(path: str) -> tuple[bool, int]:
    """校验 PID 文件对应进程是否仍存活且身份匹配，避免重启后 PID 复用误判。"""
    pid, stamp = _read_pid_info(path)
    if pid <= 0 or not pid_alive(pid):
        return False, 0
    if os.name == "nt":
        if stamp is not None:
            ct = process_create_time(pid)
            if ct is None or abs(ct - stamp) > 2.0:
                return False, 0
        else:
            img = process_image_name(pid).lower()
            if img and img not in _PID_IMAGE_ALLOWLIST:
                return False, 0
    return True, pid


def watchdog_status() -> tuple[bool, int]:
    """返回 (后台守护是否在运行, PID)。"""
    return pid_file_alive(WATCHDOG_PID_FILE)


def start_watchdog() -> tuple[bool, str]:
    """以无界面方式启动后台守护，返回 (是否已启动/已在运行, 说明)。"""
    running, pid = watchdog_status()
    if running:
        return True, f"后台守护已在运行 (PID {pid})"
    cmd = watchdog_command()
    if not getattr(sys, "frozen", False):
        script = os.path.join(APP_DIR, "watchdog.py")
        if not os.path.isfile(script):
            return False, "未找到 watchdog.py"
    try:
        flags = 0
        if os.name == "nt":
            flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
                     | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                     | NO_WINDOW)
        kwargs = dict(cwd=APP_DIR, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                      stderr=subprocess.DEVNULL, close_fds=True)
        if os.name == "nt":
            kwargs["creationflags"] = flags
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen(cmd, **kwargs)
    except Exception as e:
        return False, f"启动失败: {e}"
    # 等待守护写入 PID 文件：源码版启动快（约 3 秒）；单文件 exe 冷启动需先自解压运行时，
    # 首次或杀毒扫描时可能超过 10 秒，因此放宽等待时间避免误报启动失败。
    wait_seconds = 20.0 if getattr(sys, "frozen", False) else 3.0
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        running, pid = watchdog_status()
        if running:
            return True, f"后台守护已启动 (PID {pid})"
        time.sleep(0.15)
    return False, "启动超时：未检测到守护 PID，请查看 logs/watchdog.log"


def stop_watchdog(timeout: float = 4.0) -> tuple[bool, str]:
    """停止后台守护，返回 (是否成功, 说明)。"""
    running, pid = watchdog_status()
    if not running:
        try:
            if os.path.isfile(WATCHDOG_PID_FILE):
                os.remove(WATCHDOG_PID_FILE)
        except Exception:
            pass
        return True, "后台守护未在运行"
    terminate_pid(pid)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not pid_alive(pid):
            break
        time.sleep(0.1)
    try:
        if os.path.isfile(WATCHDOG_PID_FILE):
            os.remove(WATCHDOG_PID_FILE)
    except Exception:
        pass
    if pid_alive(pid):
        return False, f"未能停止后台守护 (PID {pid})"
    return True, f"后台守护已停止 (PID {pid})"


# ---------------------------------------------------------------------------
# 在线获取工具链（scrcpy / adb-clip）
# ---------------------------------------------------------------------------
class DownloadError(RuntimeError):
    pass


def _url_bases() -> list[str]:
    return list(GITHUB_BASES)


def _download_to(urls: list[str], dest: str, progress_cb=None, timeout: float = 20.0,
                 log=None, cancel_flag=None) -> str:
    """依次尝试 URL 列表下载到 dest，返回成功的 URL；全部失败抛出 DownloadError。"""
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    part = dest + ".part"
    errors: list[str] = []
    for url in urls:
        if cancel_flag is not None and cancel_flag.is_set():
            raise DownloadError("已取消")
        try:
            if log:
                log(f"尝试下载: {url}")
            req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                total = int(resp.headers.get("Content-Length") or 0)
                done = 0
                last_report = 0.0
                with open(part, "wb") as f:
                    while True:
                        if cancel_flag is not None and cancel_flag.is_set():
                            raise DownloadError("已取消")
                        chunk = resp.read(64 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        if progress_cb and (time.time() - last_report > 0.15 or done == total):
                            last_report = time.time()
                            progress_cb(done, total)
            if os.path.getsize(part) <= 0:
                raise DownloadError("下载内容为空")
            os.replace(part, dest)
            if progress_cb:
                progress_cb(os.path.getsize(dest), os.path.getsize(dest))
            return url
        except DownloadError as e:
            errors.append(f"{url} -> {e}")
            try:
                os.remove(part)
            except Exception:
                pass
            if cancel_flag is not None and cancel_flag.is_set():
                raise
        except Exception as e:
            errors.append(f"{url} -> {e}")
            try:
                os.remove(part)
            except Exception:
                pass
    raise DownloadError("全部下载源均失败：\n" + "\n".join(errors[-4:]))


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _fetch_text(urls: list[str], timeout: float = 12.0) -> str | None:
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except Exception:
            continue
    return None


def download_scrcpy(cfg: dict, progress_cb=None, log=None, cancel_flag=None) -> str:
    """下载并解压官方 scrcpy 到 tools/，返回 scrcpy.exe 路径。"""
    os.makedirs(TOOLS_DIR, exist_ok=True)
    asset = scrcpy_asset_name()
    base_path = f"{SCRCPY_REPO}/releases/download/{SCRCPY_VERSION}"
    zip_urls = [f"{b}/{base_path}/{asset}" for b in _url_bases()]
    sums_urls = [f"{b}/{base_path}/SHA256SUMS.txt" for b in _url_bases()]

    if log:
        log(f"开始获取 scrcpy {SCRCPY_VERSION}（{asset}）")
    zip_path = os.path.join(TOOLS_DIR, asset)
    _download_to(zip_urls, zip_path, progress_cb=progress_cb, log=log, cancel_flag=cancel_flag)

    # 优先使用内置固定校验和（不可被镜像篡改）；未内置的资产才回退到官方 SHA256SUMS
    expected = SCRCPY_SHA256.get(asset)
    if not expected:
        sums = _fetch_text(sums_urls)
        if sums:
            for line in sums.splitlines():
                parts = line.strip().split()
                if len(parts) >= 2 and parts[-1].lstrip("*") == asset and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
                    expected = parts[0].lower()
                    break
    actual = sha256_file(zip_path)
    if expected:
        if actual != expected:
            try:
                os.remove(zip_path)
            except Exception:
                pass
            raise DownloadError(f"SHA256 校验失败：期望 {expected}，实际 {actual}")
        if log:
            log("SHA256 校验通过")
    elif log:
        log("未能获取官方校验和，已跳过哈希比对（文件来自 GitHub releases）", "WARN")

    if log:
        log("正在解压 scrcpy…")
    try:
        with zipfile.ZipFile(zip_path) as z:
            root = os.path.realpath(TOOLS_DIR)
            for name in z.namelist():
                target = os.path.realpath(os.path.join(TOOLS_DIR, name))
                if not (target == root or target.startswith(root + os.sep)):
                    raise DownloadError("压缩包包含非法路径")
            z.extractall(TOOLS_DIR)
    finally:
        try:
            os.remove(zip_path)
        except Exception:
            pass

    exe = _first_existing([os.path.join(TOOLS_DIR, "scrcpy-win*", "scrcpy.exe")])
    if not exe:
        raise DownloadError("解压后未找到 scrcpy.exe")
    if log:
        log(f"scrcpy 已就绪: {exe}", "OK")
    return exe


def download_clip_helper(cfg: dict, progress_cb=None, log=None, cancel_flag=None) -> tuple[str, str]:
    """下载 adb-clip 剪贴板助手（clip.jar 与 clip 脚本）到 vendor/。"""
    os.makedirs(VENDOR_DIR, exist_ok=True)
    base_path = f"{ADB_CLIP_REPO}/releases/download/{ADB_CLIP_VERSION}"
    for name in ("clip.jar", "clip"):
        dest = os.path.join(VENDOR_DIR, name)
        urls = [f"{b}/{base_path}/{name}" for b in _url_bases()]
        if log:
            log(f"下载剪贴板助手组件: {name}")
        _download_to(urls, dest, progress_cb=progress_cb, log=log, cancel_flag=cancel_flag)
        expected = ADB_CLIP_SHA256.get(name)
        if expected:
            actual = sha256_file(dest)
            if actual != expected:
                try:
                    os.remove(dest)
                except Exception:
                    pass
                raise DownloadError(f"剪贴板助手 {name} SHA256 校验失败：期望 {expected}，实际 {actual}")
            if log:
                log(f"剪贴板助手 {name} SHA256 校验通过")
    # 组件固定下载到 VENDOR_DIR，返回的文件路径必须指向本次下载并已校验的位置，
    # 不能再用 vendor_paths()（它可能优先命中自定义目录里的旧文件）。
    jar, script = os.path.join(VENDOR_DIR, "clip.jar"), os.path.join(VENDOR_DIR, "clip")
    if not (os.path.isfile(jar) and os.path.isfile(script)):
        raise DownloadError("剪贴板助手组件下载后未找到文件")
    if log:
        log("剪贴板助手组件已下载到 vendor/", "OK")
    return jar, script


def toolchain_status(cfg: dict) -> dict:
    jar, script = vendor_paths(cfg)
    return {
        "app_dir": APP_DIR,
        "python": f"{sys.executable} (Python {platform.python_version()})",
        "os": f"{platform.system()} {platform.release()} ({platform.version()})",
        "adb": find_adb(cfg) or "",
        "scrcpy": find_scrcpy(cfg) or "",
        "clip_helper": jar if (os.path.isfile(jar) and os.path.isfile(script)) else "",
        "clip_jar": jar,
        "clip_script": script,
        "autostart": autostart_path() if autostart_installed() else "",
        "config": CONFIG_PATH,
        "logs": LOG_DIR,
    }


# ---------------------------------------------------------------------------
# 在线检查更新（仅依赖 GitHub 公开 Releases API，无需自建服务器与 Token）
# ---------------------------------------------------------------------------
RELEASES_LATEST_API = f"https://api.github.com/repos/{PROJECT_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{PROJECT_REPO}/releases/latest"


def parse_version(text: str) -> tuple[int, ...]:
    """将 'v2.1.1' / '2.1' 解析为数字元组用于比较；无法识别时返回 (0,)。"""
    m = re.search(r"(\d+(?:\.\d+)*)", str(text or ""))
    if not m:
        return (0,)
    return tuple(int(part) for part in m.group(1).split("."))


def is_newer_version(latest: str, current: str) -> bool:
    """判断 latest 版本号是否高于 current（忽略 v 前缀，位数不足补 0）。"""
    a, b = parse_version(latest), parse_version(current)
    n = max(len(a), len(b))
    a = a + (0,) * (n - len(a))
    b = b + (0,) * (n - len(b))
    return a > b


def check_for_update(current: str = APP_VERSION, timeout: float = 8.0) -> dict:
    """请求 GitHub 最新 Release 并比对版本，返回 {ok, has_update, latest, current, url, error}。"""
    result = {"ok": False, "has_update": False, "latest": "", "current": current,
              "url": RELEASES_PAGE_URL, "error": ""}
    req = urllib.request.Request(RELEASES_LATEST_API, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": f"PhoneRemote-UpdateCheck/{current}",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            # 仓库暂未发布 Release，视为已是最新
            result.update({"ok": True, "latest": f"v{current}"})
        else:
            result["error"] = f"HTTP {e.code}"
        return result
    except Exception as e:
        result["error"] = str(e)
        return result
    tag = str((data or {}).get("tag_name") or "").strip()
    if not tag:
        result["error"] = "Release 响应缺少 tag_name"
        return result
    result["latest"] = tag
    result["url"] = str(data.get("html_url") or RELEASES_PAGE_URL)
    result["has_update"] = is_newer_version(tag, current)
    result["ok"] = True
    return result
