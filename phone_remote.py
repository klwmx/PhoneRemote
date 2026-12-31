# -*- coding: utf-8 -*-
"""PhoneRemote —— Windows 电脑端远程控制 Android 手机（通用版）。

核心链路：ADB + scrcpy（免 Root、手机端无需安装 App、适配任意可开启 USB 调试的安卓手机）
- 连接：无线优先（复用在线无线 / 记忆地址重连 / USB 一键开启 tcpip 无线 / Android 11+ 无线调试配对），
        失败自动降级为 USB 有线
- 控制：实时画面、鼠标触控、键盘输入、只读模式、截图、MP4 录屏
- 协同：剪贴板双向同步（scrcpy 原生 + 可选 adb-clip 独立读写）、文件推送/拉取、远程目录浏览、
        APK 安装、通知快照
- 运维：界面内自动重连、后台常驻守护、登录自启、环境自检、scrcpy 一键下载更新

所有功能均可在图形界面中完成；命令行仅作为脚本与排错的备用入口（见 watchdog.py）。
"""

from __future__ import annotations

import os
import posixpath
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, font as tkfont, messagebox, ttk

import core


# ===========================================================================
# ADB 后端
# ===========================================================================
class AdbBackend:
    def __init__(self, log_queue: queue.Queue, cfg: dict):
        self.cfg = cfg
        self.q = log_queue
        self.adb = core.find_adb(cfg)
        self.scrcpy = core.find_scrcpy(cfg)
        self.clip_helper, self.clip_script = core.vendor_paths(cfg)
        self.proc: subprocess.Popen | None = None
        self.record_path: str | None = None
        self.on_scrcpy_exit = None

    # ---------- 基础 ----------
    def refresh_tools(self) -> None:
        self.adb = core.find_adb(self.cfg)
        self.scrcpy = core.find_scrcpy(self.cfg)
        self.clip_helper, self.clip_script = core.vendor_paths(self.cfg)

    def log(self, msg: str, level: str = "INFO") -> None:
        line = f"[{core.now_str()}] [{level}] {msg}"
        self.q.put(line)
        try:
            os.makedirs(core.LOG_DIR, exist_ok=True)
            with open(os.path.join(core.LOG_DIR, "phone_remote.log"), "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

    def ensure_adb(self) -> bool:
        if not self.adb or not os.path.isfile(self.adb):
            self.adb = core.find_adb(self.cfg)
        if not self.adb:
            self.log("未找到 adb：请在『设备与诊断』页点击『一键下载/更新 scrcpy』，或将 platform-tools 加入 PATH", "ERROR")
            return False
        return True

    def ensure_scrcpy(self) -> bool:
        if not self.scrcpy or not os.path.isfile(self.scrcpy):
            self.scrcpy = core.find_scrcpy(self.cfg)
        if not self.scrcpy:
            self.log("未找到 scrcpy：请在『设备与诊断』页点击『一键下载/更新 scrcpy』", "ERROR")
            return False
        return True

    def run(self, args: list[str], timeout: int = 30, quiet: bool = False) -> tuple[int, str, str]:
        if not self.ensure_adb():
            return -1, "", "adb not found"
        cmd = [self.adb] + args
        if not quiet:
            self.log("执行: adb " + " ".join(args))
        try:
            p = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=timeout, creationflags=core.NO_WINDOW,
            )
            out = (p.stdout or "").strip()
            err = (p.stderr or "").strip()
            if not quiet:
                if out:
                    self.log(out[:1500])
                if err:
                    self.log(err[:1000], "WARN")
            return p.returncode, out, err
        except subprocess.TimeoutExpired:
            self.log(f"命令超时({timeout}s): adb " + " ".join(args), "ERROR")
            return -2, "", "timeout"
        except Exception as e:
            self.log(f"命令异常: {e}", "ERROR")
            return -3, "", str(e)

    @staticmethod
    def shell_quote(s: str) -> str:
        return "'" + s.replace("'", "'\\''") + "'"

    # ---------- 设备与连接 ----------
    def list_devices(self) -> list[dict]:
        rc, out, err = self.run(["devices", "-l"], timeout=20)
        devices = []
        for line in out.splitlines()[1:]:
            parts = line.split()
            if len(parts) < 2 or parts[1] not in ("device", "unauthorized", "offline", "recovery", "sideload"):
                continue
            serial = parts[0]
            model = ""
            for kv in parts[2:]:
                if kv.startswith("model:"):
                    model = kv.split(":", 1)[1]
            devices.append({
                "serial": serial,
                "state": parts[1],
                "model": model,
                "wifi": ":" in serial,
            })
        return devices

    def is_online(self, serial: str, quiet: bool = True) -> bool:
        rc, out, _ = self.run(["devices"], timeout=10, quiet=quiet)
        for line in out.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[0] == serial and parts[1] == "device":
                return True
        return False

    def get_prop(self, serial: str, prop: str) -> str:
        rc, out, err = self.run(["-s", serial, "shell", "getprop", prop], timeout=12, quiet=True)
        if rc != 0 and err:
            self.log(f"读取属性 {prop} 失败: {err[:200]}", "WARN")
        return out.splitlines()[0].strip() if out else ""

    def get_phone_ip(self, serial: str) -> str | None:
        probes = [
            ["-s", serial, "shell", "ip", "-f", "inet", "addr", "show", "wlan0"],
            ["-s", serial, "shell", "getprop", "dhcp.wlan0.ipaddress"],
            ["-s", serial, "shell", "ip", "route"],
        ]
        pat_cidr = re.compile(r"\binet\s+(\d{1,3}(?:\.\d{1,3}){3})/\d+")
        pat_src = re.compile(r"\bsrc\s+(\d{1,3}(?:\.\d{1,3}){3})")
        pat_lan = re.compile(
            r"\b((?:192\.168|10)\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b"
        )
        for args in probes:
            rc, out, _ = self.run(args, timeout=15, quiet=True)
            m = pat_cidr.search(out) or pat_src.search(out) or pat_lan.search(out)
            if m:
                return m.group(1)
        return None

    @staticmethod
    def _connect_ok(out: str) -> bool:
        low = out.lower()
        return "connected to" in low and "cannot" not in low and "failed" not in low

    def enable_wireless(self, serial: str) -> tuple[bool, str]:
        """通过已授权的 USB 设备开启 adb TCP/IP 模式并连接，返回 (是否成功, 手机 IP)。"""
        port = int(self.cfg.get("wifi_port") or 5555)
        ip = self.get_phone_ip(serial)
        if not ip:
            self.log("无法从手机读取 WLAN IP：请确认手机已连接 Wi-Fi，或在向导中手动填写手机 IP", "ERROR")
            return False, ""
        rc, out, err = self.run(["-s", serial, "tcpip", str(port)], timeout=20)
        if rc != 0 or "restarting" not in (out + err).lower():
            self.log(f"adb tcpip {port} 未成功：请检查 USB 调试授权与「USB 调试（安全设置）」", "ERROR")
            return False, ip
        time.sleep(1.5)
        rc, out, err = self.run(["connect", f"{ip}:{port}"], timeout=20)
        ok = self._connect_ok(out)
        if ok:
            self.cfg["wifi_ip"] = ip
            self.cfg["wifi_port"] = port
            self.cfg["last_wifi_addr"] = f"{ip}:{port}"
            self.cfg["serial"] = f"{ip}:{port}"
            core.save_config(self.cfg)
            self.log(f"无线连接已建立：{ip}:{port}，现在可以拔掉 USB 数据线", "OK")
        else:
            self.log(f"无线连接失败：{out or err}", "ERROR")
        return ok, ip

    def pair_wireless(self, host: str, pair_port: str, code: str, connect_port: str) -> bool:
        rc, out, err = self.run(["pair", f"{host}:{pair_port}", code], timeout=30)
        if rc != 0 or "successfully" not in (out + err).lower():
            self.log("无线调试配对失败：请核对 IP、配对端口与 6 位配对码", "ERROR")
            return False
        rc, out, err = self.run(["connect", f"{host}:{connect_port}"], timeout=20)
        ok = self._connect_ok(out)
        if ok:
            self.cfg["wifi_ip"] = host
            self.cfg["wifi_port"] = int(connect_port) if str(connect_port).isdigit() else 5555
            self.cfg["last_wifi_addr"] = f"{host}:{self.cfg['wifi_port']}"
            self.cfg["serial"] = self.cfg["last_wifi_addr"]
            core.save_config(self.cfg)
            self.log(f"无线调试配对并连接成功：{self.cfg['last_wifi_addr']}", "OK")
        else:
            self.log(f"配对成功但连接失败：{out or err}", "ERROR")
        return ok

    # ---------- scrcpy 控制 ----------
    def start_scrcpy(self, serial: str, read_only: bool = False) -> bool:
        if not self.ensure_scrcpy():
            return False
        cfg = self.cfg
        record_path: str | None = None
        if cfg.get("record_on_start", False):
            core.ensure_log_dirs()
            record_path = os.path.join(core.RECORD_DIR, f"record_{datetime.now().strftime('%Y%m%d_%H%M%S')}.mp4")
            self.log(f"已开启录屏：{record_path}")
        self.record_path = record_path
        model = self.get_prop(serial, "ro.product.model") or "Android"
        args = core.build_scrcpy_args(
            self.scrcpy, serial, cfg, title=f"PhoneRemote - {model}",
            read_only=read_only, record_path=record_path,
        )
        self.log("启动 scrcpy: " + " ".join(args[1:]), "OK")
        try:
            self.proc = subprocess.Popen(
                args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", creationflags=core.NO_WINDOW,
            )
        except Exception as e:
            self.log(f"scrcpy 启动失败: {e}", "ERROR")
            self.proc = None
            return False

        proc = self.proc

        def watch():
            try:
                out, err = proc.communicate(timeout=None)
                if out:
                    self.log(out[:1500])
                if err:
                    self.log(err[:2000], "WARN")
                self.log(f"scrcpy 已退出 (code={proc.returncode})")
                if "INJECT_EVENTS" in (err or ""):
                    self.log("需要在手机开启『USB 调试（安全设置）』并重启手机后，才能用键鼠控制", "ERROR")
                if record_path and os.path.isfile(record_path):
                    self.log(f"录屏文件已保存：{record_path}", "OK")
            except Exception as e:
                self.log(f"scrcpy 监听异常: {e}", "ERROR")
            finally:
                cb = self.on_scrcpy_exit
                if cb:
                    try:
                        cb()
                    except Exception:
                        pass

        threading.Thread(target=watch, daemon=True).start()
        return True

    def stop_scrcpy(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            self.log("已停止控制窗口", "OK")
        else:
            self.log("当前没有运行中的控制窗口", "INFO")

    def capture_screenshot(self, serial: str) -> str | None:
        """使用 adb exec-out 直接取回 PNG，避免占用手机存储。"""
        if not self.ensure_adb():
            return None
        core.ensure_log_dirs()
        path = os.path.join(core.SHOT_DIR, f"screenshot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png")
        cmd = [self.adb, "-s", serial, "exec-out", "screencap", "-p"]
        try:
            p = subprocess.run(cmd, capture_output=True, timeout=45, creationflags=core.NO_WINDOW)
        except Exception as e:
            self.log(f"截图失败: {e}", "ERROR")
            return None
        if p.returncode != 0 or not p.stdout.startswith(b"\x89PNG"):
            err = (p.stderr or b"").decode("utf-8", errors="replace")[:300]
            self.log(f"截图失败（设备可能禁止截屏）: {err or '返回内容不是 PNG'}", "ERROR")
            return None
        with open(path, "wb") as f:
            f.write(p.stdout)
        self.log(f"截图已保存: {path}", "OK")
        return path

    # ---------- 剪贴板助手（adb-clip） ----------
    def clipboard_helper_ready(self, serial: str) -> bool:
        if not (os.path.isfile(self.clip_helper) and os.path.isfile(self.clip_script)):
            return False
        rc, out, _ = self.run(["-s", serial, "shell", "ls", "/data/local/tmp/clip.jar"], timeout=10, quiet=True)
        return "clip.jar" in out

    def deploy_clipboard_helper(self, serial: str) -> bool:
        self.refresh_tools()
        if not (os.path.isfile(self.clip_helper) and os.path.isfile(self.clip_script)):
            self.log("本地缺少 vendor/clip.jar 与 vendor/clip，请先下载剪贴板助手组件", "ERROR")
            return False
        rc1, _, _ = self.run(["-s", serial, "push", self.clip_helper, "/data/local/tmp/clip.jar"], timeout=60)
        rc2, _, _ = self.run(["-s", serial, "push", self.clip_script, "/data/local/tmp/clip"], timeout=60)
        rc3, _, _ = self.run(["-s", serial, "shell", "chmod", "755", "/data/local/tmp/clip"], timeout=15)
        ok = rc1 == 0 and rc2 == 0 and rc3 == 0
        self.log("剪贴板助手部署成功（需手机亮屏且已解锁）" if ok else "剪贴板助手部署失败",
                 "OK" if ok else "ERROR")
        return ok

    def clipboard_to_phone(self, serial: str, text: str) -> bool:
        rc, out, err = self.run(
            ["-s", serial, "shell", f"/data/local/tmp/clip {self.shell_quote(text)}"], timeout=20
        )
        ok = rc == 0 and "Exception" not in (out + err)
        self.log("已写入手机剪贴板（辅助组件）" if ok else "写入手机剪贴板失败", "OK" if ok else "ERROR")
        return ok

    def clipboard_from_phone(self, serial: str) -> str:
        rc, out, err = self.run(["-s", serial, "shell", "/data/local/tmp/clip"], timeout=20)
        if rc != 0 or "Exception" in (out + err):
            self.log("读取手机剪贴板失败（需亮屏解锁并已部署助手）", "ERROR")
            return ""
        return out.strip()

    # ---------- 文件 / APK ----------
    def install_apk(self, serial: str, path: str) -> bool:
        self.log(f"正在安装 APK：{os.path.basename(path)}（大文件可能需要数十秒）")
        rc, out, err = self.run(["-s", serial, "install", "-r", path], timeout=600, quiet=True)
        ok = rc == 0 and "Success" in (out + err)
        detail = (out + "\n" + err).strip().splitlines()
        tail = detail[-1] if detail else ""
        self.log(f"APK 安装成功：{os.path.basename(path)}" if ok else f"APK 安装失败：{tail[:300]}",
                 "OK" if ok else "ERROR")
        return ok

    def push_paths(self, serial: str, local_paths: list[str], remote_dir: str) -> bool:
        remote_dir = remote_dir.strip() or "/sdcard/Download/"
        if not remote_dir.endswith("/"):
            remote_dir += "/"
        ok_all = True
        for src in local_paths:
            name = os.path.basename(src.rstrip("\\/"))
            self.log(f"推送 {name} → {remote_dir}")
            rc, out, err = self.run(["-s", serial, "push", src, remote_dir], timeout=600, quiet=True)
            if rc == 0:
                self.log(f"已推送：{name} → {remote_dir}", "OK")
            else:
                ok_all = False
                self.log(f"推送失败：{name}：{(err or out)[:300]}", "ERROR")
        return ok_all

    def pull_path(self, serial: str, remote: str, local_dir: str) -> bool:
        self.log(f"拉取 {remote} → {local_dir}")
        rc, out, err = self.run(["-s", serial, "pull", remote, local_dir], timeout=600, quiet=True)
        if rc == 0:
            self.log(f"拉取完成：{out[:300] or os.path.basename(remote.rstrip('/'))}", "OK")
            return True
        self.log(f"拉取失败：{(err or out)[:300]}", "ERROR")
        return False

    def list_remote(self, serial: str, path: str) -> tuple[bool, list[dict], str]:
        if not self.ensure_adb():
            return False, [], "adb not found"
        rc, out, err = self.run(
            ["-s", serial, "shell", f"ls -1p {self.shell_quote(path)}"], timeout=20, quiet=True
        )
        if rc != 0 and ("invalid option" in err.lower() or "unknown option" in err.lower()):
            rc, out, err = self.run(
                ["-s", serial, "shell", f"ls -1 {self.shell_quote(path)}"], timeout=20, quiet=True
            )
        items: list[dict] = []
        bad_prefix = ("ls:", "stat ", "opendir failed", "No such file")
        for line in out.splitlines():
            line = line.strip()
            if not line or line.startswith(bad_prefix):
                continue
            is_dir = line.endswith("/")
            name = line.rstrip("/")
            if not name or name in (".", ".."):
                continue
            items.append({"name": name, "is_dir": is_dir})
        items.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
        err_msg = err if rc != 0 else ""
        if rc == 0 and any(line.startswith("ls:") for line in out.splitlines()):
            rc = 1
            err_msg = next(line for line in out.splitlines() if line.startswith("ls:"))
        return rc == 0, items, err_msg

    def dump_notifications(self, serial: str) -> str:
        rc, out, err = self.run(
            ["-s", serial, "shell", "dumpsys", "notification", "--noredact"], timeout=40, quiet=True
        )
        if not out and err:
            rc2, out2, err2 = self.run(
                ["-s", serial, "shell", "dumpsys", "notification"], timeout=40, quiet=True
            )
            if out2:
                out, err, rc = out2, err2, rc2
        return out or err or ""

    # ---------- 设备信息 / 诊断 ----------
    def collect_device_info(self, serial: str) -> list[tuple[str, str]]:
        rows: list[tuple[str, str]] = []
        props = [
            ("型号", "ro.product.model"),
            ("厂商", "ro.product.manufacturer"),
            ("Android 版本", "ro.build.version.release"),
            ("SDK 版本", "ro.build.version.sdk"),
            ("系统版本", "ro.build.display.id"),
            ("序列号", "ro.serialno"),
        ]
        for label, prop in props:
            rows.append((label, self.get_prop(serial, prop) or "—"))

        rc, out, _ = self.run(["-s", serial, "shell", "wm", "size"], timeout=12, quiet=True)
        sizes = re.findall(r"(\d+x\d+)", out)
        rows.append(("分辨率", sizes[-1] if sizes else "—"))

        rc, out, _ = self.run(["-s", serial, "shell", "dumpsys", "battery"], timeout=15, quiet=True)
        m = re.search(r"level:\s*(\d+)", out)
        charging = "充电中" if re.search(r"status:\s*2\b", out) else ""
        battery = (m.group(1) + "%" + (f"（{charging}）" if charging else "")) if m else "—"
        rows.append(("电池电量", battery))

        rows.append(("WLAN IP", self.get_phone_ip(serial) or "—"))
        rows.append(("连接方式", "Wi-Fi（无线）" if ":" in serial else "USB（有线）"))
        return rows

    def collect_diagnostics(self, serial: str = "") -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []

        def add(level: str, text: str) -> None:
            out.append((level, text))

        add("INFO", f"PhoneRemote {core.APP_VERSION} | 程序目录 {core.APP_DIR}")
        add("INFO", f"Python {sys.version.split()[0]} | {sys.executable}")
        self.refresh_tools()

        if self.adb:
            rc, so, se = self.run(["version"], timeout=10, quiet=True)
            first = (so or se).splitlines()[0] if (so or se) else ""
            add("OK" if rc == 0 else "WARN", f"adb: {self.adb} | {first}")
        else:
            add("ERROR", "adb 未找到：请点击『一键下载/更新 scrcpy』，或将 platform-tools 加入 PATH")

        if self.scrcpy:
            try:
                p = subprocess.run(
                    [self.scrcpy, "--version"], capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=10, creationflags=core.NO_WINDOW,
                )
                txt = (p.stdout or p.stderr).strip()
                ver = txt.splitlines()[0] if txt else "未知版本"
            except Exception as e:
                ver = f"版本检测失败: {e}"
            add("OK", f"scrcpy: {self.scrcpy} | {ver}")
        else:
            add("ERROR", "scrcpy 未找到：请点击『一键下载/更新 scrcpy』")

        helper_ok = os.path.isfile(self.clip_helper) and os.path.isfile(self.clip_script)
        add("OK" if helper_ok else "INFO",
            "剪贴板助手（adb-clip）: " + ("已下载" if helper_ok else "未下载（可选组件）"))

        running, pid = core.watchdog_status()
        add("OK" if running else "INFO", "后台守护: " + (f"运行中 (PID {pid})" if running else "未运行"))
        add("OK" if core.autostart_installed() else "INFO",
            "开机自启: " + ("已安装" if core.autostart_installed() else "未安装"))

        addr = self.cfg.get("last_wifi_addr") or ""
        add("INFO", f"记忆无线地址: {addr or '未设置'} | 自动重连: "
                    f"{'开' if self.cfg.get('watchdog_enabled', True) else '关'} | "
                    f"间隔 {self.cfg.get('watchdog_interval', 10)}s")

        if serial:
            dev = next((d for d in self.list_devices() if d["serial"] == serial), None)
            if dev and dev["state"] == "device":
                add("OK", f"设备在线: {serial}（{'Wi-Fi' if dev['wifi'] else 'USB'}）")
                rc, so, se = self.run(["-s", serial, "shell", "input", "keyevent", "0"], timeout=15, quiet=True)
                combined = so + se
                if "INJECT_EVENTS" in combined or "Permission Denial" in combined:
                    add("ERROR", "输入注入权限不足：需开启『USB 调试（安全设置）』并重启手机")
                elif rc == 0:
                    add("OK", "输入注入权限正常，键鼠/触控控制可用")
                else:
                    add("WARN", f"输入注入检测返回异常: {combined[:160]}")
            else:
                add("WARN", "当前未选择在线设备，跳过设备侧检测")
        else:
            add("WARN", "当前未选择在线设备，跳过设备侧检测")
        return out


# ===========================================================================
# 主窗口
# ===========================================================================
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("PhoneRemote · 电脑端远程控制手机")
        self.geometry("1220x840")
        self.minsize(1060, 720)
        self.cfg = core.load_config()
        self.q: queue.Queue = queue.Queue()
        self.ui_q: queue.Queue = queue.Queue()
        self.backend = AdbBackend(self.q, self.cfg)
        self.backend.on_scrcpy_exit = lambda: self.ui_q.put(self._on_scrcpy_exit)
        self.devices: list[dict] = []
        self.selected_serial = self.cfg.get("serial", "")
        self.busy = False
        self.downloading = False
        self.remote_items: list[dict] = []
        self.info_vars: dict[str, tk.StringVar] = {}
        self._last_info_serial = ""
        self._notifications_text = ""

        self._build_ui()
        self.watchdog_on = self.v_watchdog.get()
        self.auto_relaunch_on = self.v_auto_relaunch.get()
        self._refresh_tool_status()
        self._refresh_autostart_ui(initial=True)
        self._log(f"PhoneRemote {core.APP_VERSION} 已启动；核心链路 = ADB + scrcpy（免 Root、手机无需安装 App）", "OK")
        self._log(f"程序目录: {core.APP_DIR}")
        self._log(f"adb: {self.backend.adb or '未找到（可在『设备与诊断』页一键下载）'}",
                  "INFO" if self.backend.adb else "WARN")
        self._log(f"scrcpy: {self.backend.scrcpy or '未找到（可在『设备与诊断』页一键下载）'}",
                  "INFO" if self.backend.scrcpy else "WARN")
        self.after(100, self._drain_ui)
        self.after(120, self._drain_log)
        self.after(300, lambda: self.refresh_devices(initial=True))
        self.after(400, self._update_daemon_state)
        self.after(1600, self._poll_control_state)
        threading.Thread(target=self._watchdog_loop, daemon=True).start()

    # ------------------------------------------------------------------ UI 构建
    def _build_ui(self) -> None:
        style = ttk.Style(self)
        try:
            if "vista" in style.theme_names():
                style.theme_use("vista")
        except Exception:
            pass
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            try:
                tkfont.nametofont(name).configure(family="Microsoft YaHei UI", size=9)
            except Exception:
                pass
        try:
            style.configure("Treeview", rowheight=25)
        except Exception:
            pass

        # 顶部标题栏
        header = tk.Frame(self, bg="#111827")
        header.pack(fill="x")
        tk.Label(header, text="PhoneRemote", bg="#111827", fg="#f9fafb",
                 font=("Microsoft YaHei UI", 17, "bold")).pack(side="left", padx=(16, 8), pady=10)
        tk.Label(header, text="电脑端远程控制手机 · ADB + scrcpy · 无线优先 / 有线兜底",
                 bg="#111827", fg="#9ca3af", font=("Microsoft YaHei UI", 9)).pack(side="left", pady=(14, 0))
        self.status_var = tk.StringVar(value="状态：未检测设备")
        tk.Label(header, textvariable=self.status_var, bg="#111827", fg="#34d399",
                 font=("Microsoft YaHei UI", 10, "bold")).pack(side="right", padx=16)

        # 标签页
        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=12, pady=(8, 4))
        self.tab_connect = ttk.Frame(self.nb, padding=10)
        self.tab_files = ttk.Frame(self.nb, padding=10)
        self.tab_clip = ttk.Frame(self.nb, padding=10)
        self.tab_device = ttk.Frame(self.nb, padding=10)
        self.tab_daemon = ttk.Frame(self.nb, padding=10)
        self.tab_doc = ttk.Frame(self.nb, padding=10)
        for frame, text in (
            (self.tab_connect, "连接与控制"),
            (self.tab_files, "文件与媒体"),
            (self.tab_clip, "剪贴板与通知"),
            (self.tab_device, "设备与诊断"),
            (self.tab_daemon, "守护与自启"),
            (self.tab_doc, "使用说明"),
        ):
            self.nb.add(frame, text=text)
        self._build_connect_tab()
        self._build_files_tab()
        self._build_clipboard_tab()
        self._build_device_tab()
        self._build_daemon_tab()
        self._build_doc_tab()

        # 底部运行日志
        bottom = ttk.LabelFrame(self, text="运行日志", padding=(6, 4))
        bottom.pack(fill="x", padx=12, pady=(0, 10))
        bar = ttk.Frame(bottom)
        bar.pack(fill="x", pady=(0, 3))
        ttk.Button(bar, text="清空日志", width=10, command=self._clear_log).pack(side="right", padx=(4, 0))
        ttk.Button(bar, text="打开日志文件", width=13, command=self._open_log_dir).pack(side="right", padx=(4, 0))
        ttk.Label(bar, text="日志同时写入 logs/phone_remote.log", foreground="#6b7280").pack(side="left")
        text_wrap = ttk.Frame(bottom)
        text_wrap.pack(fill="x")
        self.log_text = tk.Text(text_wrap, height=8, wrap="word", font=("Consolas", 9), bg="#fafafa",
                                relief="solid", borderwidth=1, state="disabled")
        scroll = ttk.Scrollbar(text_wrap, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        for tag, color in (("info", "#374151"), ("ok", "#047857"), ("warn", "#b45309"), ("error", "#b91c1c")):
            self.log_text.tag_configure(tag, foreground=color)

    # ---------- 连接与控制 ----------
    def _build_connect_tab(self) -> None:
        tab = self.tab_connect
        tab.columnconfigure(0, weight=1, uniform="connect")
        tab.columnconfigure(1, weight=1, uniform="connect")
        tab.rowconfigure(0, weight=1)
        left = ttk.LabelFrame(tab, text="设备与连接（无线优先，有线兜底）", padding=10)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        right = ttk.LabelFrame(tab, text="远程控制", padding=10)
        right.grid(row=0, column=1, sticky="nsew", padx=(6, 0))

        # ---- 左：设备列表与连接 ----
        tree_wrap = ttk.Frame(left)
        tree_wrap.pack(fill="x")
        cols = ("serial", "model", "state", "mode")
        self.tree = ttk.Treeview(tree_wrap, columns=cols, show="headings", height=5)
        for c, title, w in zip(cols, ("序列号 / IP", "型号", "状态", "链路"), (200, 130, 90, 60)):
            self.tree.heading(c, text=title)
            self.tree.column(c, width=w, anchor="w", stretch=(c == "serial"))
        self.tree.pack(side="left", fill="x", expand=True)
        tree_scroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)
        tree_scroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select_device)

        row1 = ttk.Frame(left)
        row1.pack(fill="x", pady=(8, 4))
        ttk.Button(row1, text="刷新设备", command=self.refresh_devices).pack(side="left", padx=(0, 6))
        ttk.Button(row1, text="自动连接（无线优先）", command=self.auto_connect).pack(side="left", padx=(0, 6))
        ttk.Button(row1, text="无线激活向导", command=self.open_wizard).pack(side="left")

        # 指定无线地址
        box_addr = ttk.LabelFrame(left, text="无线地址", padding=(8, 4))
        box_addr.pack(fill="x", pady=(6, 0))
        r = ttk.Frame(box_addr)
        r.pack(fill="x", pady=2)
        ttk.Label(r, text="IP").pack(side="left")
        self.wifi_ip_var = tk.StringVar(value=str(self.cfg.get("wifi_ip") or ""))
        ttk.Entry(r, textvariable=self.wifi_ip_var, width=16).pack(side="left", padx=(4, 8))
        ttk.Label(r, text="端口").pack(side="left")
        self.wifi_port_var = tk.StringVar(value=str(self.cfg.get("wifi_port") or 5555))
        ttk.Entry(r, textvariable=self.wifi_port_var, width=6).pack(side="left", padx=(4, 8))
        ttk.Button(r, text="连接此地址", command=self.connect_manual).pack(side="left")
        r2 = ttk.Frame(box_addr)
        r2.pack(fill="x", pady=2)
        ttk.Label(r2, text="已记忆：").pack(side="left")
        self.remembered_var = tk.StringVar(value=self._remembered_text())
        ttk.Label(r2, textvariable=self.remembered_var, foreground="#047857").pack(side="left")
        ttk.Button(r2, text="直连记忆", command=self.connect_remembered).pack(side="left", padx=(10, 4))
        ttk.Button(r2, text="忘记", width=6, command=self.forget_wireless).pack(side="left")

        # 无线调试配对
        box_pair = ttk.LabelFrame(left, text="无线调试配对（Android 11+，首次免线连接）", padding=(8, 4))
        box_pair.pack(fill="x", pady=(6, 0))
        r3 = ttk.Frame(box_pair)
        r3.pack(fill="x", pady=2)
        ttk.Label(r3, text="配对地址").pack(side="left")
        self.pair_addr = ttk.Entry(r3, width=20)
        self.pair_addr.pack(side="left", padx=(4, 8))
        ttk.Label(r3, text="配对码").pack(side="left")
        self.pair_code = ttk.Entry(r3, width=8)
        self.pair_code.pack(side="left", padx=(4, 8))
        ttk.Label(r3, text="连接端口").pack(side="left")
        self.pair_conn_port = ttk.Entry(r3, width=6)
        self.pair_conn_port.insert(0, str(self.cfg.get("wifi_port") or 5555))
        self.pair_conn_port.pack(side="left", padx=(4, 8))
        ttk.Button(r3, text="配对并连接", command=self.pair_ui).pack(side="left")
        ttk.Label(left, text="配对地址格式：手机「无线调试」页面显示的 IP:端口（例 192.168.1.20:37123）。"
                            "部分 HarmonyOS 4 机型无此开关，请改用上方『无线激活向导』。",
                  foreground="#6b7280", wraplength=520).pack(anchor="w", pady=(6, 0))

        # ---- 右：远程控制 ----
        ttk.Label(right, text="当前设备：").pack(anchor="w")
        self.current_var = tk.StringVar(value="未选择")
        ttk.Label(right, textvariable=self.current_var, font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w")
        self.control_var = tk.StringVar(value="控制窗口：未运行")
        ttk.Label(right, textvariable=self.control_var, foreground="#047857").pack(anchor="w", pady=(2, 8))

        ttk.Button(right, text="启动远程控制（画面 + 触控 + 键鼠 + 剪贴板）",
                   command=lambda: self.start_control(False)).pack(fill="x", pady=3)
        ttk.Button(right, text="仅查看画面（只读模式）",
                   command=lambda: self.start_control(True)).pack(fill="x", pady=3)
        rowc = ttk.Frame(right)
        rowc.pack(fill="x", pady=3)
        ttk.Button(rowc, text="停止控制窗口", command=self.stop_control).pack(side="left", fill="x", expand=True, padx=(0, 4))
        ttk.Button(rowc, text="截取手机屏幕", command=self.screenshot).pack(side="left", fill="x", expand=True)

        opt = ttk.LabelFrame(right, text="画质与行为参数（修改即保存）", padding=8)
        opt.pack(fill="x", pady=(8, 0))
        grid = ttk.Frame(opt)
        grid.pack(fill="x")
        ttk.Label(grid, text="最大边长").grid(row=0, column=0, sticky="w", pady=2)
        self.max_size = ttk.Combobox(grid, width=8, values=["720", "960", "1080", "1280", "1920"], state="readonly")
        self.max_size.set(str(self.cfg.get("max_size", 1080)))
        self.max_size.grid(row=0, column=1, padx=(4, 14), pady=2, sticky="w")
        self.max_size.bind("<<ComboboxSelected>>", lambda _e: self._sync_options())
        ttk.Label(grid, text="帧率").grid(row=0, column=2, sticky="w", pady=2)
        self.max_fps = ttk.Combobox(grid, width=6, values=["15", "24", "30", "60"], state="readonly")
        self.max_fps.set(str(self.cfg.get("max_fps", 30)))
        self.max_fps.grid(row=0, column=3, padx=(4, 14), pady=2, sticky="w")
        self.max_fps.bind("<<ComboboxSelected>>", lambda _e: self._sync_options())
        ttk.Label(grid, text="编码器").grid(row=1, column=0, sticky="w", pady=2)
        self.codec = ttk.Combobox(grid, width=8, values=["auto", "h264", "h265"], state="readonly")
        self.codec.set(str(self.cfg.get("video_codec", "auto")))
        self.codec.grid(row=1, column=1, padx=(4, 14), pady=2, sticky="w")
        self.codec.bind("<<ComboboxSelected>>", lambda _e: self._sync_options())
        ttk.Label(grid, text="码率").grid(row=1, column=2, sticky="w", pady=2)
        self.bitrate = ttk.Combobox(grid, width=6, values=["2M", "4M", "6M", "8M"], state="readonly")
        self.bitrate.set(str(self.cfg.get("video_bit_rate", "4M")))
        self.bitrate.grid(row=1, column=3, padx=(4, 14), pady=2, sticky="w")
        self.bitrate.bind("<<ComboboxSelected>>", lambda _e: self._sync_options())

        self.v_no_audio = tk.BooleanVar(value=bool(self.cfg.get("no_audio", True)))
        self.v_screen_off = tk.BooleanVar(value=bool(self.cfg.get("turn_screen_off", False)))
        self.v_touches = tk.BooleanVar(value=bool(self.cfg.get("show_touches", True)))
        self.v_legacy = tk.BooleanVar(value=bool(self.cfg.get("legacy_paste", False)))
        self.v_record = tk.BooleanVar(value=bool(self.cfg.get("record_on_start", False)))
        for var, text in (
            (self.v_no_audio, "不转发音频（无线更稳、延迟更低）"),
            (self.v_screen_off, "投屏时关闭手机屏幕"),
            (self.v_touches, "显示触摸点"),
            (self.v_legacy, "兼容粘贴模式（中文粘贴异常时勾选）"),
            (self.v_record, "启动控制时录制画面到 MP4（保存至 logs/recordings）"),
        ):
            ttk.Checkbutton(opt, text=text, variable=var, command=self._sync_options).pack(anchor="w", pady=1)

        ttk.Label(right, text="快捷键：右键=返回  中键=主页  滚轮=滑动  Ctrl+V=粘贴  Alt+F=全屏  详见『使用说明』",
                  foreground="#6b7280", wraplength=520).pack(anchor="w", pady=(8, 0))

    # ---------- 文件与媒体 ----------
    def _build_files_tab(self) -> None:
        tab = self.tab_files

        box_media = ttk.LabelFrame(tab, text="截图与录屏", padding=10)
        box_media.pack(fill="x", pady=(0, 8))
        r = ttk.Frame(box_media)
        r.pack(fill="x")
        ttk.Button(r, text="截取手机屏幕到本机", command=self.screenshot).pack(side="left", padx=(0, 6))
        ttk.Button(r, text="打开截图目录", command=lambda: self._open_dir(core.SHOT_DIR)).pack(side="left", padx=(0, 6))
        ttk.Button(r, text="打开录屏目录", command=lambda: self._open_dir(core.RECORD_DIR)).pack(side="left", padx=(0, 6))
        ttk.Label(box_media, text="录屏：在『连接与控制』勾选「启动控制时录制画面到 MP4」，启动远程控制后自动录制并保存。",
                  foreground="#6b7280").pack(anchor="w", pady=(6, 0))

        box_push = ttk.LabelFrame(tab, text="推送与安装（电脑 → 手机）", padding=10)
        box_push.pack(fill="x", pady=(0, 8))
        r1 = ttk.Frame(box_push)
        r1.pack(fill="x", pady=2)
        ttk.Label(r1, text="推送目标目录").pack(side="left")
        self.push_target_var = tk.StringVar(value=str(self.cfg.get("push_target") or "/sdcard/Download/"))
        ttk.Entry(r1, textvariable=self.push_target_var, width=34).pack(side="left", padx=(6, 8))
        ttk.Button(r1, text="保存目录", command=self._save_push_target).pack(side="left", padx=(0, 8))
        ttk.Button(r1, text="推送文件到手机（可多选）", command=self.push_files).pack(side="left", padx=(0, 6))
        ttk.Button(r1, text="安装 APK 到手机", command=self.install_apk).pack(side="left", padx=(0, 6))
        ttk.Button(r1, text="打开本地下载目录", command=self._open_downloads).pack(side="left")

        box_browse = ttk.LabelFrame(tab, text="手机文件浏览与拉取", padding=10)
        box_browse.pack(fill="both", expand=True)
        r2 = ttk.Frame(box_browse)
        r2.pack(fill="x", pady=(0, 4))
        ttk.Label(r2, text="手机路径").pack(side="left")
        self.remote_path_var = tk.StringVar(value=str(self.cfg.get("remote_path") or "/sdcard/Download/"))
        path_entry = ttk.Entry(r2, textvariable=self.remote_path_var)
        path_entry.pack(side="left", fill="x", expand=True, padx=(6, 6))
        path_entry.bind("<Return>", lambda _e: self.remote_go())
        ttk.Button(r2, text="刷新", width=7, command=self.remote_go).pack(side="left", padx=(0, 4))
        ttk.Button(r2, text="上一级", width=7, command=self.remote_up).pack(side="left", padx=(0, 4))
        ttk.Button(r2, text="推送到当前目录", command=self.push_to_current_remote).pack(side="left", padx=(0, 4))
        ttk.Button(r2, text="拉取选中到电脑", command=self.pull_selected).pack(side="left")

        tree_wrap = ttk.Frame(box_browse)
        tree_wrap.pack(fill="both", expand=True)
        self.remote_tree = ttk.Treeview(tree_wrap, columns=("name", "type"), show="headings", height=7,
                                        selectmode="extended")
        self.remote_tree.heading("name", text="名称")
        self.remote_tree.heading("type", text="类型")
        self.remote_tree.column("name", width=520, anchor="w")
        self.remote_tree.column("type", width=90, anchor="center", stretch=False)
        rscroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.remote_tree.yview)
        self.remote_tree.configure(yscrollcommand=rscroll.set)
        self.remote_tree.pack(side="left", fill="both", expand=True)
        rscroll.pack(side="right", fill="y")
        self.remote_tree.bind("<Double-1>", self._remote_double_click)
        self.remote_status_var = tk.StringVar(value="双击目录进入；选中文件/目录后点击『拉取选中到电脑』")
        ttk.Label(box_browse, textvariable=self.remote_status_var, foreground="#6b7280").pack(anchor="w", pady=(4, 0))

    # ---------- 剪贴板与通知 ----------
    def _build_clipboard_tab(self) -> None:
        tab = self.tab_clip
        box_clip = ttk.LabelFrame(tab, text="剪贴板双向同步", padding=10)
        box_clip.pack(fill="x", pady=(0, 8))
        ttk.Label(
            box_clip,
            text="主路径：scrcpy 原生同步（手机 → 电脑自动同步；电脑 → 手机请在控制窗口按 Ctrl+V 粘贴）。"
                 "下方为 adb-clip 独立读写兜底，需手机亮屏且已解锁。",
            wraplength=1120, foreground="#374151",
        ).pack(anchor="w", pady=(0, 6))
        r = ttk.Frame(box_clip)
        r.pack(fill="x")
        ttk.Button(r, text="部署 / 更新剪贴板助手", command=self.deploy_clip).pack(side="left", padx=(0, 6))
        ttk.Button(r, text="电脑 → 手机", command=self.pc_to_phone).pack(side="left", padx=(0, 6))
        ttk.Button(r, text="手机 → 电脑", command=self.phone_to_pc).pack(side="left", padx=(0, 6))
        ttk.Button(r, text="刷新预览", command=self.refresh_clip_preview).pack(side="left", padx=(0, 6))
        ttk.Button(r, text="发送预览内容到手机", command=self.send_preview_to_phone).pack(side="left")
        self.clip_state = tk.StringVar(value="助手状态：未检测")
        ttk.Label(box_clip, textvariable=self.clip_state, foreground="#047857").pack(anchor="w", pady=(6, 2))
        ttk.Label(box_clip, text="电脑剪贴板当前内容（只读预览）：").pack(anchor="w")
        prev_wrap = ttk.Frame(box_clip)
        prev_wrap.pack(fill="x", pady=(2, 0))
        self.clip_preview = tk.Text(prev_wrap, height=4, wrap="word", font=("Microsoft YaHei UI", 9),
                                    bg="#fafafa", relief="solid", borderwidth=1, state="disabled")
        cscroll = ttk.Scrollbar(prev_wrap, orient="vertical", command=self.clip_preview.yview)
        self.clip_preview.configure(yscrollcommand=cscroll.set)
        self.clip_preview.pack(side="left", fill="x", expand=True)
        cscroll.pack(side="right", fill="y")
        self.after(300, self.refresh_clip_preview)

        box_notif = ttk.LabelFrame(tab, text="手机通知快照（尽力而为）", padding=10)
        box_notif.pack(fill="both", expand=True)
        r2 = ttk.Frame(box_notif)
        r2.pack(fill="x", pady=(0, 4))
        ttk.Button(r2, text="刷新通知快照", command=self.refresh_notifications).pack(side="left", padx=(0, 6))
        ttk.Button(r2, text="保存为文件", command=self.save_notifications).pack(side="left", padx=(0, 6))
        ttk.Button(r2, text="打开快照目录", command=lambda: self._open_dir(core.SNACK_DIR)).pack(side="left", padx=(0, 6))
        self.notif_status_var = tk.StringVar(value="尚未读取")
        ttk.Label(r2, textvariable=self.notif_status_var, foreground="#6b7280").pack(side="left", padx=(8, 0))
        nwrap = ttk.Frame(box_notif)
        nwrap.pack(fill="both", expand=True)
        self.notif_text = tk.Text(nwrap, height=8, wrap="none", font=("Consolas", 9), bg="#fafafa",
                                  relief="solid", borderwidth=1, state="disabled")
        nsx = ttk.Scrollbar(nwrap, orient="horizontal", command=self.notif_text.xview)
        nsy = ttk.Scrollbar(nwrap, orient="vertical", command=self.notif_text.yview)
        self.notif_text.configure(xscrollcommand=nsx.set, yscrollcommand=nsy.set)
        nsy.pack(side="right", fill="y")
        nsx.pack(side="bottom", fill="x")
        self.notif_text.pack(side="left", fill="both", expand=True)
        ttk.Label(
            box_notif,
            text="说明：Android 9+ 对通知正文有系统级限制，快照可能只包含通知结构与元数据；锁屏时也可能无法读取。",
            foreground="#6b7280",
        ).pack(anchor="w", pady=(4, 0))

    # ---------- 设备与诊断 ----------
    def _build_device_tab(self) -> None:
        tab = self.tab_device

        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Button(bar, text="刷新设备信息", command=self.refresh_device_info).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="检测输入注入权限", command=self.check_inject).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="运行环境自检", command=self.run_diagnostics).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="导出诊断报告", command=self.export_diagnostics).pack(side="left")

        info = ttk.LabelFrame(tab, text="设备信息", padding=(10, 6))
        info.pack(fill="x", pady=(0, 8))
        keys = ["型号", "厂商", "Android 版本", "SDK 版本", "系统版本", "序列号",
                "分辨率", "电池电量", "WLAN IP", "连接方式"]
        for i, key in enumerate(keys):
            self.info_vars[key] = tk.StringVar(value="—")
        for i, key in enumerate(keys):
            col = (i % 2) * 2
            row = i // 2
            ttk.Label(info, text=key + "：", foreground="#6b7280").grid(row=row, column=col, sticky="e", padx=(8, 2), pady=2)
            ttk.Label(info, textvariable=self.info_vars[key]).grid(row=row, column=col + 1, sticky="w", padx=(0, 12), pady=2)
        info.columnconfigure(1, weight=1)
        info.columnconfigure(3, weight=1)

        diag = ttk.LabelFrame(tab, text="诊断结果", padding=(6, 4))
        diag.pack(fill="x", pady=(0, 8))
        self.diag_text = tk.Text(diag, height=6, wrap="word", font=("Consolas", 9), bg="#fafafa",
                                 relief="solid", borderwidth=1, state="disabled")
        self.diag_text.pack(fill="x")
        for tag, color in (("info", "#374151"), ("ok", "#047857"), ("warn", "#b45309"), ("error", "#b91c1c")):
            self.diag_text.tag_configure(tag, foreground=color)

        tools = ttk.LabelFrame(tab, text="工具链与环境", padding=(10, 6))
        tools.pack(fill="both", expand=True)
        self.tool_adb_var = tk.StringVar()
        self.tool_scrcpy_var = tk.StringVar()
        self.tool_clip_var = tk.StringVar()
        for var in (self.tool_adb_var, self.tool_scrcpy_var, self.tool_clip_var):
            ttk.Label(tools, textvariable=var).pack(anchor="w", pady=1)
        r = ttk.Frame(tools)
        r.pack(fill="x", pady=(8, 2))
        self.btn_dl_scrcpy = ttk.Button(r, text=f"一键下载 / 更新 scrcpy（{core.SCRCPY_VERSION}，自动校验 SHA256）",
                                        command=self.download_scrcpy_ui)
        self.btn_dl_scrcpy.pack(side="left", padx=(0, 6))
        self.btn_dl_clip = ttk.Button(r, text="下载剪贴板助手（adb-clip）", command=self.download_clip_ui)
        self.btn_dl_clip.pack(side="left", padx=(0, 6))
        r2 = ttk.Frame(tools)
        r2.pack(fill="x", pady=2)
        ttk.Button(r2, text="重新检测工具", command=self.redetect_tools).pack(side="left", padx=(0, 6))
        ttk.Button(r2, text="打开程序目录", command=lambda: self._open_dir(core.APP_DIR)).pack(side="left", padx=(0, 6))
        ttk.Button(r2, text="打开日志目录", command=self._open_log_dir).pack(side="left", padx=(0, 6))
        r3 = ttk.Frame(tools)
        r3.pack(fill="x", pady=(8, 0))
        self.progress = ttk.Progressbar(r3, mode="determinate", maximum=100, length=320)
        self.progress.pack(side="left", padx=(0, 10))
        self.progress_var = tk.StringVar(value="工具下载进度将显示在此处")
        ttk.Label(r3, textvariable=self.progress_var, foreground="#6b7280").pack(side="left")
        ttk.Label(tools, text="说明：下载保存在程序目录 tools/ 与 vendor/ 下，不会改动系统环境；"
                              "也可自行安装 scrcpy 并加入 PATH。",
                  foreground="#6b7280").pack(anchor="w", pady=(6, 0))

    # ---------- 守护与自启 ----------
    def _build_daemon_tab(self) -> None:
        tab = self.tab_daemon

        box_state = ttk.LabelFrame(tab, text="后台守护（关闭主界面后仍持续生效）", padding=10)
        box_state.pack(fill="x", pady=(0, 8))
        self.daemon_state_var = tk.StringVar(value="后台守护：检测中…")
        ttk.Label(box_state, textvariable=self.daemon_state_var,
                  font=("Microsoft YaHei UI", 12, "bold"), foreground="#047857").pack(anchor="w", pady=(0, 6))
        r = ttk.Frame(box_state)
        r.pack(fill="x")
        ttk.Button(r, text="启动后台守护", command=self.daemon_start).pack(side="left", padx=(0, 6))
        ttk.Button(r, text="停止后台守护", command=self.daemon_stop).pack(side="left", padx=(0, 6))
        ttk.Button(r, text="立即检测并重连一次", command=self.daemon_check_once).pack(side="left", padx=(0, 6))
        ttk.Button(r, text="查看守护日志", command=self._open_watchdog_log).pack(side="left")
        ttk.Label(box_state, text="后台守护每次检测记忆的无线地址，断线自动 adb connect；"
                                  "日志位于 logs/watchdog.log，PID 位于 logs/watchdog.pid。",
                  foreground="#6b7280").pack(anchor="w", pady=(6, 0))

        box_auto = ttk.LabelFrame(tab, text="登录自启", padding=10)
        box_auto.pack(fill="x", pady=(0, 8))
        self.v_autostart = tk.BooleanVar(value=core.autostart_installed())
        ttk.Checkbutton(box_auto, text="登录 Windows 时自动启动后台守护",
                        variable=self.v_autostart, command=self._toggle_autostart).pack(anchor="w")
        self.autostart_info_var = tk.StringVar(value="")
        ttk.Label(box_auto, textvariable=self.autostart_info_var, foreground="#6b7280",
                  wraplength=1100).pack(anchor="w", pady=(4, 0))

        box_strategy = ttk.LabelFrame(tab, text="重连策略（主程序运行期间生效）", padding=10)
        box_strategy.pack(fill="x", pady=(0, 8))
        self.v_watchdog = tk.BooleanVar(value=bool(self.cfg.get("watchdog_enabled", True)))
        self.v_auto_relaunch = tk.BooleanVar(value=bool(self.cfg.get("auto_relaunch_scrcpy", False)))
        ttk.Checkbutton(box_strategy, text="启用自动重连（界面内检测记忆的无线地址）",
                        variable=self.v_watchdog, command=self._sync_watchdog).pack(anchor="w", pady=1)
        ttk.Checkbutton(box_strategy, text="无线恢复后自动拉起控制窗口（后台守护运行时由其执行）",
                        variable=self.v_auto_relaunch, command=self._sync_watchdog).pack(anchor="w", pady=1)
        r2 = ttk.Frame(box_strategy)
        r2.pack(fill="x", pady=3)
        ttk.Label(r2, text="检测间隔（秒）").pack(side="left")
        self.watchdog_interval = ttk.Combobox(r2, width=6, state="readonly",
                                              values=["5", "10", "15", "30", "60"])
        cur_int = str(self.cfg.get("watchdog_interval", 10))
        self.watchdog_interval.set(cur_int if cur_int in ("5", "10", "15", "30", "60") else "10")
        self.watchdog_interval.pack(side="left", padx=(6, 8))
        self.watchdog_interval.bind("<<ComboboxSelected>>", lambda _e: self._sync_watchdog())
        self.watchdog_var = tk.StringVar(value="界面守护：待启动")
        ttk.Label(r2, textvariable=self.watchdog_var, foreground="#047857").pack(side="left", padx=(10, 0))

        ttk.Label(
            tab,
            text="两种方式如何配合：\n"
                 "• 后台守护：独立后台进程，关闭本界面、注销或重启登录后（若开启登录自启）仍持续重连，推荐日常使用。\n"
                 "• 界面内重连：仅在本界面打开时生效；检测到后台守护正在运行时，界面自动让位给后台守护，避免重复操作。\n"
                 "• 能否自动重连取决于手机端 adb 端口是否仍开启：手机重启或切换 Wi-Fi 后 5555 端口会失效，"
                 "此时需插一次 USB 线并运行『无线激活向导』恢复。",
            foreground="#374151", justify="left",
        ).pack(anchor="w", pady=(4, 0))

    def _build_doc_tab(self) -> None:
        wrap = ttk.Frame(self.tab_doc)
        wrap.pack(fill="both", expand=True)
        txt = tk.Text(wrap, wrap="word", font=("Microsoft YaHei UI", 10), bg="#fafafa",
                      relief="solid", borderwidth=1)
        scroll = ttk.Scrollbar(wrap, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=scroll.set)
        txt.insert("1.0", DOC_TEXT)
        txt.configure(state="disabled")
        txt.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

    # ------------------------------------------------------------------ 日志与队列
    def _post(self, fn) -> None:
        self.ui_q.put(fn)

    def _log(self, msg: str, level: str = "INFO") -> None:
        self.backend.log(msg, level)

    def _drain_ui(self) -> None:
        try:
            while True:
                fn = self.ui_q.get_nowait()
                try:
                    fn()
                except Exception as e:
                    self.backend.log(f"UI 回调异常: {e}", "ERROR")
        except queue.Empty:
            pass
        self.after(100, self._drain_ui)

    def _drain_log(self) -> None:
        try:
            added = False
            while True:
                line = self.q.get_nowait()
                m = re.search(r"\[(INFO|WARN|ERROR|OK)\]", line)
                tag = m.group(1).lower() if m else "info"
                self.log_text.configure(state="normal")
                self.log_text.insert("end", line + "\n", tag)
                added = True
            if added:
                self.log_text.see("end")
                # 控制日志体量，避免长时间运行占用内存
                try:
                    last_line = int(self.log_text.index("end-1c").split(".")[0])
                    if last_line > 3000:
                        self.log_text.delete("1.0", "1000.0")
                except Exception:
                    pass
                self.log_text.configure(state="disabled")
        except queue.Empty:
            pass
        self.after(120, self._drain_log)

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    @staticmethod
    def _open_local(path: str) -> None:
        try:
            os.startfile(path)
        except Exception:
            pass

    def _open_dir(self, path: str) -> None:
        try:
            os.makedirs(path, exist_ok=True)
            os.startfile(path)
        except Exception as e:
            self._log(f"无法打开目录 {path}: {e}", "WARN")

    def _open_log_dir(self) -> None:
        self._open_dir(core.LOG_DIR)

    def _open_watchdog_log(self) -> None:
        path = os.path.join(core.LOG_DIR, "watchdog.log")
        if os.path.isfile(path):
            self._open_local(path)
        else:
            messagebox.showinfo("尚无日志", "后台守护尚未产生日志。")

    def _open_downloads(self) -> None:
        self._open_dir(os.path.join(os.path.expanduser("~"), "Downloads"))

    # ------------------------------------------------------------------ 参数同步
    def _sync_options(self) -> None:
        self.cfg.update({
            "no_audio": bool(self.v_no_audio.get()),
            "turn_screen_off": bool(self.v_screen_off.get()),
            "show_touches": bool(self.v_touches.get()),
            "legacy_paste": bool(self.v_legacy.get()),
            "record_on_start": bool(self.v_record.get()),
            "max_size": int(self.max_size.get()),
            "max_fps": int(self.max_fps.get()),
            "video_bit_rate": self.bitrate.get(),
            "video_codec": self.codec.get(),
        })
        core.save_config(self.cfg)

    def _sync_watchdog(self) -> None:
        self.watchdog_on = bool(self.v_watchdog.get())
        self.auto_relaunch_on = bool(self.v_auto_relaunch.get())
        self.cfg["watchdog_enabled"] = self.watchdog_on
        self.cfg["auto_relaunch_scrcpy"] = self.auto_relaunch_on
        try:
            self.cfg["watchdog_interval"] = max(5, int(self.watchdog_interval.get()))
        except Exception:
            self.cfg["watchdog_interval"] = 10
        core.save_config(self.cfg)
        if not self.watchdog_on:
            self.watchdog_var.set("界面守护：已暂停")
        self._log("重连策略已更新：" + ("启用" if self.watchdog_on else "暂停")
                  + f"，间隔 {self.cfg['watchdog_interval']} 秒"
                  + ("，恢复后自动拉起控制窗口" if self.auto_relaunch_on else ""))

    # ------------------------------------------------------------------ 后台守护 / 自启
    def _update_daemon_state(self) -> None:
        running, pid = core.watchdog_status()
        self.daemon_state_var.set(f"后台守护：运行中（PID {pid}）" if running else "后台守护：未运行")
        installed = core.autostart_installed()
        if bool(self.v_autostart.get()) != installed:
            self.v_autostart.set(installed)
        self.autostart_info_var.set(
            ("已安装：" + core.autostart_path()) if installed
            else "未安装：勾选后将在当前用户「启动」文件夹写入 PhoneRemoteWatchdog.bat（不修改系统服务或注册表）。"
        )
        self.after(1500, self._update_daemon_state)

    def _refresh_autostart_ui(self, initial: bool = False) -> None:
        installed = core.autostart_installed()
        if not initial:
            self.v_autostart.set(installed)
        self.autostart_info_var.set(
            ("已安装：" + core.autostart_path()) if installed
            else "未安装：勾选后将在当前用户「启动」文件夹写入 PhoneRemoteWatchdog.bat（不修改系统服务或注册表）。"
        )

    def _toggle_autostart(self) -> None:
        want = bool(self.v_autostart.get())
        if want:
            ok, msg = core.install_autostart()
            if ok:
                self._log(f"已安装登录自启：{msg}", "OK")
            else:
                self.v_autostart.set(False)
                self._log(f"安装登录自启失败：{msg}", "ERROR")
                messagebox.showerror("安装失败", f"无法写入启动项：\n{msg}")
        else:
            ok, msg = core.remove_autostart()
            if ok:
                self._log(f"已移除登录自启：{msg}", "OK")
            else:
                self.v_autostart.set(True)
                self._log(f"移除登录自启失败：{msg}", "ERROR")
                messagebox.showerror("移除失败", f"无法删除启动项：\n{msg}")
        self._refresh_autostart_ui(initial=True)

    def daemon_start(self) -> None:
        def work():
            ok, msg = core.start_watchdog()
            self.backend.log(msg, "OK" if ok else "ERROR")
            self.ui_q.put(self._refresh_daemon_now)
        threading.Thread(target=work, daemon=True).start()
        self.after(600, self._refresh_daemon_now)

    def daemon_stop(self) -> None:
        def work():
            ok, msg = core.stop_watchdog()
            self.backend.log(msg, "OK" if ok else "ERROR")
            self.ui_q.put(self._refresh_daemon_now)
        threading.Thread(target=work, daemon=True).start()
        self.after(600, self._refresh_daemon_now)

    def _refresh_daemon_now(self) -> None:
        running, pid = core.watchdog_status()
        self.daemon_state_var.set(f"后台守护：运行中（PID {pid}）" if running else "后台守护：未运行")

    def daemon_check_once(self) -> None:
        def work():
            self.backend.log("后台守护：执行单次检测并尝试重连…")
            ok = False
            try:
                import watchdog as wd
                ok = wd.check_once(self.cfg, verbose=True)
            except Exception as e:
                self.backend.log(f"单次检测异常: {e}", "ERROR")
            self.backend.log("单次检测完成：" + ("无线在线" if ok else "无线不可用"),
                             "OK" if ok else "WARN")
            self.ui_q.put(lambda: (self.status_var.set("状态：无线在线" if ok else "状态：无线未连接"),
                                   self.refresh_devices()))
        threading.Thread(target=work, daemon=True).start()

    def _watchdog_loop(self) -> None:
        """界面内自动重连；后台守护运行时自动让位，避免重复操作。"""
        last_state: bool | None = None
        last_fail_log = 0.0
        while True:
            sleep_for = 5
            try:
                interval = max(5, int(self.cfg.get("watchdog_interval", 10) or 10))
                sleep_for = interval
                if not self.watchdog_on:
                    self.ui_q.put(lambda: self.watchdog_var.set("界面守护：已暂停"))
                    last_state = None
                    sleep_for = 2
                    continue
                if core.watchdog_status()[0]:
                    self.ui_q.put(lambda: self.watchdog_var.set("界面守护：后台守护运行中，由其接管重连"))
                    last_state = None
                    sleep_for = 3
                    continue
                addr = self.cfg.get("last_wifi_addr") or (
                    f"{self.cfg['wifi_ip']}:{self.cfg.get('wifi_port', 5555)}" if self.cfg.get("wifi_ip") else ""
                )
                if not addr:
                    self.ui_q.put(lambda: self.watchdog_var.set("界面守护：无记忆无线地址"))
                    continue
                self.ui_q.put(lambda a=addr: self.watchdog_var.set(f"界面守护：运行中（目标 {a}）"))
                online = self.backend.is_online(addr)
                if online:
                    if last_state is False:
                        self.backend.log(f"无线已自动恢复：{addr}", "OK")
                        self.ui_q.put(lambda a=addr: self.status_var.set(f"状态：无线已自动恢复 {a}"))
                        self.ui_q.put(self.refresh_devices)
                        if self.auto_relaunch_on and (
                            self.backend.proc is None or self.backend.proc.poll() is not None
                        ):
                            self.backend.start_scrcpy(addr)
                    last_state = True
                else:
                    if last_state is not False:
                        self.backend.log(f"检测到无线断开：{addr}，尝试自动重连…", "WARN")
                        self.ui_q.put(lambda: self.status_var.set("状态：无线断开，自动重连中…"))
                        last_state = False
                    rc, out, _ = self.backend.run(["connect", addr], timeout=12, quiet=True)
                    if self.backend._connect_ok(out):
                        self.backend.log(f"自动重连成功：{addr}", "OK")
                        last_state = None  # 下轮按在线路径记录恢复
                    elif time.time() - last_fail_log > 120:
                        last_fail_log = time.time()
                        self.backend.log(
                            f"自动重连暂未成功（{addr}）；若手机已重启或切换 Wi-Fi，"
                            "请插一次 USB 线并运行『无线激活向导』", "WARN")
                        self.ui_q.put(lambda: self.status_var.set("状态：无线需重新激活"))
            except Exception as e:
                self.backend.log(f"守护线程异常: {e}", "ERROR")
            time.sleep(sleep_for)

    def _refresh_control_label(self) -> None:
        proc = self.backend.proc
        if proc is None:
            self.control_var.set("控制窗口：未运行")
        elif proc.poll() is None:
            self.control_var.set(f"控制窗口：运行中（PID {proc.pid}）")
        else:
            self.control_var.set("控制窗口：已退出")

    def _poll_control_state(self) -> None:
        self._refresh_control_label()
        self.after(1500, self._poll_control_state)

    def _on_scrcpy_exit(self) -> None:
        self._refresh_control_label()

    # ------------------------------------------------------------------ 设备列表与连接
    def refresh_devices(self, initial: bool = False) -> None:
        def work():
            devs = self.backend.list_devices()
            self.ui_q.put(lambda: self._render_devices(devs, initial))
        threading.Thread(target=work, daemon=True).start()

    def _render_devices(self, devs: list[dict], initial: bool = False) -> None:
        self.devices = devs
        for row in self.tree.get_children():
            self.tree.delete(row)
        for d in devs:
            self.tree.insert("", "end", values=(
                d["serial"], d["model"] or "未知型号", d["state"], "Wi-Fi" if d["wifi"] else "USB"
            ))
        if devs:
            online = [d for d in devs if d["state"] == "device"]
            wifi_online = [d for d in online if d["wifi"]]
            kept = [d for d in devs if d["serial"] == self.selected_serial and d["state"] == "device"]
            target = (kept or wifi_online or online or devs)[0]
            self.selected_serial = target["serial"]
            idx = devs.index(target)
            children = self.tree.get_children()
            if idx < len(children):
                self.tree.selection_set(children[idx])
            self._on_select_device()
            if target["state"] == "unauthorized":
                self.status_var.set("状态：待手机授权 USB 调试")
            elif target["wifi"]:
                self.status_var.set("状态：无线已连接")
            else:
                self.status_var.set("状态：USB 已连接")
            if initial and target["state"] == "unauthorized":
                self._log("检测到设备但未授权：请在手机上点击『允许 USB 调试』（勾选始终允许）", "WARN")
            if target["state"] == "device":
                self.refresh_device_info(silent=True)
        else:
            self.status_var.set("状态：未检测到设备")
            if not initial:
                self._log("未检测到设备：请插上 USB 数据线，或完成无线连接后重试", "WARN")

    def _on_select_device(self, _event=None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        item = self.tree.item(sel[0], "values")
        if item:
            self.selected_serial = item[0]
            self.cfg["serial"] = self.selected_serial
            core.save_config(self.cfg)
            self.current_var.set(f"{item[1] or 'Android 设备'}（{item[0]}）")

    def _remembered_text(self) -> str:
        addr = str(self.cfg.get("last_wifi_addr") or "").strip()
        if addr:
            return addr
        if self.cfg.get("wifi_ip"):
            return f"{self.cfg['wifi_ip']}:{self.cfg.get('wifi_port', 5555)}"
        return "未保存"

    def _update_remembered(self) -> None:
        self.remembered_var.set(self._remembered_text())
        if self.cfg.get("wifi_ip"):
            self.wifi_ip_var.set(str(self.cfg["wifi_ip"]))
        if self.cfg.get("wifi_port"):
            self.wifi_port_var.set(str(self.cfg["wifi_port"]))

    def _require_serial(self, allow_unauthorized: bool = False) -> str | None:
        serial = self.selected_serial
        dev = next((d for d in self.devices if d["serial"] == serial), None)
        if not serial or not dev:
            messagebox.showwarning("未选择设备", "请先点击『刷新设备』并在设备列表中选择一台手机。")
            return None
        if dev["state"] == "unauthorized":
            messagebox.showwarning(
                "手机尚未授权调试",
                "请在手机上确认『允许 USB 调试吗？』弹窗：\n"
                "1. 勾选『始终允许使用这台计算机进行调试』\n"
                "2. 点击『允许』\n\n"
                "如未弹出：进入 设置 → 开发者选项 → 开启 USB 调试，并重新插拔数据线。",
            )
            return None
        if dev["state"] != "device" and not allow_unauthorized:
            messagebox.showwarning("设备不可用", f"当前设备状态为 {dev['state']}，请重新连接后再试。")
            return None
        return serial

    def _run_async(self, fn, done=None) -> None:
        if self.busy:
            messagebox.showinfo("请稍候", "已有连接操作正在进行，请稍候片刻。")
            return
        self.busy = True
        self.status_var.set("状态：执行中…")

        def wrapper():
            try:
                result = fn()
            except Exception as e:
                self.backend.log(f"操作异常: {e}", "ERROR")
                result = None
            self.ui_q.put(lambda: self._async_done(result, done))

        threading.Thread(target=wrapper, daemon=True).start()

    def _async_done(self, result, done=None) -> None:
        self.busy = False
        self.refresh_devices()
        if done:
            try:
                done(result)
            except Exception as e:
                self.backend.log(f"完成回调异常: {e}", "ERROR")

    def auto_connect(self) -> None:
        def work():
            self.backend.log("自动连接：优先检测已在线无线设备")
            devs = self.backend.list_devices()
            online = [d for d in devs if d["state"] == "device"]
            wifi = [d for d in online if d["wifi"]]
            if wifi:
                self.selected_serial = wifi[0]["serial"]
                self.cfg["last_wifi_addr"] = wifi[0]["serial"]
                self.cfg["serial"] = wifi[0]["serial"]
                core.save_config(self.cfg)
                self.backend.log(f"已复用在线无线设备：{wifi[0]['serial']}", "OK")
                return True
            ip = self.cfg.get("wifi_ip")
            if ip:
                addr = f"{ip}:{self.cfg.get('wifi_port', 5555)}"
                rc, out, _ = self.backend.run(["connect", addr], timeout=15, quiet=True)
                if self.backend._connect_ok(out):
                    self.selected_serial = addr
                    self.cfg["last_wifi_addr"] = addr
                    self.cfg["serial"] = addr
                    core.save_config(self.cfg)
                    self.backend.log(f"已通过记忆地址连接：{addr}", "OK")
                    return True
                self.backend.log("记忆的无线地址暂不可达，尝试 USB 链路", "WARN")
            usb = [d for d in online if not d["wifi"]]
            if usb:
                self.selected_serial = usb[0]["serial"]
                if self.cfg.get("prefer_wifi", True):
                    self.backend.log("当前仅有 USB 在线：尝试通过 USB 开启无线连接")
                    ok, _ = self.backend.enable_wireless(usb[0]["serial"])
                    if ok:
                        return True
                self.backend.log("无线暂不可用，降级为 USB 有线控制", "WARN")
                return True
            unauth = [d for d in devs if d["state"] == "unauthorized"]
            if unauth:
                self.selected_serial = unauth[0]["serial"]
                self.backend.log("设备已插入但尚未授权：请在手机上允许 USB 调试", "WARN")
                return False
            self.backend.log("无可用设备：请插上 USB 线后点击『无线激活向导』，或启动后台守护等待自动重连", "ERROR")
            return False

        def done(ok):
            self._update_remembered()
            self.status_var.set("状态：已就绪" if ok else "状态：需授权 / 连接设备")

        self._run_async(work, done)

    def connect_manual(self) -> None:
        ip = self.wifi_ip_var.get().strip()
        port = self.wifi_port_var.get().strip() or "5555"
        if not ip or not port.isdigit():
            messagebox.showwarning("地址无效", "请填写手机 IP 地址与数字端口（默认 5555）。")
            return
        addr = f"{ip}:{port}"

        def work():
            self.backend.log(f"连接无线地址 {addr}")
            rc, out, err = self.backend.run(["connect", addr], timeout=15, quiet=True)
            ok = self.backend._connect_ok(out)
            if ok:
                self.cfg["wifi_ip"] = ip
                self.cfg["wifi_port"] = int(port)
                self.cfg["last_wifi_addr"] = addr
                self.cfg["serial"] = addr
                self.selected_serial = addr
                core.save_config(self.cfg)
                self.backend.log(f"已连接：{addr}", "OK")
            else:
                self.backend.log(f"连接失败：{out or err}（手机重启后请先运行『无线激活向导』）", "ERROR")
            return ok

        def done(ok):
            self._update_remembered()
            self.status_var.set(f"状态：无线已连接 {addr}" if ok else "状态：无线连接失败")

        self._run_async(work, done)

    def connect_remembered(self) -> None:
        addr = str(self.cfg.get("last_wifi_addr") or "").strip()
        if not addr:
            if self.cfg.get("wifi_ip"):
                addr = f"{self.cfg['wifi_ip']}:{self.cfg.get('wifi_port', 5555)}"
            else:
                messagebox.showinfo("未保存地址", "尚无记忆的无线地址。请先完成一次『无线激活向导』或『无线调试配对』。")
                return
        host, _, port = addr.rpartition(":")
        if host and port.isdigit():
            self.wifi_ip_var.set(host)
            self.wifi_port_var.set(port)
        self.connect_manual()

    def forget_wireless(self) -> None:
        self.cfg["last_wifi_addr"] = ""
        self.cfg["wifi_ip"] = ""
        core.save_config(self.cfg)
        self.wifi_ip_var.set("")
        self.remembered_var.set("未保存")
        self._log("已忘记记忆的无线地址")

    def pair_ui(self) -> None:
        addr = self.pair_addr.get().strip()
        code = self.pair_code.get().strip()
        conn_port = self.pair_conn_port.get().strip() or "5555"
        parts = addr.rsplit(":", 1)
        if len(parts) != 2 or not parts[1].strip().isdigit() or not code:
            messagebox.showwarning(
                "参数不完整",
                "请填写手机『无线调试』页面显示的 IP:配对端口 与 6 位配对码。\n"
                "配对地址示例：192.168.1.20:37123\n"
                "注：若手机开发者选项中没有『无线调试』，请改用『无线激活向导』。",
            )
            return
        if not conn_port.isdigit():
            messagebox.showwarning("参数不完整", "连接端口应为数字，默认 5555。")
            return
        host, pport = parts[0].strip(), parts[1].strip()
        self.cfg["pair_port"] = pport if pport.isdigit() else ""
        core.save_config(self.cfg)

        def work():
            return self.backend.pair_wireless(host, pport, code, conn_port)

        def done(ok):
            self._update_remembered()
            self.status_var.set("状态：无线已配对并连接" if ok else "状态：配对失败")
            if ok:
                self.pair_code.delete(0, "end")

        self._run_async(work, done)

    def open_wizard(self) -> None:
        """无线激活向导：USB 授权 → 读取 IP → tcpip 激活 → 记忆地址。"""
        win = tk.Toplevel(self)
        win.title("无线激活向导")
        win.geometry("620x470")
        win.transient(self)
        ttk.Label(win, text="无线连接分步激活（通过 USB 开启 adb TCP/IP，无需手机端『无线调试』开关）",
                  font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w", padx=14, pady=(12, 8))
        self.wizard_steps: list[tk.StringVar] = []
        for i, label in enumerate([
            "1. 检测 USB 连接与调试授权",
            "2. 读取手机 WLAN IP",
            "3. 执行 adb tcpip 并连接无线",
            "4. 记忆地址并给出稳定性建议",
        ], 1):
            var = tk.StringVar(value=f"{label} —— 待执行")
            self.wizard_steps.append(var)
            ttk.Label(win, textvariable=var, wraplength=580).pack(anchor="w", padx=14, pady=3)

        r = ttk.Frame(win)
        r.pack(fill="x", padx=14, pady=(8, 2))
        ttk.Label(r, text="若自动读取 IP 失败，可手动填写手机 WLAN IP：").pack(side="left")
        manual_ip_var = tk.StringVar(value=str(self.cfg.get("wifi_ip") or ""))
        ttk.Entry(r, textvariable=manual_ip_var, width=16).pack(side="left", padx=(6, 0))

        ttk.Label(win, text="提示：手机重启或切换 Wi-Fi 后 5555 端口会失效，插上 USB 线重新运行本向导即可恢复。"
                            "建议在路由器中为手机绑定固定 IP，并关闭该 Wi-Fi 的「随机 MAC」。",
                  foreground="#6b7280", wraplength=580).pack(anchor="w", padx=14, pady=(6, 4))
        bar = ttk.Frame(win)
        bar.pack(fill="x", padx=14, pady=10)
        run_btn = ttk.Button(bar, text="开始检测并激活")
        run_btn.pack(side="left", padx=(0, 8))
        ttk.Button(bar, text="关闭", command=win.destroy).pack(side="left")

        def work():
            def set_step(i: int, text: str):
                self.ui_q.put(lambda: self.wizard_steps[i].set(text))

            self.ui_q.put(lambda: run_btn.configure(state="disabled"))
            try:
                devs = self.backend.list_devices()
                usb = [d for d in devs if not d["wifi"] and d["state"] == "device"]
                unauth = [d for d in devs if not d["wifi"] and d["state"] == "unauthorized"]
                if not usb:
                    reason = "手机待点『允许 USB 调试』" if unauth else "未检测到 USB 设备，请插上数据线"
                    set_step(0, "1. 检测 USB 连接与调试授权 —— 失败：" + reason)
                    return
                serial = usb[0]["serial"]
                set_step(0, f"1. 检测 USB 连接与调试授权 —— 通过（{serial}）")
                ip = self.backend.get_phone_ip(serial)
                if not ip:
                    manual = manual_ip_var.get().strip()
                    if manual:
                        ip = manual
                if not ip:
                    set_step(1, "2. 读取手机 WLAN IP —— 失败：请确认手机已连接 Wi-Fi，或在上方手动填写 IP")
                    return
                set_step(1, f"2. 读取手机 WLAN IP —— 通过（{ip}）")
                port = int(self.cfg.get("wifi_port") or 5555)
                ok, _ = self.backend.enable_wireless(serial)
                set_step(2, f"3. 执行 adb tcpip {port} 并连接无线 —— " + ("成功" if ok else "失败，详见运行日志"))
                if ok:
                    self.ui_q.put(self._update_remembered)
                    self.ui_q.put(self.refresh_devices)
                    set_step(3, f"4. 记忆地址 —— 已保存 {ip}:{port}，现在可以拔掉 USB 数据线")
                    self.backend.log(
                        f"稳定性建议：在路由器 DHCP 中为手机绑定固定 IP {ip}，并关闭该 Wi-Fi 的「随机 MAC」，"
                        "否则固定 IP 绑定会失效", "OK")
                else:
                    set_step(3, "4. 记忆地址 —— 未执行")
            finally:
                self.ui_q.put(lambda: run_btn.configure(state="normal"))

        run_btn.configure(command=lambda: threading.Thread(target=work, daemon=True).start())

    # ------------------------------------------------------------------ 远程控制
    def start_control(self, read_only: bool) -> None:
        self._sync_options()
        serial = self._require_serial()
        if not serial:
            return
        if self.backend.proc is not None and self.backend.proc.poll() is None:
            messagebox.showinfo("控制窗口已开启", "检测到控制窗口已在运行；如需重新启动，请先点击『停止控制窗口』。")
            return
        ok = self.backend.start_scrcpy(serial, read_only=read_only)
        if ok:
            self.control_var.set("控制窗口：启动中…")

    def stop_control(self) -> None:
        self.backend.stop_scrcpy()
        self._refresh_control_label()

    def screenshot(self) -> None:
        serial = self._require_serial()
        if not serial:
            return

        def work():
            path = self.backend.capture_screenshot(serial)
            if path:
                self.ui_q.put(lambda p=path: self._open_local(p))

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------ 文件与媒体
    def _default_local_dir(self) -> str:
        d = str(self.cfg.get("last_local_dir") or "")
        if d and os.path.isdir(d):
            return d
        dl = os.path.join(os.path.expanduser("~"), "Downloads")
        return dl if os.path.isdir(dl) else os.path.expanduser("~")

    def _remember_local_dir(self, path: str) -> None:
        if path and os.path.isdir(path):
            self.cfg["last_local_dir"] = path
            core.save_config(self.cfg)

    def _save_push_target(self) -> None:
        target = self.push_target_var.get().strip() or "/sdcard/Download/"
        self.cfg["push_target"] = target
        core.save_config(self.cfg)
        self._log(f"推送目标目录已保存：{target}")

    def push_files(self) -> None:
        serial = self._require_serial()
        if not serial:
            return
        files = filedialog.askopenfilenames(title="选择要推送到手机的文件（可多选）", initialdir=self._default_local_dir())
        if not files:
            return
        target = self.push_target_var.get().strip() or "/sdcard/Download/"
        self.cfg["push_target"] = target
        core.save_config(self.cfg)
        self._remember_local_dir(os.path.dirname(files[0]))

        def work():
            ok = self.backend.push_paths(serial, list(files), target)
            if ok:
                self.ui_q.put(lambda: self.remote_go(silent=True))

        threading.Thread(target=work, daemon=True).start()

    def install_apk(self) -> None:
        serial = self._require_serial()
        if not serial:
            return
        path = filedialog.askopenfilename(
            title="选择要安装的 APK", initialdir=self._default_local_dir(),
            filetypes=[("APK 安装包", "*.apk"), ("所有文件", "*.*")],
        )
        if not path:
            return
        self._remember_local_dir(os.path.dirname(path))
        self.status_var.set("状态：正在安装 APK…")
        threading.Thread(target=self.backend.install_apk, args=(serial, path), daemon=True).start()

    def remote_go(self, path=None, silent: bool = False) -> None:
        if not silent:
            serial = self._require_serial()
        else:
            serial = self.selected_serial
            if not serial or not any(d["serial"] == serial and d["state"] == "device" for d in self.devices):
                return
        if not serial:
            return
        if path is None:
            path = self.remote_path_var.get().strip() or "/sdcard/Download/"
        norm = posixpath.normpath(path)
        if not norm.startswith("/"):
            norm = "/" + norm
        self.remote_path_var.set(norm)
        self.cfg["remote_path"] = norm
        core.save_config(self.cfg)
        self.remote_status_var.set(f"正在读取 {norm} …")

        def work():
            ok, items, err = self.backend.list_remote(serial, norm)
            self.ui_q.put(lambda: self._render_remote(ok, items, err, norm))

        threading.Thread(target=work, daemon=True).start()

    def _render_remote(self, ok: bool, items: list[dict], err: str, path: str) -> None:
        self.remote_items = items
        for row in self.remote_tree.get_children():
            self.remote_tree.delete(row)
        if not ok and not items:
            self.remote_status_var.set(f"读取失败：{err[:120] or '无权限或路径不存在'}")
            return
        for idx, it in enumerate(items):
            self.remote_tree.insert("", "end", iid=str(idx), values=(it["name"], "目录" if it["is_dir"] else "文件"))
        self.remote_status_var.set(f"{path} · 共 {len(items)} 项 · 双击目录进入，选中后拉取或推送")

    def _remote_double_click(self, _event=None) -> None:
        sel = self.remote_tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if idx < 0 or idx >= len(self.remote_items):
            return
        item = self.remote_items[idx]
        current = self.remote_path_var.get().strip() or "/"
        full = posixpath.join(current, item["name"])
        if item["is_dir"]:
            self.remote_go(full)
        else:
            self.pull_selected()

    def remote_up(self) -> None:
        current = self.remote_path_var.get().strip() or "/"
        parent = posixpath.dirname(current.rstrip("/")) or "/"
        if parent == current:
            return
        self.remote_go(parent)

    def _selected_remote_items(self) -> list[dict]:
        out = []
        for iid in self.remote_tree.selection():
            try:
                idx = int(iid)
                out.append(self.remote_items[idx])
            except Exception:
                continue
        return out

    def pull_selected(self) -> None:
        serial = self._require_serial()
        if not serial:
            return
        selected = self._selected_remote_items()
        if not selected:
            messagebox.showinfo("未选择项目", "请先在列表中选中要拉取的文件或目录（可按住 Ctrl / Shift 多选）。")
            return
        local_dir = filedialog.askdirectory(title="选择电脑保存目录", initialdir=self._default_local_dir())
        if not local_dir:
            return
        self._remember_local_dir(local_dir)
        current = self.remote_path_var.get().strip() or "/"
        remotes = [posixpath.join(current, it["name"]) for it in selected]
        self.status_var.set("状态：正在从手机拉取…")

        def work():
            for r in remotes:
                self.backend.pull_path(serial, r, local_dir)
            self.backend.log(f"拉取任务结束，保存目录：{local_dir}", "OK")
            self.ui_q.put(lambda: self.status_var.set("状态：拉取完成"))

        threading.Thread(target=work, daemon=True).start()

    def push_to_current_remote(self) -> None:
        serial = self._require_serial()
        if not serial:
            return
        target = self.remote_path_var.get().strip() or "/sdcard/"
        files = filedialog.askopenfilenames(title="选择要推送到该目录的文件", initialdir=self._default_local_dir())
        if not files:
            return
        self._remember_local_dir(os.path.dirname(files[0]))

        def work():
            self.backend.push_paths(serial, list(files), target)
            self.ui_q.put(lambda: self.remote_go(target, silent=True))

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------ 剪贴板
    def _clip_get(self) -> str:
        """读取电脑剪贴板：优先 Win32 API，失败时回退 Tk 剪贴板。"""
        try:
            text = core.WinClipboard.get_text()
            if text:
                return text
        except Exception:
            pass
        try:
            return self.clipboard_get()
        except Exception:
            return ""

    def _clip_set(self, text: str) -> bool:
        """写入电脑剪贴板：优先 Win32 API（应用退出后仍保留），失败时回退 Tk 剪贴板。"""
        try:
            if core.WinClipboard.set_text(text):
                return True
        except Exception:
            pass
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
            self.update_idletasks()
            return True
        except Exception:
            return False

    def _set_clip_preview(self, text: str) -> None:
        self.clip_preview.configure(state="normal")
        self.clip_preview.delete("1.0", "end")
        self.clip_preview.insert("1.0", text)
        self.clip_preview.configure(state="disabled")

    def _apply_phone_clipboard(self, text: str) -> None:
        """在主线程把手机剪贴板写入电脑剪贴板并刷新预览。"""
        if self._clip_set(text):
            self._set_clip_preview(text)
            self.clip_state.set("助手状态：已从手机读取剪贴板")
        else:
            self.clip_state.set("助手状态：读取成功，但写入电脑剪贴板失败")
            self._log("写入电脑剪贴板失败，请检查剪贴板是否被其他程序占用", "WARN")

    def refresh_clip_preview(self) -> None:
        try:
            text = self._clip_get()
        except Exception as e:
            text = ""
            self._log(f"读取电脑剪贴板失败: {e}", "WARN")
        self._set_clip_preview(text)

    def _preview_text(self) -> str:
        return self.clip_preview.get("1.0", "end-1c")

    def deploy_clip(self) -> None:
        serial = self._require_serial()
        if not serial:
            return

        def work():
            self.backend.refresh_tools()
            if not (os.path.isfile(self.backend.clip_helper) and os.path.isfile(self.backend.clip_script)):
                self.backend.log("本地未找到剪贴板助手组件，先自动下载 adb-clip…")
                try:
                    core.download_clip_helper(self.cfg, progress_cb=self._proc_progress, log=self.backend.log)
                    self.backend.refresh_tools()
                except Exception as e:
                    self.backend.log(f"下载剪贴板助手失败: {e}", "ERROR")
                    return False
            return self.backend.deploy_clipboard_helper(serial)

        def done(ok):
            self.clip_state.set("助手状态：已部署（需手机亮屏解锁）" if ok else "助手状态：部署失败（详见日志）")

        self._run_async(work, done)

    def pc_to_phone(self) -> None:
        serial = self._require_serial()
        if not serial:
            return
        text = self._clip_get()
        if not text:
            messagebox.showinfo("剪贴板为空", "电脑剪贴板中没有文本内容。")
            return
        if not self.backend.clipboard_helper_ready(serial):
            messagebox.showinfo(
                "尚未部署剪贴板助手",
                "adb-clip 辅助组件尚未部署到手机。\n\n"
                "• 直接方式：在 scrcpy 控制窗口中按 Ctrl+V，将电脑剪贴板粘贴到手机（无需助手）；\n"
                "• 独立写入：点击『部署 / 更新剪贴板助手』后再使用本按钮（需手机亮屏解锁）。",
            )
            return

        def work():
            ok = self.backend.clipboard_to_phone(serial, text)
            return ok

        def done(ok):
            if ok:
                self.clip_state.set(f"助手状态：已就绪（已写入 {len(text)} 字符）")

        self._run_async(work, done)

    def send_preview_to_phone(self) -> None:
        serial = self._require_serial()
        if not serial:
            return
        text = self._preview_text()
        if not text:
            messagebox.showinfo("预览为空", "预览内容为空：请先在电脑上复制文本，再点击『刷新预览』。")
            return
        self.refresh_clip_preview()
        text = self._preview_text()
        if not text:
            messagebox.showinfo("预览为空", "预览内容为空：请先在电脑上复制文本，再点击『刷新预览』。")
            return
        if self._clip_get() != text:
            if not self._clip_set(text):
                messagebox.showwarning("写入失败", "无法将预览内容写回电脑剪贴板，请重试。")
                return
        if not self.backend.clipboard_helper_ready(serial):
            messagebox.showinfo(
                "尚未部署剪贴板助手",
                "如需独立写入手机剪贴板，请先点击『部署 / 更新剪贴板助手』（需手机亮屏解锁）。\n"
                "也可以直接在控制窗口按 Ctrl+V 粘贴当前电脑剪贴板内容。",
            )
            return

        def work():
            return self.backend.clipboard_to_phone(serial, text)

        self._run_async(work)

    def phone_to_pc(self) -> None:
        serial = self._require_serial()
        if not serial:
            return
        if not self.backend.clipboard_helper_ready(serial):
            messagebox.showinfo(
                "尚未部署剪贴板助手",
                "scrcpy 运行时会自动把手机剪贴板变化同步到电脑；\n"
                "如需独立读取手机剪贴板，请先点击『部署 / 更新剪贴板助手』（需手机亮屏解锁）。",
            )
            return

        def work():
            text = self.backend.clipboard_from_phone(serial)
            if text:
                self.backend.log(f"手机剪贴板已同步到电脑（{len(text)} 字符）", "OK")
                self.ui_q.put(lambda t=text: self._apply_phone_clipboard(t))
            else:
                self.backend.log("手机剪贴板为空或读取失败（请确认手机已亮屏解锁）", "WARN")

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------ 通知
    def _set_notif_text(self, text: str) -> None:
        self.notif_text.configure(state="normal")
        self.notif_text.delete("1.0", "end")
        self.notif_text.insert("1.0", text)
        self.notif_text.configure(state="disabled")

    def refresh_notifications(self) -> None:
        serial = self._require_serial()
        if not serial:
            return
        self.notif_status_var.set("正在读取通知快照…")

        def work():
            text = self.backend.dump_notifications(serial)
            lines = len(text.splitlines())
            self._notifications_text = text
            self.backend.log(f"通知快照读取完成：{lines} 行（Android 9+ 可能隐藏正文）",
                             "OK" if text else "WARN")
            self.ui_q.put(lambda: (self._set_notif_text(text or "（未读取到通知内容）"),
                                   self.notif_status_var.set(f"共 {lines} 行 · {core.now_str()}")))

        threading.Thread(target=work, daemon=True).start()

    def save_notifications(self) -> None:
        text = self._notifications_text
        if not text.strip():
            messagebox.showinfo("尚无内容", "请先点击『刷新通知快照』读取手机通知。")
            return
        core.ensure_log_dirs()
        path = os.path.join(core.SNACK_DIR, f"notifications_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt")
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            self._log(f"通知快照已保存：{path}", "OK")
            self.notif_status_var.set(f"已保存：{path}")
        except Exception as e:
            self._log(f"保存通知快照失败：{e}", "ERROR")

    # ------------------------------------------------------------------ 设备与诊断
    def refresh_device_info(self, silent: bool = False) -> None:
        serial = self.selected_serial
        dev = next((d for d in self.devices if d["serial"] == serial), None)
        if not serial or not dev or dev["state"] != "device":
            if not silent:
                serial = self._require_serial(allow_unauthorized=True)
                if not serial:
                    return
            else:
                return
        if silent and serial == self._last_info_serial:
            return
        self._last_info_serial = serial

        def work():
            rows = self.backend.collect_device_info(serial)
            self.ui_q.put(lambda: self._apply_device_info(rows))

        threading.Thread(target=work, daemon=True).start()

    def _apply_device_info(self, rows: list[tuple[str, str]]) -> None:
        for key, value in rows:
            if key in self.info_vars:
                self.info_vars[key].set(value)

    def check_inject(self) -> None:
        serial = self._require_serial()
        if not serial:
            return

        def work():
            rc, out, err = self.backend.run(["-s", serial, "shell", "input", "keyevent", "0"], timeout=15)
            combined = out + err
            if "INJECT_EVENTS" in combined or "Permission Denial" in combined:
                self.backend.log("输入注入权限不足：请在手机『开发者选项』开启『USB 调试（安全设置）』并重启手机", "ERROR")
            elif rc == 0:
                self.backend.log("输入注入权限正常，键鼠 / 触控控制可用", "OK")
            else:
                self.backend.log(f"输入注入检测返回异常：{combined[:300]}", "WARN")

        threading.Thread(target=work, daemon=True).start()

    def _render_diagnostics(self, items: list[tuple[str, str]]) -> None:
        self.diag_text.configure(state="normal")
        self.diag_text.delete("1.0", "end")
        for level, text in items:
            tag = level.lower() if level in ("INFO", "OK", "WARN", "ERROR") else "info"
            self.diag_text.insert("end", f"[{level}] {text}\n", tag)
        self.diag_text.configure(state="disabled")

    def run_diagnostics(self) -> None:
        serial = ""
        dev = next((d for d in self.devices if d["serial"] == self.selected_serial), None)
        if dev and dev["state"] == "device":
            serial = self.selected_serial

        def work():
            items = self.backend.collect_diagnostics(serial)
            self.ui_q.put(lambda: self._render_diagnostics(items))
            self.backend.log("环境自检完成，结果见『设备与诊断』页", "OK")

        threading.Thread(target=work, daemon=True).start()

    def export_diagnostics(self) -> None:
        content = self.diag_text.get("1.0", "end-1c").strip()
        if not content:
            messagebox.showinfo("尚无诊断结果", "请先点击『运行环境自检』。")
            return
        core.ensure_log_dirs()
        path = os.path.join(core.LOG_DIR, f"diagnostic_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt")
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(content + "\n")
            self._log(f"诊断报告已导出：{path}", "OK")
            self._open_local(path)
        except Exception as e:
            self._log(f"导出诊断报告失败：{e}", "ERROR")

    # ------------------------------------------------------------------ 工具链
    def _refresh_tool_status(self) -> None:
        self.backend.refresh_tools()
        adb = self.backend.adb
        scr = self.backend.scrcpy
        helper_ok = os.path.isfile(self.backend.clip_helper) and os.path.isfile(self.backend.clip_script)
        self.tool_adb_var.set("adb：" + (adb if adb else "未找到（可点击下方按钮一键下载 scrcpy，其中已包含 adb）"))
        self.tool_scrcpy_var.set("scrcpy：" + (scr if scr else "未找到（点击下方按钮下载官方版本）"))
        self.tool_clip_var.set(
            "剪贴板助手：" + (f"已就绪（{self.backend.clip_helper}）" if helper_ok
                              else "未下载（可选组件，点击『下载剪贴板助手』）")
        )

    def redetect_tools(self) -> None:
        self._refresh_tool_status()
        self._log(f"工具检测：adb={self.backend.adb or '未找到'}", "OK" if self.backend.adb else "WARN")
        self._log(f"工具检测：scrcpy={self.backend.scrcpy or '未找到'}", "OK" if self.backend.scrcpy else "WARN")

    def _apply_progress(self, text: str, frac) -> None:
        self.progress_var.set(text)
        try:
            self.progress["value"] = max(0.0, min(1.0, float(frac))) * 100
        except Exception:
            pass

    def _post_progress(self, text: str, frac) -> None:
        self.ui_q.put(lambda t=text, f=frac: self._apply_progress(t, f))

    def _proc_progress(self, done: int, total: int) -> None:
        if total > 0:
            frac = done / total
            text = f"下载中 {done / 1048576:.1f} / {total / 1048576:.1f} MB（{frac * 100:.0f}%）"
        else:
            frac = 0.0
            text = f"下载中 {done / 1048576:.1f} MB"
        self._post_progress(text, frac)

    def _finish_download(self, ok: bool, msg: str) -> None:
        self.downloading = False
        self.btn_dl_scrcpy.configure(state="normal")
        self.btn_dl_clip.configure(state="normal")
        self._refresh_tool_status()
        self.progress_var.set(msg)
        if ok:
            self.progress["value"] = 100
        self._log(msg, "OK" if ok else "ERROR")

    def download_scrcpy_ui(self) -> None:
        if self.downloading:
            messagebox.showinfo("请稍候", "已有下载任务正在进行。")
            return
        self.downloading = True
        self.btn_dl_scrcpy.configure(state="disabled")
        self.btn_dl_clip.configure(state="disabled")
        self._apply_progress("准备下载 scrcpy…", 0.0)

        def work():
            try:
                exe = core.download_scrcpy(self.cfg, progress_cb=self._proc_progress, log=self.backend.log)
                self.ui_q.put(lambda: self._finish_download(True, f"scrcpy 已就绪：{exe}"))
            except Exception as e:
                self.backend.log(f"下载 scrcpy 失败：{e}", "ERROR")
                self.ui_q.put(lambda: self._finish_download(False, f"下载失败：{e}"))

        threading.Thread(target=work, daemon=True).start()

    def download_clip_ui(self) -> None:
        if self.downloading:
            messagebox.showinfo("请稍候", "已有下载任务正在进行。")
            return
        self.downloading = True
        self.btn_dl_scrcpy.configure(state="disabled")
        self.btn_dl_clip.configure(state="disabled")
        self._apply_progress("准备下载剪贴板助手…", 0.0)

        def work():
            try:
                core.download_clip_helper(self.cfg, progress_cb=self._proc_progress, log=self.backend.log)
                self.ui_q.put(lambda: self._finish_download(True, "剪贴板助手组件已下载到 vendor/"))
            except Exception as e:
                self.backend.log(f"下载剪贴板助手失败：{e}", "ERROR")
                self.ui_q.put(lambda: self._finish_download(False, f"下载失败：{e}"))

        threading.Thread(target=work, daemon=True).start()


DOC_TEXT = """PhoneRemote 使用说明与功能边界（通用 Android）

一、首次配置（手机端，一次性）
1. 打开开发者选项：设置 → 关于手机 → 连续点击「版本号」7 次（部分机型为「HarmonyOS 版本」「MIUI 版本」等）。
2. 在「开发者选项」中开启：
   - USB 调试
   - USB 调试（安全设置）  ← 华为 / 荣耀等机型的关键项，不开则键鼠与触控注入会被拒绝，开启后需重启手机
   - 无线调试（Android 11 及以上提供，用于免线配对；部分 HarmonyOS 4 机型没有此开关，可直接用 USB 激活无线）
   - 仅充电模式下允许 ADB 调试（如需仅充电时连接）
3. 用 USB 数据线连接电脑，手机通知栏选择「传输文件」，在「允许 USB 调试吗？」弹窗中勾选
   「始终允许使用这台计算机进行调试」→ 允许。

二、连接策略（无线优先，有线兜底）
- 自动连接：优先复用已在线无线设备 → 尝试已记忆地址 → 仅有 USB 时自动执行 adb tcpip 5555 激活无线
  → 仍失败则直接用 USB 控制。
- 无线激活向导：插上 USB 线后点击，分步完成「检测 USB 授权 → 读取手机 WLAN IP → tcpip 激活并连接 → 记忆地址」。
- 无线调试配对（Android 11+）：在手机「无线调试」中查看 IP:配对端口 与 6 位配对码，填入后免线连接。
- 指定地址连接：手动填写手机 IP 与端口即可连接；也可点击「直连记忆」。
- 注意：手机重启、切换 Wi-Fi 或 adb 服务重启后，5555 端口会失效，需要插一次 USB 线重新激活或重新配对。
- 断线自动重连：「守护与自启」页可启用界面内自动重连，或启动后台守护（关闭主界面后仍生效），
  并可勾选「登录 Windows 时自动启动后台守护」。

三、可实现功能（均已图形化）
[稳定] 手机画面实时查看：可调最大边长 / 帧率 / 码率 / 编码器，可选只读模式
[稳定] 鼠标点击、滑动、拖拽与键盘输入；右键=返回，中键=主页，滚轮=上下滑动
[稳定] 剪贴板双向同步：scrcpy 原生同步（手机 → 电脑自动；电脑 → 手机在控制窗口按 Ctrl+V）
[稳定] 截图、录屏（启动控制时勾选录制 MP4）、文件推送 / 拉取、远程目录浏览、APK 安装
[可选] 剪贴板独立读写与通知快照（adb-clip 助手，需手机亮屏解锁）
[可选] 在线获取 scrcpy 与剪贴板助手、一键安装登录自启、环境自检与诊断报告

四、受限项与非目标
[限制] 首次无线连接通常需要一次 USB 授权或 Android 11+ 无线调试配对；路由器需关闭 AP 隔离
[限制] 银行、支付、DRM 版权类应用会禁止截屏或黑屏，属于系统级保护，无合法绕过方式
[限制] 锁屏状态下无法读取剪贴板，部分输入也无法注入；请先亮屏解锁
[限制] Android 9+ 对通知正文有系统级限制，dumpsys 快照可能只包含结构信息
[限制] 部分机型缺少「无线调试」开关，可改用本程序「无线激活向导」通过 USB 开启无线端口
[限制] 中文粘贴异常时请勾选「兼容粘贴模式」，或直接使用手机输入法输入
[非目标] 手机控制电脑不在本方案范围内

五、常用快捷键（控制窗口内）
右键 = 返回    中键 = 主页    滚轮 = 上下滑动
Ctrl+C / X / V = 复制 / 剪切 / 粘贴
Alt+F = 全屏    Ctrl+Shift+V = 以按键事件注入电脑剪贴板（兼容英文输入）
更多快捷键见 scrcpy 官方文档。

六、排错速查
- adb devices 显示 unauthorized：在手机上点「允许 USB 调试」（勾选始终允许）。
- 报 INJECT_EVENTS / SecurityException：开启「USB 调试（安全设置）」并重启手机。
- 连接成功但黑屏：降低分辨率、切换 h264 编码器，或确认手机已解锁且未被省电策略限制。
- 无线频繁掉线：改 USB 有线连接；在路由器为手机绑定固定 IP；关闭该 Wi-Fi 的「随机 MAC」；关闭手机省电优化。
- 找不到 adb / scrcpy：在「设备与诊断」页点击「重新检测工具」或「一键下载 / 更新 scrcpy」。
- 启动器找不到 Python：在 start_phone_remote.bat 同目录放置 python_path.txt，内容为 python.exe 的完整路径（见 README）。
"""


if __name__ == "__main__":
    if os.name != "nt":
        print("PhoneRemote 当前仅面向 Windows 10/11。")
        sys.exit(1)
    app = App()
    app.mainloop()
