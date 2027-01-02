# -*- coding: utf-8 -*-
"""PhoneRemote ADB 后端：连接、scrcpy、剪贴板、文件、快捷按键与设备诊断。"""

from __future__ import annotations

import os
import posixpath
import queue
import re
import sys
import subprocess
import threading
import time
from datetime import datetime

import core


def _timestamped_path(folder: str, prefix: str, ext: str) -> str:
    """生成带毫秒时间戳且不重名的输出文件路径（同一毫秒内重复调用自动追加序号）。"""
    now = datetime.now()
    stem = f"{prefix}_{now.strftime('%Y%m%d_%H%M%S')}_{now.microsecond // 1000:03d}"
    path = os.path.join(folder, stem + ext)
    n = 1
    while os.path.exists(path):
        path = os.path.join(folder, f"{stem}_{n}{ext}")
        n += 1
    return path


def codec_error_text(err: str) -> bool:
    """判断 scrcpy 的 stderr 是否像"视频编码器不受支持"，用于 H.265 自动回落 H.264。"""
    if not err:
        return False
    low = err.lower()
    mentions_codec = ("h265" in low or "hevc" in low
                      or "video codec" in low or "video encoder" in low
                      or "encoder" in low)
    mentions_failure = ("not support" in low or "unsupported" in low
                        or "could not" in low or "cannot" in low
                        or "fail" in low or "error" in low)
    return mentions_codec and mentions_failure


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
            core.append_log_line(os.path.join(core.LOG_DIR, "phone_remote.log"), line)
        except Exception:
            pass

    def ensure_adb(self) -> bool:
        if not self.adb or not os.path.isfile(self.adb):
            self.adb = core.find_adb(self.cfg)
        if not self.adb:
            self.log("未找到 adb：请到『设备与工具』页点击『一键准备 / 更新工具链』，或将 platform-tools 加入 PATH", "ERROR")
            return False
        return True

    def ensure_scrcpy(self) -> bool:
        if not self.scrcpy or not os.path.isfile(self.scrcpy):
            self.scrcpy = core.find_scrcpy(self.cfg)
        if not self.scrcpy:
            self.log("未找到 scrcpy：请到『设备与工具』页点击『一键准备 / 更新工具链』", "ERROR")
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
    def list_devices(self, quiet: bool = False) -> list[dict]:
        rc, out, err = self.run(["devices", "-l"], timeout=20, quiet=quiet)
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
        port = core.safe_int(self.cfg.get("wifi_port"), 5555, 1)
        ip = self.get_phone_ip(serial)
        if not ip:
            self.log("无法从手机读取 WLAN IP：请确认手机已连接 Wi-Fi，或在向导中手动填写手机 IP", "ERROR")
            return False, ""
        rc, out, err = self.run(["-s", serial, "tcpip", str(port)], timeout=20)
        if rc != 0 or "restarting" not in (out + err).lower():
            self.log(f"adb tcpip {port} 未成功：请检查 USB 调试授权与「USB 调试（安全设置）」", "ERROR")
            return False, ip
        # adbd 切换监听模式会短暂重启：短间隔重试连接，兼顾慢机型与更快的成功反馈
        ok = False
        out = err = ""
        for _ in range(8):
            time.sleep(1.0)
            rc, out, err = self.run(["connect", f"{ip}:{port}"], timeout=20)
            ok = self._connect_ok(out)
            if ok:
                break
        if ok:
            addr = f"{ip}:{port}"
            model = self.get_prop(serial, "ro.product.model")
            core.set_active_addr(self.cfg, addr)
            core.remember_device(self.cfg, addr, model=model, serial=serial)
            core.save_config(self.cfg)
            self.log(f"无线连接已建立：{addr}，现在可以拔掉 USB 数据线", "OK")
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
            addr = f"{host}:{connect_port if str(connect_port).isdigit() else 5555}"
            core.set_active_addr(self.cfg, addr)
            core.remember_device(self.cfg, addr)
            core.save_config(self.cfg)
            self.log(f"无线调试配对并连接成功：{addr}", "OK")
        else:
            self.log(f"配对成功但连接失败：{out or err}", "ERROR")
        return ok

    # ---------- scrcpy 控制 ----------
    def start_scrcpy(self, serial: str, read_only: bool = False) -> bool:
        if not self.ensure_scrcpy():
            return False
        self._codec_fallback = False
        cfg = self.cfg
        record_path: str | None = None
        if cfg.get("record_on_start", False):
            core.ensure_log_dirs()
            record_path = _timestamped_path(core.RECORD_DIR, "record", ".mp4")
            self.log(f"已开启录屏：{record_path}")
        self.record_path = record_path
        model = self.get_prop(serial, "ro.product.model") or "Android"
        return self._launch_scrcpy(serial, read_only, record_path, model)

    def _launch_scrcpy(self, serial: str, read_only: bool,
                       record_path: str | None, model: str) -> bool:
        cfg = self.cfg
        eff = dict(cfg)
        if getattr(self, "_codec_fallback", False):
            eff["video_codec"] = "h264"
        args = core.build_scrcpy_args(
            self.scrcpy, serial, eff, title=f"PhoneRemote - {model}",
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
        relaunched = False

        def watch():
            nonlocal relaunched
            started_at = time.monotonic()
            try:
                out, err = proc.communicate(timeout=None)
                if out:
                    self.log(out[:1500])
                if err:
                    self.log(err[:2000], "WARN")
                self.log(f"scrcpy 已退出 (code={proc.returncode})")
                if "INJECT_EVENTS" in (err or ""):
                    self.log("需要在手机开启『USB 调试（安全设置）』并重启手机后，才能用键鼠控制", "ERROR")
                # H.265 不受设备支持时快速失败：自动回落 H.264 重启一次
                ran = time.monotonic() - started_at
                if (str(cfg.get("video_codec") or "").lower() == "h265"
                        and not getattr(self, "_codec_fallback", False)
                        and ran < 10 and codec_error_text(err or "")):
                    self._codec_fallback = True
                    relaunched = True
                    self.log("当前设备不支持 H.265 编码，已自动改用 H.264 重启投屏", "WARN")
                    self.proc = None
                    self._launch_scrcpy(serial, read_only, record_path, model)
                    return
                if record_path and os.path.isfile(record_path):
                    self.log(f"录屏文件已保存：{record_path}", "OK")
            except Exception as e:
                self.log(f"scrcpy 监听异常: {e}", "ERROR")
            finally:
                if not relaunched:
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
        path = _timestamped_path(core.SHOT_DIR, "screenshot", ".png")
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
        rc, out, _ = self.run(
            ["-s", serial, "shell", "ls", "-1", "/data/local/tmp/clip.jar", "/data/local/tmp/clip"],
            timeout=10, quiet=True)
        # 错误信息行以 "ls:" 开头；只保留正常输出并同时要求 jar 与脚本两个文件存在
        lines = [ln.strip() for ln in out.splitlines() if ln.strip() and not ln.strip().startswith("ls:")]
        found = {os.path.basename(ln.replace("\\", "/")) for ln in lines}
        return {"clip.jar", "clip"} <= found

    def deploy_clipboard_helper(self, serial: str) -> bool:
        # 仅在当前路径缺失时才重新定位，避免覆盖 ensure() 刚下载并校验过的文件（自定义 vendor_dir 旧文件优先级问题）
        if not (self.clip_helper and os.path.isfile(self.clip_helper)
                and os.path.isfile(self.clip_script)):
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
        if getattr(sys, "frozen", False):
            add("INFO", f"运行形态: 独立 exe（无需本机 Python） | {sys.executable}")
        else:
            add("INFO", f"Python {sys.version.split()[0]} | {sys.executable}")
        self.refresh_tools()

        if self.adb:
            rc, so, se = self.run(["version"], timeout=10, quiet=True)
            first = (so or se).splitlines()[0] if (so or se) else ""
            add("OK" if rc == 0 else "WARN", f"adb: {self.adb} | {first}")
        else:
            add("ERROR", "adb 未找到：请点击『一键准备 / 更新工具链』，或将 platform-tools 加入 PATH")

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
            add("ERROR", "scrcpy 未找到：请点击『一键准备 / 更新工具链』")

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

        # 电脑网络类型（无线投屏卡顿排查）
        try:
            p = subprocess.run(
                ["netsh", "wlan", "show", "interfaces"], capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=10,
                creationflags=core.NO_WINDOW,
            )
            txt = p.stdout or ""
            if re.search(r"(?:State|状态)\s*:\s*(connected|已连接)", txt, re.IGNORECASE):
                m = re.search(r"(?:信道|Channel)\s*:\s*(\d+)", txt)
                if m:
                    ch = int(m.group(1))
                    if ch <= 14:
                        add("WARN", f"电脑经 Wi-Fi 连接（信道 {ch}，2.4GHz 频段）：带宽有限，"
                                    f"无线投屏建议改连 5GHz Wi-Fi，或让电脑改用有线网")
                    else:
                        add("OK", f"电脑经 Wi-Fi 连接（信道 {ch}，5GHz 频段）：无线网络条件良好")
                else:
                    add("INFO", "电脑经 Wi-Fi 连接（未能识别频段）")
            else:
                add("OK", "电脑未连接 Wi-Fi（可能为有线网）：无线投屏瓶颈仅在手机侧 Wi-Fi")
        except Exception:
            add("INFO", "未能检测电脑网络类型")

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

    QUICK_ACTIONS = {
        "back": (["shell", "input", "keyevent", "4"], "返回"),
        "home": (["shell", "input", "keyevent", "3"], "主页"),
        "recent": (["shell", "input", "keyevent", "187"], "最近任务"),
        "power": (["shell", "input", "keyevent", "26"], "亮屏 / 息屏"),
        "notifications": (["shell", "cmd", "statusbar", "expand-notifications"], "展开通知栏"),
        "vol_up": (["shell", "input", "keyevent", "24"], "音量 +"),
        "vol_down": (["shell", "input", "keyevent", "25"], "音量 -"),
    }

    def quick_action(self, serial: str, action: str) -> bool:
        """执行手机快捷按键/系统动作（通过 ADB 注入，无需打开投屏窗口）。"""
        if action == "rotate":
            _, out, _ = self.run(["-s", serial, "shell", "settings", "get", "system", "user_rotation"],
                                 timeout=12, quiet=True)
            cur = out.strip().splitlines()[0].strip() if out.strip() else "0"
            target = "0" if cur == "1" else "1"
            self.run(["-s", serial, "shell", "settings", "put", "system", "accelerometer_rotation", "0"],
                     timeout=12, quiet=True)
            rc, out, err = self.run(["-s", serial, "shell", "wm", "user_rotation", target], timeout=15)
            ok = rc == 0
            msg = ("已切换为横屏显示" if target == "1" else "已切换为竖屏显示") if ok else f"切换屏幕方向失败：{(err or out)[:200]}"
            self.log(msg, "OK" if ok else "WARN")
            return ok
        item = self.QUICK_ACTIONS.get(action)
        if not item:
            self.log(f"未知快捷操作：{action}", "ERROR")
            return False
        args, label = item
        rc, out, err = self.run(["-s", serial] + args, timeout=15, quiet=True)
        if rc == 0:
            self.log(f"已执行快捷操作：{label}", "OK")
            return True
        self.log(f"快捷操作失败（{label}）：{(err or out)[:200]}", "ERROR")
        return False

    def create_remote_dir(self, serial: str, parent: str, name: str) -> bool:
        """在手机 parent 目录下新建文件夹（校验名称合法性）。"""
        name = name.strip()
        if not name or "/" in name or "\\" in name or name in (".", "..") or ".." in name:
            self.log(f"文件夹名称无效：{name!r}（不能为空、不能包含 / 或 ..）", "ERROR")
            return False
        parent = parent.strip() or "/sdcard/"
        target = posixpath.join(parent, name)
        rc, out, err = self.run(["-s", serial, "shell", f"mkdir -p {self.shell_quote(target)}"],
                                timeout=20, quiet=True)
        ok = rc == 0
        self.log(f"已在手机创建目录：{target}" if ok else f"创建目录失败：{(err or out)[:200]}",
                 "OK" if ok else "ERROR")
        return ok

    def ensure_clipboard_helper(self, serial: str) -> bool:
        """确保本地与手机端 adb-clip 就绪：本地缺失时自动下载，手机端未部署时自动推送。"""
        self.refresh_tools()
        if not (os.path.isfile(self.clip_helper) and os.path.isfile(self.clip_script)):
            self.log("本地缺少剪贴板助手组件，自动下载 adb-clip…")
            try:
                jar, script = core.download_clip_helper(self.cfg, log=self.log)
            except Exception as e:
                self.log(f"下载剪贴板助手失败：{e}", "ERROR")
                return False
            # 使用本次下载并校验过的路径，而不是重新定位（可能被自定义目录里的旧文件抢占）
            self.clip_helper, self.clip_script = jar, script
        if self.clipboard_helper_ready(serial):
            return True
        return self.deploy_clipboard_helper(serial)
