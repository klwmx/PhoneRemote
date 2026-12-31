# -*- coding: utf-8 -*-
"""PhoneRemote 后台无线守护进程（无界面）。

由主界面「守护与自启」页或 start_phone_remote.bat 启动。
周期检测记忆中无线地址，断线自动执行 adb connect 重连；可选在恢复后自动拉起 scrcpy。

命令行（供脚本 / 排错使用）：
  pythonw.exe watchdog.py          常驻后台
  python.exe  watchdog.py --once   单次检测并重连，成功退出码 0
  python.exe  watchdog.py --stop   停止已运行的守护进程
  python.exe  watchdog.py --status 查看守护运行状态
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime

import core


def log(msg: str, level: str = "INFO") -> None:
    core.ensure_log_dirs()
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [{level}] {msg}"
    try:
        with open(os.path.join(core.LOG_DIR, "watchdog.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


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


def device_title(adb: str, serial: str) -> str:
    _, out, _ = run_adb(adb, ["-s", serial, "shell", "getprop", "ro.product.model"], timeout=8)
    model = out.splitlines()[0].strip() if out else ""
    return f"{core.APP_NAME} - {model}" if model else core.APP_NAME


def maybe_relaunch_scrcpy(cfg: dict, adb: str, serial: str) -> None:
    if not cfg.get("auto_relaunch_scrcpy", False):
        return
    scrcpy = core.find_scrcpy(cfg)
    if not scrcpy:
        log("未找到 scrcpy.exe，跳过自动拉起控制窗口", "WARN")
        return
    pid_file = core.SCRCPY_DAEMON_PID_FILE
    if os.path.isfile(pid_file):
        try:
            with open(pid_file, "r", encoding="utf-8") as f:
                old_pid = int(f.read().strip())
            if core.pid_alive(old_pid):
                return
        except Exception:
            pass
    time.sleep(1.2)  # 等待设备就绪
    if not is_online(adb, serial):
        log("设备尚未就绪，放弃本次自动拉起控制窗口", "WARN")
        return
    args = core.build_scrcpy_args(scrcpy, serial, cfg, title=device_title(adb, serial))
    try:
        p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=core.NO_WINDOW)
    except Exception as e:
        log(f"自动拉起 scrcpy 失败: {e}", "ERROR")
        return
    core.ensure_log_dirs()
    with open(pid_file, "w", encoding="utf-8") as f:
        f.write(str(p.pid))
    log(f"无线恢复后已自动拉起控制窗口 (pid={p.pid})", "OK")


def check_once(cfg: dict, verbose: bool = False) -> bool:
    adb = core.find_adb(cfg)
    if not adb:
        log("未找到 adb.exe，请先在主界面『设备与诊断』下载工具链或安装 platform-tools", "ERROR")
        return False
    addr = target_addr(cfg)
    if not addr:
        if verbose:
            log("尚未记忆无线地址（先完成一次无线激活或配对）", "WARN")
        return False
    if is_online(adb, addr):
        if verbose:
            log(f"无线在线：{addr}", "OK")
        return True
    if verbose:
        log(f"检测到无线断开：{addr}，尝试自动重连…", "WARN")
    rc, out, err = run_adb(adb, ["connect", addr], timeout=12)
    if "connected to" in out.lower() and "cannot" not in out.lower():
        log(f"自动重连成功：{addr}", "OK")
        maybe_relaunch_scrcpy(cfg, adb, addr)
        return True
    if verbose:
        log(f"重连未成功：{out or err}（若手机重启或切换 Wi-Fi，请插 USB 线运行『无线激活向导』）", "WARN")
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
    with open(core.WATCHDOG_PID_FILE, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))

    cfg = core.load_config()
    log(f"后台守护已启动 (pid={os.getpid()}, 目标={target_addr(cfg) or '未设置'}, "
        f"间隔={max(5, int(cfg.get('watchdog_interval', 10)))}s)", "OK")
    last_state: bool | None = None
    last_fail_log = 0.0
    try:
        while True:
            cfg = core.load_config()  # 每轮重读配置，界面修改即时生效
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
                    log(f"无线连接已断开：{addr}，持续尝试自动重连", "WARN")
                if time.time() - last_fail_log > 180:
                    last_fail_log = time.time()
                    log("重连暂未成功：若手机已重启或切换 Wi-Fi，请插一次 USB 线并运行『无线激活向导』恢复端口", "WARN")
            last_state = ok
            interval = max(5, int(cfg.get("watchdog_interval", 10) or 10))
            # 分段睡眠，便于配置暂停后尽快生效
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
