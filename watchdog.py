# -*- coding: utf-8 -*-
"""PhoneRemote 后台无线守护进程（无界面）。

由主界面「自动重连」页控制启停（或登录自启）。
- 优先按记忆无线地址重连（adb connect）
- 若记忆地址失败，但检测到手机通过 USB 在线，自动读取手机当前 WLAN IP 重新连接，
  可应对手机 DHCP 换 IP 导致的断线，并把新地址回写到配置

命令行（供脚本 / 排错使用）：
  pythonw.exe watchdog.py          常驻后台
  python.exe  watchdog.py --start  启动后台守护
  python.exe  watchdog.py --once   单次检测并重连，成功退出码 0
  python.exe  watchdog.py --stop   停止已运行的守护进程
  python.exe  watchdog.py --status 查看守护运行状态
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from datetime import datetime

import core


def log(msg: str, level: str = "INFO") -> None:
    core.ensure_log_dirs()
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [{level}] {msg}"
    core.append_log_line(os.path.join(core.LOG_DIR, "watchdog.log"), line)


def run_adb(adb: str, args: list[str], timeout: int = 12) -> tuple[int, str, str]:
    try:
        p = subprocess.run(
            [adb] + args, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, creationflags=core.NO_WINDOW,
        )
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
    except Exception as e:
        return -1, "", str(e)


def is_online(adb: str, serial: str) -> bool:
    rc, out, _ = run_adb(adb, ["devices"], timeout=10)
    if rc != 0:
        return False
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[0] == serial and parts[1] == "device":
            return True
    return False


def target_addr(cfg: dict) -> str:
    addr = str(cfg.get("last_wifi_addr") or "").strip()
    if addr:
        return addr
    ip = str(cfg.get("wifi_ip") or "").strip()
    if ip:
        return f"{ip}:{cfg.get('wifi_port', 5555)}"
    return ""


def usb_online_serial(adb: str) -> str:
    """返回当前在线的非 Wi-Fi ADB 设备序列号；没有则返回空字符串。"""
    rc, out, _ = run_adb(adb, ["devices"], timeout=10)
    if rc != 0:
        return ""
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device" and ":" not in parts[0]:
            return parts[0]
    return ""


def phone_wlan_ip(adb: str, serial: str) -> str:
    """读取手机 wlan0 IPv4 地址（用于 USB 兜底自动发现新 IP）。"""
    for args in (
        ["-s", serial, "shell", "ip", "-f", "inet", "addr", "show", "wlan0"],
        ["-s", serial, "shell", "getprop", "dhcp.wlan0.ipaddress"],
    ):
        _, out, _ = run_adb(adb, args, timeout=10)
        m = re.search(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", out)
        if m and not m.group(1).startswith("127."):
            return m.group(1)
    return ""


def try_connect(adb: str, addr: str, cfg: dict) -> bool:
    _, out, _ = run_adb(adb, ["connect", addr], timeout=12)
    low = out.lower()
    if "connected to" in low and "cannot" not in low and "failed" not in low:
        log(f"自动重连成功：{addr}", "OK")
        maybe_relaunch_scrcpy(cfg, addr)
        return True
    return False


def device_model(adb: str, serial: str) -> str:
    _, out, _ = run_adb(adb, ["-s", serial, "shell", "getprop", "ro.product.model"], timeout=8)
    return out.splitlines()[0].strip() if out else ""


def device_title(adb: str, serial: str) -> str:
    model = device_model(adb, serial)
    return f"{core.APP_NAME} - {model}" if model else core.APP_NAME


def maybe_relaunch_scrcpy(cfg: dict, serial: str) -> None:
    if not cfg.get("auto_relaunch_scrcpy", False):
        return
    adb = core.find_adb(cfg)
    scrcpy = core.find_scrcpy(cfg)
    if not scrcpy:
        log("未找到 scrcpy.exe，跳过自动拉起控制窗口", "WARN")
        return
    pid_file = core.SCRCPY_DAEMON_PID_FILE
    if os.path.isfile(pid_file):
        try:
            if core.pid_file_alive(pid_file)[0]:
                return
        except Exception:
            pass
    time.sleep(1.2)
    if adb and not is_online(adb, serial):
        log("设备尚未就绪，放弃本次自动拉起控制窗口", "WARN")
        return
    title = device_title(adb, serial) if adb else core.APP_NAME
    args = core.build_scrcpy_args(scrcpy, serial, cfg, title=title)
    try:
        p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=core.NO_WINDOW)
    except Exception as e:
        log(f"自动拉起 scrcpy 失败: {e}", "ERROR")
        return
    core.ensure_log_dirs()
    try:
        core.write_pid_file(pid_file, p.pid)
    except Exception:
        pass
    log(f"无线恢复后已自动拉起控制窗口 (pid={p.pid})", "OK")



def try_usb_tcpip_recovery(adb: str, usb: str, ip: str, port: str, cfg: dict,
                           verbose: bool = False) -> bool:
    """手机重启导致 5555 未开启时，通过 USB 补执行 adb tcpip（带持久化冷却防抖）。"""
    cooldown = core.safe_int(cfg.get("auto_tcpip_cooldown"), 300, 0)
    last_ts = core.safe_float(cfg.get("_last_auto_tcpip_ts"), 0.0)
    now = time.time()
    remain = cooldown - (now - last_ts)
    if remain > 0:
        if verbose:
            log(f"自动开启无线端口处于冷却期（剩余 {int(remain)}s），本次跳过", "INFO")
        return False
    # 先写冷却时间戳，防止多个入口在冷却窗口内并发重启 adbd
    cfg["_last_auto_tcpip_ts"] = now
    try:
        core.save_config(cfg)
    except Exception:
        pass
    log(f"无线端口未开启（可能手机重启过），通过 USB 自动执行 adb tcpip {port} 恢复无线…", "INFO")
    rc, out, err = run_adb(adb, ["-s", usb, "tcpip", str(port)], timeout=25)
    if rc != 0:
        # 命令失败（如手机关机/授权未完成）不消耗冷却时间，恢复后下一轮仍可立即重试
        cfg["_last_auto_tcpip_ts"] = last_ts
        try:
            core.save_config(cfg)
        except Exception:
            pass
        log(f"USB 激活 tcpip 失败：{(err or out)[:200]}", "WARN")
        return False
    # adbd 切换监听模式会短暂重启：短间隔重试连接，避免固定长时间等待或慢机型首次连接失败
    fresh_ip = ip
    cand = f"{fresh_ip}:{port}"
    connected = False
    for _ in range(8):
        time.sleep(1.0)
        fresh_ip = phone_wlan_ip(adb, usb) or fresh_ip
        cand = f"{fresh_ip}:{port}"
        if try_connect(adb, cand, cfg):
            connected = True
            break
    if connected:
        core.set_active_addr(cfg, cand)
        core.remember_device(cfg, cand, model=device_model(adb, usb), serial=usb)
        try:
            core.save_config(cfg)
        except Exception as e:
            log(f"回写无线地址配置失败: {e}", "WARN")
        log(f"插线无感恢复成功：{cand}，现在可以拔掉 USB 数据线", "OK")
        return True
    log("adb tcpip 已执行但无线仍未连上（请确认手机已连 Wi-Fi、与电脑同网段且未开启 AP 隔离）", "WARN")
    return False

def check_once(cfg: dict, verbose: bool = False) -> bool:
    """检测记忆地址；失败时若有 USB 在线手机，自动读取最新 IP，仍失败则补开 tcpip 端口。"""
    adb = core.find_adb(cfg)
    if not adb:
        log("未找到 adb.exe，请先运行主界面『一键准备工具链』", "ERROR")
        return False
    addr = target_addr(cfg)
    tried: set[str] = set()
    if addr:
        tried.add(addr)
        if is_online(adb, addr):
            if verbose:
                log(f"无线在线：{addr}", "OK")
            return True
        if verbose:
            log(f"检测到无线断开：{addr}，尝试自动重连…", "WARN")
        if try_connect(adb, addr, cfg):
            return True

    # 多设备：当前设备不可达时，依次尝试其它已保存设备的无线地址；连上后自动切换活动设备
    for dev in core.saved_devices(cfg):
        other = dev["addr"]
        if not other or other == addr or other in tried:
            continue
        tried.add(other)
        if is_online(adb, other) or try_connect(adb, other, cfg):
            core.set_active_addr(cfg, other)
            core.remember_device(cfg, other, dev.get("model", ""), dev.get("serial", ""))
            try:
                core.save_config(cfg)
            except Exception as e:
                log(f"回写切换设备配置失败: {e}", "WARN")
            log(f"当前设备不可达，已切换到已保存设备：{other}", "OK")
            return True

    # 兜底：手机若插着 USB，直接读手机当前 IP，应对换 IP 导致的记忆地址失效
    usb = usb_online_serial(adb)
    if usb:
        ip = phone_wlan_ip(adb, usb)
        if ip:
            port = str(cfg.get("wifi_port") or 5555)
            cand = f"{ip}:{port}"
            if cand not in tried:
                log(f"通过 USB 读取到手机当前 WLAN IP（{cand}），尝试连接…", "INFO")
                if try_connect(adb, cand, cfg):
                    core.set_active_addr(cfg, cand)
                    core.remember_device(cfg, cand, model=device_model(adb, usb), serial=usb)
                    try:
                        core.save_config(cfg)
                    except Exception as e:
                        log(f"回写无线地址配置失败: {e}", "WARN")
                    log(f"已自动更新记忆无线地址为 {cand}", "OK")
                    return True
            # 普通重连仍失败：手机可能刚重启、5555 端口未开启，自动经 USB 补开端口
            if try_usb_tcpip_recovery(adb, usb, ip, port, cfg, verbose=verbose):
                return True

    if verbose:
        log(f"重连未成功：{addr or '未设置记忆地址'}（若手机已重启且插着 USB，守护会自动尝试恢复；也可手动点『USB 激活无线』）", "WARN")
    return False


def stop_daemon() -> int:
    running, pid = core.watchdog_status()
    if not running:
        print("后台守护未在运行")
        try:
            if os.path.isfile(core.WATCHDOG_PID_FILE):
                os.remove(core.WATCHDOG_PID_FILE)
        except Exception:
            pass
        return 0
    core.terminate_pid(pid)
    for _ in range(40):
        if not core.pid_alive(pid):
            break
        time.sleep(0.1)
    try:
        if os.path.isfile(core.WATCHDOG_PID_FILE):
            os.remove(core.WATCHDOG_PID_FILE)
    except Exception:
        pass
    if core.pid_alive(pid):
        print(f"未能停止后台守护 (PID {pid})")
        return 1
    log(f"后台守护已停止 (pid={pid})", "OK")
    print(f"后台守护已停止 (PID {pid})")
    return 0


def main() -> None:
    args = sys.argv[1:]
    if "--stop" in args:
        sys.exit(stop_daemon())
    if "--start" in args:
        ok, msg = core.start_watchdog()
        print(msg)
        sys.exit(0 if ok else 1)
    if "--status" in args:
        running, pid = core.watchdog_status()
        print(f"后台守护运行中 (PID {pid})" if running else "后台守护未在运行")
        sys.exit(0 if running else 1)
    if "--once" in args:
        ok = check_once(core.load_config(), verbose=True)
        print("无线在线" if ok else "无线不可用")
        sys.exit(0 if ok else 1)

    core.ensure_log_dirs()
    running, old_pid = core.watchdog_status()
    if running and old_pid != os.getpid():
        log(f"后台守护已在运行 (pid={old_pid})，退出本次启动", "WARN")
        return
    core.write_pid_file(core.WATCHDOG_PID_FILE)

    cfg = core.load_config()
    log(f"后台守护已启动 (pid={os.getpid()}, 目标={target_addr(cfg) or '未设置'}, "
        f"间隔={core.safe_int(cfg.get('watchdog_interval'), 10, 5)}s)", "OK")
    last_state: bool | None = None
    last_fail_log = 0.0
    try:
        while True:
            cfg = core.load_config()
            if not cfg.get("watchdog_enabled", True):
                last_state = None
                time.sleep(2)
                continue
            ok = check_once(cfg, verbose=False)
            addr = target_addr(cfg)
            if ok:
                if last_state is False:
                    log(f"无线连接已恢复：{addr}", "OK")
            else:
                if last_state is True:
                    log(f"无线连接已断开：{addr or '未设置'}，持续尝试自动重连", "WARN")
                if time.time() - last_fail_log > 180:
                    last_fail_log = time.time()
                    log("重连暂未成功：若手机已重启，请插 USB 运行『USB 激活无线』恢复端口", "WARN")
            last_state = ok
            interval = core.safe_int(cfg.get("watchdog_interval"), 10, 5)
            for _ in range(interval):
                time.sleep(1)
                if not core.load_config().get("watchdog_enabled", True):
                    break
    except KeyboardInterrupt:
        pass
    finally:
        try:
            if core._read_pid_file(core.WATCHDOG_PID_FILE) == os.getpid():
                os.remove(core.WATCHDOG_PID_FILE)
        except Exception:
            pass
        log("后台守护已退出")


if __name__ == "__main__":
    main()
