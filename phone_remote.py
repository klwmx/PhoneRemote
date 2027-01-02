# -*- coding: utf-8 -*-
"""PhoneRemote —— Windows 电脑端远程控制 Android 手机（通用版）。

核心链路：ADB + scrcpy（免 Root、手机端无需安装 App、适配任意可开启 USB 调试的 Android 手机）
- 界面：左侧导航 6 个独立页面 + 顶部状态 + 底部状态栏；日志、自检与通知在独立窗口显示
- 功能：无线优先 / USB 兜底、画面键鼠控制、快捷按键、文件浏览与传输、APK 安装、
        截图 / 录屏、剪贴板文本互传、通知快照、断线自动重连（支持换 IP 自动发现）与登录自启
"""

from __future__ import annotations

import os
import posixpath
import queue
import re
import sys
import threading
import time
import webbrowser
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, font as tkfont, messagebox, simpledialog, ttk

import core
from backend import AdbBackend

try:
    import tray as tray_icon
except Exception:  # 非 Windows 或模块缺失时托盘不可用，回退为普通关闭
    tray_icon = None

PRESETS = {
    "流畅（720p · 30fps · 2M）": (720, 30, "2M"),
    "均衡（1080p · 30fps · 4M）": (1080, 30, "4M"),
    "高清（1920p · 60fps · 8M）": (1920, 60, "8M"),
}

# 自动流畅模式（自适应码率）的档位阶梯：网络差逐档降、恢复逐档升；自定义码率不在此列则完全不动作
ABR_LADDER = ["8M", "6M", "4M", "3M", "2M"]

NAV_ITEMS = [
    ("connect", "连接设备", "无线优先，USB 兜底；首次只需一次 USB 授权"),
    ("control", "投屏控制", "实时画面、键鼠触控与手机快捷按键"),
    ("files", "文件管理", "浏览手机目录、双向传输文件与安装 APK"),
    ("clip", "剪贴板", "电脑与手机之间的文本互传"),
    ("daemon", "自动重连", "后台守护与开机自启，断线自动恢复连接"),
    ("tools", "设备与工具", "设备信息、权限检测、环境自检与工具链维护"),
]

COMMON_DIRS = [
    ("下载", "/sdcard/Download/"),
    ("图片", "/sdcard/Pictures/"),
    ("相机", "/sdcard/DCIM/Camera/"),
    ("文档", "/sdcard/Documents/"),
    ("根目录", "/sdcard/"),
]

QUICK_BUTTONS = [
    ("返回", "back"), ("主页", "home"), ("最近任务", "recent"), ("亮屏 / 息屏", "power"),
    ("展开通知栏", "notifications"), ("切换横竖屏", "rotate"), ("音量 +", "vol_up"), ("音量 -", "vol_down"),
]

QUICK_LABELS = {key: label for label, key in QUICK_BUTTONS}


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("PhoneRemote · 电脑控制手机")
        self.geometry("1160x800")
        self.minsize(1020, 700)
        self.configure(bg="#f3f5f7")

        self.cfg = core.load_config()
        self._cfg_base = dict(self.cfg)  # 用于与后台守护并发写配置时做三方合并
        self._cfg_lock = threading.Lock()
        self.q: queue.Queue = queue.Queue()
        self.ui_q: queue.Queue = queue.Queue()
        self.backend = AdbBackend(self.q, self.cfg)
        self.backend.on_scrcpy_exit = lambda: self.ui_q.put(self._refresh_control_label)
        self.devices: list[dict] = []
        self.selected_serial = self.cfg.get("serial", "")
        self.busy = False
        self._info_busy = False
        self._info_pending = False
        self._devices_polling = False
        self._tick_count = 0
        self.downloading = False
        self.current_page = "connect"
        self.remote_items: list[dict] = []
        self._remote_loaded_for = ""
        self._diag_text = ""
        self.log_records: list[tuple[str, str]] = []
        self.log_win: tk.Toplevel | None = None
        self.log_text_widget: tk.Text | None = None
        self._tray = None
        self._tray_balloon_shown = False
        # 自动流畅模式（自适应码率）运行状态：仅在轮询线程写入，重启投屏互斥由 _abr_busy 保证
        self._abr_rtt_hist: list[float] = []   # 最近 3 次无线 RTT 样本（毫秒）
        self._abr_slow_streak = 0              # 连续「均值 > 60ms」计数
        self._abr_fast_streak = 0              # 连续「均值 < 25ms」计数
        self._abr_ceiling = ""                 # 降档前的档位，升档不允许超过它（新会话重置为空）
        self._abr_last_restart = 0.0           # 上次因自适应码率重启投屏的时间（monotonic）
        self._abr_busy = False                 # 正在重启投屏（防止重复触发）
        self._ctrl_read_only = False           # 当前投屏会话是否只读（自动重启时保持原模式）

        self._build_ui()
        self._refresh_tool_status()
        self.protocol("WM_DELETE_WINDOW", self._on_close_window)
        self._init_tray()
        self._log(f"PhoneRemote {core.APP_VERSION} 已启动；核心链路 = ADB + scrcpy（免 Root、手机无需安装 App）", "OK")
        if not (self.backend.adb and self.backend.scrcpy):
            self._log("尚未找到完整工具链，可在左侧『设备与工具』点击『一键准备工具链』", "WARN")
        self.show_page("connect")
        self.after(100, self._drain_ui)
        self.after(120, self._drain_log)
        self.after(250, lambda: self.refresh_devices(initial=True))
        self.after(500, self._status_tick)
        self.after(700, self._maybe_show_onboarding)
        self.after(3000, lambda: self.check_update(manual=False))

    # ------------------------------------------------------------------ 界面框架
    def _build_ui(self) -> None:
        style = ttk.Style(self)
        try:
            if "vista" in style.theme_names():
                style.theme_use("vista")
        except Exception:
            pass
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont"):
            try:
                tkfont.nametofont(name).configure(family="Microsoft YaHei UI", size=9)
            except Exception:
                pass
        try:
            style.configure("Treeview", rowheight=26)
        except Exception:
            pass

        # 左侧导航栏
        sidebar = tk.Frame(self, bg="#ffffff", width=174)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        tk.Frame(sidebar, bg="#ffffff", height=16).pack(fill="x")
        tk.Label(sidebar, text="PhoneRemote", bg="#ffffff", fg="#111827",
                 font=("Microsoft YaHei UI", 15, "bold")).pack(anchor="w", padx=18)
        tk.Label(sidebar, text="电脑控制手机", bg="#ffffff", fg="#6b7280",
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w", padx=18, pady=(2, 12))
        tk.Frame(sidebar, bg="#e5e7eb", height=1).pack(fill="x", padx=12, pady=(0, 10))

        self._nav_buttons: dict[str, tk.Button] = {}
        for key, label, _sub in NAV_ITEMS:
            btn = tk.Button(
                sidebar, text=label, anchor="w", bd=0, relief="flat", cursor="hand2",
                padx=16, pady=10, bg="#ffffff", fg="#374151", activebackground="#eef2ff",
                font=("Microsoft YaHei UI", 10), command=lambda k=key: self.show_page(k),
            )
            btn.pack(fill="x", padx=8, pady=2)
            self._nav_buttons[key] = btn

        tk.Frame(sidebar, bg="#e5e7eb", height=1).pack(side="bottom", fill="x", padx=12, pady=(6, 6))
        tk.Button(sidebar, text="运行日志", bd=0, relief="flat", anchor="w", padx=16, pady=7,
                  bg="#ffffff", fg="#374151", activebackground="#f3f4f6",
                  font=("Microsoft YaHei UI", 9), cursor="hand2",
                  command=self.open_log_window).pack(side="bottom", fill="x", padx=8)
        tk.Button(sidebar, text="使用说明", bd=0, relief="flat", anchor="w", padx=16, pady=7,
                  bg="#ffffff", fg="#374151", activebackground="#f3f4f6",
                  font=("Microsoft YaHei UI", 9), cursor="hand2",
                  command=self.open_doc_window).pack(side="bottom", fill="x", padx=8)
        tk.Label(sidebar, text=f"v{core.APP_VERSION}", bg="#ffffff", fg="#9ca3af",
                 font=("Microsoft YaHei UI", 8)).pack(side="bottom", anchor="w", padx=18, pady=(4, 2))

        # 右侧主体
        right = tk.Frame(self, bg="#f3f5f7")
        right.pack(side="left", fill="both", expand=True)

        header = tk.Frame(right, bg="#ffffff", height=66)
        header.pack(fill="x")
        header.pack_propagate(False)
        header_left = tk.Frame(header, bg="#ffffff")
        header_left.pack(side="left", padx=18, pady=(10, 0))
        self.page_title_var = tk.StringVar(value="连接设备")
        tk.Label(header_left, textvariable=self.page_title_var, bg="#ffffff", fg="#111827",
                 font=("Microsoft YaHei UI", 14, "bold")).pack(anchor="w")
        self.page_sub_var = tk.StringVar(value="")
        tk.Label(header_left, textvariable=self.page_sub_var, bg="#ffffff", fg="#6b7280",
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w")
        self.header_status_var = tk.StringVar(value="未连接设备")
        self.header_status_label = tk.Label(header, textvariable=self.header_status_var,
                                           bg="#f3f4f6", fg="#6b7280", padx=12, pady=5,
                                           font=("Microsoft YaHei UI", 9, "bold"))
        self.header_status_label.pack(side="right", padx=18)
        tk.Frame(right, bg="#e5e7eb", height=1).pack(fill="x")

        # 底部状态栏
        bar = tk.Frame(right, bg="#e5e7eb", height=28)
        bar.pack(side="bottom", fill="x")
        bar.pack_propagate(False)
        self.status_var = tk.StringVar(value="就绪")
        tk.Label(bar, textvariable=self.status_var, bg="#e5e7eb", fg="#374151",
                 font=("Microsoft YaHei UI", 9)).pack(side="left", padx=12)
        ttk.Button(bar, text="日志", width=7, command=self.open_log_window).pack(side="right", padx=6, pady=1)
        self._update_url = ""
        self._update_available = False
        self._update_checking = False
        self.update_btn = ttk.Button(bar, text=f"检查更新", width=20, command=self.on_update_button)
        self.update_btn.pack(side="right", padx=(2, 0), pady=1)

        body = tk.Frame(right, bg="#f3f5f7")
        body.pack(fill="both", expand=True)
        self.pages: dict[str, ttk.Frame] = {}
        for key, _label, _sub in NAV_ITEMS:
            frame = ttk.Frame(body, padding=(14, 10))
            self.pages[key] = frame

        self._build_connect_page()
        self._build_control_page()
        self._build_files_page()
        self._build_clip_page()
        self._build_daemon_page()
        self._build_tools_page()

    def show_page(self, key: str) -> None:
        for k, frame in self.pages.items():
            frame.pack_forget()
        self.pages[key].pack(fill="both", expand=True)
        self.current_page = key
        for k, btn in self._nav_buttons.items():
            if k == key:
                btn.configure(bg="#e8eefc", fg="#1d4ed8", font=("Microsoft YaHei UI", 10, "bold"))
            else:
                btn.configure(bg="#ffffff", fg="#374151", font=("Microsoft YaHei UI", 10))
        for k, label, sub in NAV_ITEMS:
            if k == key:
                self.page_title_var.set(label)
                self.page_sub_var.set(sub)
                break
        if key == "files" and self.selected_serial and self._remote_loaded_for != self.selected_serial:
            self.remote_go(silent=True)
        if key in ("connect", "tools") and self.selected_serial:
            self.refresh_device_info(silent=True)

    # ------------------------------------------------------------------ 托盘、关闭与引导
    def _init_tray(self) -> None:
        if tray_icon is None:
            return
        try:
            t = tray_icon.TrayIcon(
                tooltip="PhoneRemote · 电脑控制手机（点击打开）",
                on_show=lambda: self._tray_dispatch(self._restore_from_tray),
                on_exit=lambda: self._tray_dispatch(self._quit_app),
                icon_path=sys.executable,
            )
            if t.start():
                self._tray = t
        except Exception:
            self._tray = None

    def _tray_dispatch(self, fn) -> None:
        try:
            self.after(0, fn)
        except Exception:
            pass

    def _save_config(self) -> None:
        """保存界面持有的配置：与磁盘做三方合并，保留守护进程更新过的字段，避免旧快照覆盖。"""
        with self._cfg_lock:
            merged = core.save_config(self.cfg, base=self._cfg_base)
            if merged != self.cfg:
                self.cfg.clear()
                self.cfg.update(merged)
            self.backend.cfg = self.cfg
            self._cfg_base = dict(self.cfg)

    def _on_close_window(self) -> None:
        if self._tray is not None and bool(self.cfg.get("minimize_to_tray", True)):
            self.withdraw()
            if not self._tray_balloon_shown:
                self._tray_balloon_shown = True
                self._tray.notify("PhoneRemote", "已最小化到系统托盘，仍在后台运行；点击托盘图标可重新打开。")
                self._log("窗口已最小化到系统托盘（托盘右键可退出程序）", "INFO")
            return
        self._quit_app()

    def _restore_from_tray(self) -> None:
        try:
            self.deiconify()
            self.state("normal")
            self.lift()
            self.focus_force()
        except Exception:
            pass

    def _quit_app(self) -> None:
        try:
            # 退出时一并结束本程序拉起的 scrcpy 控制窗口，避免留下孤儿进程继续控制手机
            if self.backend.proc is not None and self.backend.proc.poll() is None:
                self.backend.stop_scrcpy()
        except Exception:
            pass
        try:
            if self._tray is not None:
                self._tray.stop()
                self._tray = None
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass

    def _maybe_show_onboarding(self) -> None:
        if self.cfg.get("onboarding_done"):
            return
        has_tools = bool(self.backend.adb and self.backend.scrcpy)
        has_history = bool(core.saved_devices(self.cfg))
        if has_tools and has_history:
            self.cfg["onboarding_done"] = True
            self._save_config()
            return
        self.show_onboarding(reopen=False)

    def show_onboarding(self, reopen: bool = False) -> None:
        win = tk.Toplevel(self)
        win.title("新手引导 · 3 步开始使用")
        win.geometry("660x430")
        win.transient(self)
        wrap = ttk.Frame(win, padding=(20, 16, 20, 12))
        wrap.pack(fill="both", expand=True)
        ttk.Label(wrap, text="欢迎使用 PhoneRemote", font=("Microsoft YaHei UI", 14, "bold")).pack(anchor="w")
        ttk.Label(wrap, text="用 Windows 电脑无线控制安卓手机：免 Root，手机端无需安装 App。",
                  foreground="#6b7280").pack(anchor="w", pady=(2, 12))
        steps = (
            ("第 1 步　手机准备（一次性）",
             "打开 设置 → 关于手机 → 连续点击「版本号」7 次开启开发者选项；启用「USB 调试」，"
             "华为 / 荣耀手机请同时开启「USB 调试（安全设置）」并重启手机。"),
            ("第 2 步　准备工具链",
             "进入左侧「设备与工具」页，点击「一键准备 / 更新工具链」，自动下载并校验 scrcpy 与剪贴板助手。"),
            ("第 3 步　连接并开始控制",
             "用 USB 线连接手机并授权后，在「连接设备」页点「USB 激活无线」，拔掉数据线即可无线投屏与键鼠操作；"
             "开启「自动重连」守护后，手机换 IP 或重启都能自动恢复。"),
        )
        for title, desc in steps:
            box = ttk.LabelFrame(wrap, text=title, padding=(10, 6))
            box.pack(fill="x", pady=(0, 8))
            ttk.Label(box, text=desc, wraplength=590, justify="left", foreground="#374151").pack(anchor="w")

        def close():
            if not self.cfg.get("onboarding_done"):
                self.cfg["onboarding_done"] = True
                self._save_config()
            win.destroy()

        bar = ttk.Frame(wrap)
        bar.pack(fill="x", pady=(4, 0))

        def go_tools():
            close()
            self.show_page("tools")

        ttk.Button(bar, text="去准备工具链 →", command=go_tools).pack(side="left")
        ttk.Label(bar, text="以后可在「设备与工具」页再次打开本引导", foreground="#9ca3af").pack(side="left", padx=(12, 0))
        ttk.Button(bar, text="知道了", command=close).pack(side="right")
        win.protocol("WM_DELETE_WINDOW", close)
        try:
            win.grab_set()
        except Exception:
            pass

    # ------------------------------------------------------------------ 各页面
    def _card(self, parent, title: str, pady=(0, 10), expand=False) -> ttk.LabelFrame:
        box = ttk.LabelFrame(parent, text=title, padding=12)
        if expand:
            box.pack(fill="both", expand=True, pady=pady)
        else:
            box.pack(fill="x", pady=pady)
        return box

    def _build_connect_page(self) -> None:
        page = self.pages["connect"]
        card = self._card(page, "设备列表", pady=(0, 10))
        wrap = ttk.Frame(card)
        wrap.pack(fill="x")
        cols = ("serial", "model", "state", "mode")
        self.tree = ttk.Treeview(wrap, columns=cols, show="headings", height=3)
        for c, title, w in zip(cols, ("序列号 / IP", "型号", "状态", "链路"), (210, 150, 100, 70)):
            self.tree.heading(c, text=title, anchor="w")
            self.tree.column(c, width=w, anchor="w")
        self.tree.pack(side="left", fill="x", expand=True)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select_device)

        r = ttk.Frame(card)
        r.pack(fill="x", pady=(10, 4))
        ttk.Button(r, text="自动连接（推荐）", command=self.auto_connect).pack(side="left", padx=(0, 8), ipadx=8, ipady=2)
        ttk.Button(r, text="USB 激活无线", command=self.enable_wireless_simple).pack(side="left", padx=(0, 8), ipadx=6, ipady=2)
        ttk.Button(r, text="连接手机热点", command=self.hotspot_connect_ui).pack(side="left", padx=(0, 8), ipadx=4, ipady=2)
        ttk.Button(r, text="手动 IP / 配对…", command=self.open_manual_dialog).pack(side="left", padx=(0, 8), ipadx=4, ipady=2)
        ttk.Button(r, text="刷新", width=8, command=self.refresh_devices).pack(side="right")
        ttk.Label(card, text="首次使用请先在手机上开启「USB 调试」并允许本电脑调试；若需键鼠操控还要开启「USB 调试（安全设置）」并重启。",
                  foreground="#6b7280", wraplength=880).pack(anchor="w", pady=(4, 0))

        cur = self._card(page, "当前设备", pady=(0, 10))
        self.current_var = tk.StringVar(value="尚未连接手机")
        ttk.Label(cur, textvariable=self.current_var, font=("Microsoft YaHei UI", 12, "bold")).pack(anchor="w", pady=(0, 8))
        ov_labels = [("型号", "型号"), ("Android 版本", "Android 版本"), ("分辨率", "分辨率"),
                     ("电池电量", "电量"), ("连接方式", "连接方式"), ("记忆无线地址", "记忆无线地址")]
        self.overview_vars = {k: tk.StringVar(value="—") for k, _ in ov_labels}
        grid = ttk.Frame(cur)
        grid.pack(fill="x")
        for i, (key, label_text) in enumerate(ov_labels):
            row, col = i // 2, (i % 2) * 2
            ttk.Label(grid, text=label_text + "：", foreground="#6b7280").grid(row=row, column=col, sticky="e", padx=(8, 2), pady=3)
            ttk.Label(grid, textvariable=self.overview_vars[key]).grid(row=row, column=col + 1, sticky="w", padx=(0, 16), pady=3)
        grid.columnconfigure(1, weight=1)
        grid.columnconfigure(3, weight=1)
        r2 = ttk.Frame(cur)
        r2.pack(fill="x", pady=(8, 0))
        ttk.Button(r2, text="刷新信息", width=10, command=lambda: self.refresh_device_info(False)).pack(side="left", padx=(0, 6))
        ttk.Button(r2, text="截屏到电脑", width=12, command=self.screenshot).pack(side="left", padx=(0, 6))
        ttk.Button(r2, text="复制无线地址", width=12, command=self.copy_wifi_address).pack(side="left")

        saved = self._card(page, "已保存设备（多设备记忆）", pady=(0, 10))
        swrap = ttk.Frame(saved)
        swrap.pack(fill="x")
        scols = ("model", "addr", "active")
        self.saved_tree = ttk.Treeview(swrap, columns=scols, show="headings", height=3)
        for c, title, w in zip(scols, ("型号", "无线地址", "状态"), (160, 200, 90)):
            self.saved_tree.heading(c, text=title, anchor="w")
            self.saved_tree.column(c, width=w, anchor="w", stretch=(c == "addr"))
        self.saved_tree.pack(side="left", fill="x", expand=True)
        ssb = ttk.Scrollbar(swrap, orient="vertical", command=self.saved_tree.yview)
        self.saved_tree.configure(yscrollcommand=ssb.set)
        ssb.pack(side="right", fill="y")
        sr = ttk.Frame(saved)
        sr.pack(fill="x", pady=(8, 0))
        ttk.Button(sr, text="连接选中设备", command=self.connect_saved_device).pack(side="left", padx=(0, 8))
        ttk.Button(sr, text="删除选中", command=self.delete_saved_device).pack(side="left", padx=(0, 8))
        ttk.Button(sr, text="刷新列表", command=self._render_saved_devices).pack(side="left")
        ttk.Label(sr, text="成功连接过的无线设备会自动记住，可保存多台并随时切换。", foreground="#6b7280").pack(side="left", padx=(12, 0))

        ttk.Label(page, text="提示：开启【自动重连】守护后，手机重启只需插一下 USB 线即可自动恢复无线（也可手动点【USB 激活无线】）。",
                  foreground="#6b7280", wraplength=880).pack(anchor="w", pady=(8, 0))

    def _build_control_page(self) -> None:
        page = self.pages["control"]
        card = self._card(page, "画面控制", pady=(0, 10))
        top = ttk.Frame(card)
        top.pack(fill="x", pady=(0, 8))
        self.control_var = tk.StringVar(value="控制窗口：未运行")
        ttk.Label(top, textvariable=self.control_var, font=("Microsoft YaHei UI", 11, "bold")).pack(side="left")
        btns = ttk.Frame(card)
        btns.pack(fill="x", pady=(0, 10))
        ttk.Button(btns, text="启动投屏控制", command=lambda: self.start_control(False)).pack(side="left", padx=(0, 8), ipadx=10, ipady=3)
        ttk.Button(btns, text="只读查看", command=lambda: self.start_control(True)).pack(side="left", padx=(0, 8), ipadx=6, ipady=3)
        ttk.Button(btns, text="停止", command=self.stop_control).pack(side="left", padx=(0, 8), ipadx=10, ipady=3)
        ttk.Button(btns, text="截屏", command=self.screenshot).pack(side="left", ipadx=10, ipady=3)

        self.v_no_audio = tk.BooleanVar(value=bool(self.cfg.get("no_audio", True)))
        self.v_screen_off = tk.BooleanVar(value=bool(self.cfg.get("turn_screen_off", False)))
        self.v_touches = tk.BooleanVar(value=bool(self.cfg.get("show_touches", True)))
        self.v_record = tk.BooleanVar(value=bool(self.cfg.get("record_on_start", False)))
        self.v_adaptive = tk.BooleanVar(value=bool(self.cfg.get("adaptive_bitrate", True)))

        g = ttk.Frame(card)
        g.pack(fill="x")
        ttk.Label(g, text="画质：").grid(row=0, column=0, sticky="w", pady=3)
        self.preset = ttk.Combobox(g, width=26, state="readonly",
                                   values=list(PRESETS.keys()) + ["自定义"])
        cur_preset = "自定义"
        cur_tuple = (self.cfg.get("max_size", 1080), self.cfg.get("max_fps", 30), str(self.cfg.get("video_bit_rate", "4M")))
        for name, val in PRESETS.items():
            if val == cur_tuple:
                cur_preset = name
                break
        self.preset.set(cur_preset)
        self.preset.grid(row=0, column=1, padx=(4, 20), pady=3, sticky="w")
        self.preset.bind("<<ComboboxSelected>>", lambda _e: self._on_preset_change())
        ttk.Label(g, text="编码器：").grid(row=0, column=2, sticky="w", pady=3)
        self.codec = ttk.Combobox(g, width=8, values=["auto", "h264", "h265"], state="readonly")
        self.codec.set(str(self.cfg.get("video_codec", "auto")))
        self.codec.grid(row=0, column=3, padx=(4, 0), pady=3, sticky="w")
        self.codec.bind("<<ComboboxSelected>>", lambda _e: self._sync_options())

        checks = ttk.Frame(g)
        checks.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(6, 2))
        for i, (var, text) in enumerate((
            (self.v_no_audio, "不转发音频"),
            (self.v_screen_off, "投屏时关闭手机屏幕"),
            (self.v_touches, "显示触摸点"),
            (self.v_record, "同时录制 MP4"),
            (self.v_adaptive, "自动流畅模式（网络差时自动降码率）"),
        )):
            cb = ttk.Checkbutton(checks, text=text, variable=var, command=self._sync_options)
            cb.grid(row=i // 2, column=i % 2, sticky="w", padx=(0, 32), pady=2)
        r = ttk.Frame(card)
        r.pack(fill="x", pady=(8, 0))
        ttk.Button(r, text="截图目录", width=10, command=lambda: self._open_dir(core.SHOT_DIR)).pack(side="left", padx=(0, 6))
        ttk.Button(r, text="录屏目录", width=10, command=lambda: self._open_dir(core.RECORD_DIR)).pack(side="left", padx=(0, 6))
        ttk.Label(r, text="控制窗口快捷键：右键返回 · 中键主页 · 滚轮滑动 · Ctrl+V 粘贴 · Alt+F 全屏",
                  foreground="#6b7280").pack(side="left", padx=(10, 0))

        qcard = self._card(page, "快捷按键（直接作用于当前手机，无需打开投屏窗口）", pady=(0, 0))
        qgrid = ttk.Frame(qcard)
        qgrid.pack(fill="x")
        for i, (label, key) in enumerate(QUICK_BUTTONS):
            qgrid.columnconfigure(i % 4, weight=1, uniform="quick")
            ttk.Button(qgrid, text=label, command=lambda k=key: self.quick_action(k)).grid(
                row=i // 4, column=i % 4, sticky="ew", padx=4, pady=4, ipady=5
            )
        ttk.Label(qcard, text="提示：「亮屏 / 息屏」切换屏幕电源状态；「切换横竖屏」在部分固定方向的 App 中无效。",
                  foreground="#6b7280").pack(anchor="w", pady=(6, 0))

    def _build_files_page(self) -> None:
        page = self.pages["files"]
        top = self._card(page, "手机目录", pady=(0, 8))
        r1 = ttk.Frame(top)
        r1.pack(fill="x")
        ttk.Label(r1, text="路径").pack(side="left")
        self.remote_path_var = tk.StringVar(value=str(self.cfg.get("remote_path") or "/sdcard/Download/"))
        ent = ttk.Entry(r1, textvariable=self.remote_path_var)
        ent.pack(side="left", fill="x", expand=True, padx=(8, 6))
        ent.bind("<Return>", lambda _e: self.remote_go())
        ttk.Button(r1, text="刷新", width=7, command=self.remote_go).pack(side="left", padx=(0, 4))
        ttk.Button(r1, text="上一级", width=7, command=self.remote_up).pack(side="left")

        r2 = ttk.Frame(top)
        r2.pack(fill="x", pady=(8, 0))
        ttk.Label(r2, text="快速跳转：").pack(side="left")
        for label, path in COMMON_DIRS:
            ttk.Button(r2, text=label, width=7, command=lambda p=path: self.jump_remote(p)).pack(side="left", padx=(0, 6))

        mid = self._card(page, "文件列表", pady=(0, 8), expand=True)
        tw = ttk.Frame(mid)
        tw.pack(fill="both", expand=True)
        self.remote_tree = ttk.Treeview(tw, columns=("name", "type"), show="headings", height=10,
                                        selectmode="extended")
        self.remote_tree.heading("name", text="名称（双击目录进入，双击文件拉取）", anchor="w")
        self.remote_tree.heading("type", text="类型", anchor="center")
        self.remote_tree.column("name", width=600, anchor="w")
        self.remote_tree.column("type", width=90, anchor="center", stretch=False)
        rsb = ttk.Scrollbar(tw, orient="vertical", command=self.remote_tree.yview)
        self.remote_tree.configure(yscrollcommand=rsb.set)
        self.remote_tree.pack(side="left", fill="both", expand=True)
        rsb.pack(side="right", fill="y")
        self.remote_tree.bind("<Double-1>", self._remote_double_click)
        self.remote_status_var = tk.StringVar(value="选择上方目录或点击「刷新」浏览手机文件")
        ttk.Label(mid, textvariable=self.remote_status_var, foreground="#6b7280").pack(anchor="w", pady=(6, 0))

        bot = ttk.Frame(page)
        bot.pack(fill="x", pady=(0, 2))
        for label, cmd in (
            ("推送文件到这里", self.push_to_current_remote),
            ("拉取选中到电脑", self.pull_selected),
            ("安装 APK", self.install_apk),
            ("新建文件夹", self.create_folder_ui),
        ):
            b = ttk.Button(bot, text=label, command=cmd)
            b.pack(side="left", fill="x", expand=True, padx=(0, 8), ipady=4)
        bot.winfo_children()[-1].pack_configure(padx=(0, 0))

    def _build_clip_page(self) -> None:
        page = self.pages["clip"]
        card = self._card(page, "文本互传（无需打开投屏窗口）", pady=(0, 10), expand=True)
        ttk.Label(card, text="· 发送：将下方文本写入手机剪贴板（首次会自动下载并部署剪贴板助手，需手机亮屏解锁）。\n"
                             "· 读取：将手机剪贴板读回下方文本框，同时复制到电脑剪贴板。",
                  foreground="#4b5563", justify="left").pack(anchor="w", pady=(0, 8))
        tw = ttk.Frame(card)
        tw.pack(fill="both", expand=True)
        self.clip_input = tk.Text(tw, height=9, wrap="word", font=("Microsoft YaHei UI", 10),
                                  bg="#ffffff", relief="solid", borderwidth=1)
        cscroll = ttk.Scrollbar(tw, orient="vertical", command=self.clip_input.yview)
        self.clip_input.configure(yscrollcommand=cscroll.set)
        self.clip_input.pack(side="left", fill="both", expand=True)
        cscroll.pack(side="right", fill="y")
        r = ttk.Frame(card)
        r.pack(fill="x", pady=(10, 4))
        ttk.Button(r, text="发送至手机", command=self.send_clipboard_text_ui).pack(side="left", padx=(0, 8), ipadx=8, ipady=3)
        ttk.Button(r, text="读取手机剪贴板", command=self.read_clipboard_ui).pack(side="left", padx=(0, 8), ipadx=8, ipady=3)
        ttk.Button(r, text="填入电脑剪贴板", command=self.fill_from_pc_clip).pack(side="left", padx=(0, 8), ipadx=6)
        ttk.Button(r, text="清空", command=self.clear_clip_input).pack(side="left")
        self.clip_status_var = tk.StringVar(value="就绪")
        ttk.Label(card, textvariable=self.clip_status_var, foreground="#047857").pack(anchor="w")
        ttk.Label(card, text="若正在使用投屏窗口：手机复制会原生同步到电脑；电脑复制内容请在控制窗口按 Ctrl+V。",
                  foreground="#6b7280", wraplength=880).pack(anchor="w", pady=(8, 0))

        nc = self._card(page, "手机通知快照", pady=(0, 0))
        ttk.Label(nc, text="读取系统 dumpsys 通知快照（Android 9+ 可能隐藏通知正文）。").pack(side="left")
        ttk.Button(nc, text="查看通知快照", command=self.show_notifications).pack(side="right")

    def _build_daemon_page(self) -> None:
        page = self.pages["daemon"]
        c1 = self._card(page, "后台自动重连服务", pady=(0, 10))
        self.daemon_state_var = tk.StringVar(value="后台守护：检测中…")
        ttk.Label(c1, textvariable=self.daemon_state_var, font=("Microsoft YaHei UI", 13, "bold"),
                  foreground="#047857").pack(anchor="w", pady=(0, 6))
        self.v_daemon_on = tk.BooleanVar(value=core.watchdog_status()[0])
        ttk.Checkbutton(c1, text="启用断线自动重连（后台持续运行，关闭主界面也有效）",
                        variable=self.v_daemon_on, command=self._toggle_daemon_enabled).pack(anchor="w", pady=4)
        r = ttk.Frame(c1)
        r.pack(fill="x", pady=4)
        ttk.Label(r, text="检测间隔").pack(side="left")
        self.watchdog_interval = ttk.Combobox(r, width=5, state="readonly", values=["10", "15", "30", "60"])
        iv = str(self.cfg.get("watchdog_interval", 10))
        self.watchdog_interval.set(iv if iv in ("10", "15", "30", "60") else "10")
        self.watchdog_interval.pack(side="left", padx=(6, 2))
        ttk.Label(r, text="秒").pack(side="left", padx=(0, 14))
        self.watchdog_interval.bind("<<ComboboxSelected>>", lambda _e: self._sync_daemon_options())
        ttk.Button(r, text="立即检测一次", command=self.daemon_check_once).pack(side="left", padx=(0, 8))
        ttk.Button(r, text="守护日志", command=self._view_watchdog_log).pack(side="left")
        ttk.Label(c1, text="智能重连：先试记忆地址；失败且插着 USB 时自动读取最新 IP；手机重启导致端口未开时自动补开 5555（插线即恢复，5 分钟冷却防抖）。",
                  foreground="#4b5563", wraplength=880).pack(anchor="w", pady=(6, 0))

        c2 = self._card(page, "开机自启", pady=(0, 10))
        self.v_autostart = tk.BooleanVar(value=core.autostart_installed())
        ttk.Checkbutton(c2, text="登录 Windows 时自动启动后台守护",
                        variable=self.v_autostart, command=self._toggle_autostart).pack(anchor="w")
        self.autostart_info_var = tk.StringVar(value="")
        ttk.Label(c2, textvariable=self.autostart_info_var, foreground="#6b7280", wraplength=880).pack(anchor="w", pady=(4, 0))

        c3 = self._card(page, "恢复后行为与边界", pady=(0, 0))
        self.v_auto_relaunch = tk.BooleanVar(value=bool(self.cfg.get("auto_relaunch_scrcpy", False)))
        ttk.Checkbutton(c3, text="无线恢复后自动拉起投屏控制窗口",
                        variable=self.v_auto_relaunch, command=self._sync_daemon_options).pack(anchor="w")
        self.v_tray = tk.BooleanVar(value=bool(self.cfg.get("minimize_to_tray", True)))
        ttk.Checkbutton(c3, text="关闭主窗口时最小化到系统托盘（后台继续运行，托盘右键菜单可退出）",
                        variable=self.v_tray, command=self._sync_daemon_options).pack(anchor="w", pady=(2, 0))
        ttk.Label(c3, text="注意：手机重启后 5555 端口被系统关闭；插上 USB 线后守护会自动补开端口并重连（默认 5 分钟冷却防抖），"
                          "也可手动点『USB 激活无线』。多台已保存设备中当前设备不可达时，守护会自动切换尝试其它设备。"
                          "建议在路由器为手机绑定固定 IP 并关闭该 Wi-Fi 的「随机 MAC」。",
                  foreground="#6b7280", wraplength=880).pack(anchor="w", pady=(6, 0))

    def _build_tools_page(self) -> None:
        page = self.pages["tools"]
        c1 = self._card(page, "设备详细信息", pady=(0, 10))
        keys = ["型号", "厂商", "Android 版本", "SDK 版本", "系统版本", "序列号", "分辨率", "电池电量"]
        self.info_vars = {k: tk.StringVar(value="—") for k in keys}
        grid = ttk.Frame(c1)
        grid.pack(fill="x")
        for i, key in enumerate(keys):
            row, col = i // 2, (i % 2) * 2
            ttk.Label(grid, text=key + "：", foreground="#6b7280").grid(row=row, column=col, sticky="e", padx=(8, 2), pady=2)
            ttk.Label(grid, textvariable=self.info_vars[key]).grid(row=row, column=col + 1, sticky="w", padx=(0, 12), pady=2)
        grid.columnconfigure(1, weight=1)
        grid.columnconfigure(3, weight=1)
        r = ttk.Frame(c1)
        r.pack(fill="x", pady=(6, 0))
        ttk.Button(r, text="刷新设备信息", command=lambda: self.refresh_device_info(False)).pack(side="left", padx=(0, 8))
        ttk.Button(r, text="检测控制权限", command=self.check_inject).pack(side="left")

        c2 = self._card(page, "工具链", pady=(0, 10))
        self.tool_adb_var = tk.StringVar()
        self.tool_scrcpy_var = tk.StringVar()
        self.tool_clip_var = tk.StringVar()
        for var in (self.tool_adb_var, self.tool_scrcpy_var, self.tool_clip_var):
            ttk.Label(c2, textvariable=var).pack(anchor="w", pady=1)
        rb = ttk.Frame(c2)
        rb.pack(fill="x", pady=(8, 4))
        self.btn_dl_tools = ttk.Button(rb, text="一键准备 / 更新工具链（scrcpy + 剪贴板助手）",
                                       command=self.download_tools_ui)
        self.btn_dl_tools.pack(side="left", padx=(0, 8), ipadx=6, ipady=2)
        ttk.Button(rb, text="重新检测", command=self.redetect_tools).pack(side="left")
        rp = ttk.Frame(c2)
        rp.pack(fill="x", pady=(4, 0))
        self.progress = ttk.Progressbar(rp, mode="determinate", maximum=100, length=300)
        self.progress.pack(side="left", padx=(0, 10))
        self.progress_var = tk.StringVar(value="工具保存在程序目录内，不影响系统环境")
        ttk.Label(rp, textvariable=self.progress_var, foreground="#6b7280").pack(side="left")

        c3 = self._card(page, "诊断、配置与目录", pady=(0, 0))
        for label, cmd in (
            ("运行环境自检", self.run_diagnostics),
            ("优化网卡省电设置", self.optimize_wifi_power_save),
            ("导出诊断报告", self.export_diagnostics),
            ("查看运行日志", self.open_log_window),
            ("打开程序目录", lambda: self._open_dir(core.APP_DIR)),
            ("导出配置", self.export_config_ui),
            ("导入配置", self.import_config_ui),
            ("新手引导", lambda: self.show_onboarding(reopen=True)),
        ):
            ttk.Button(c3, text=label, command=cmd).pack(side="left", padx=(0, 8), ipadx=3, ipady=2)

    # ------------------------------------------------------------------ 弹窗与日志窗口
    def _show_text_dialog(self, title: str, content: str, mono: bool = False) -> None:
        win = tk.Toplevel(self)
        win.title(title)
        win.geometry("880x560")
        win.transient(self)
        wrap = ttk.Frame(win, padding=(10, 10, 10, 4))
        wrap.pack(fill="both", expand=True)
        txt = tk.Text(wrap, wrap="none" if mono else "word", font=("Consolas" if mono else "Microsoft YaHei UI", 9 if mono else 10),
                      bg="#fafafa", relief="solid", borderwidth=1)
        vs = ttk.Scrollbar(wrap, orient="vertical", command=txt.yview)
        hs = ttk.Scrollbar(wrap, orient="horizontal", command=txt.xview)
        txt.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
        vs.pack(side="right", fill="y")
        hs.pack(side="bottom", fill="x")
        txt.pack(side="left", fill="both", expand=True)
        txt.insert("1.0", content)

        bar = ttk.Frame(win, padding=(10, 4, 10, 10))
        bar.pack(fill="x")
        ttk.Button(bar, text="复制全部", command=lambda: (self._clip_set(txt.get("1.0", "end-1c")), self.status_var.set("状态：内容已复制到电脑剪贴板"))).pack(side="left", padx=(0, 8))
        ttk.Button(bar, text="保存到文件…",
                   command=lambda: self._save_text_file(title, txt.get("1.0", "end-1c"), f"{title}.txt")).pack(side="left")
        ttk.Button(bar, text="关闭", command=win.destroy).pack(side="right")

    def _save_text_file(self, title: str, content: str, default_name: str) -> None:
        path = filedialog.asksaveasfilename(
            parent=self, title=f"保存 - {title}", defaultextension=".txt", initialfile=default_name,
            filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
            self._log(f"已保存文件：{path}", "OK")
            self.status_var.set(f"已保存：{path}")
        except Exception as e:
            messagebox.showerror("保存失败", str(e), parent=self)

    # ------------------------------------------------------------------ 在线更新检测
    def check_update(self, manual: bool = True) -> None:
        if self._update_checking:
            return
        self._update_checking = True
        if manual:
            self.update_btn.configure(text="正在检查…")

        def work():
            info = core.check_for_update()
            self.ui_q.put(lambda: self._on_update_result(info, manual))

        threading.Thread(target=work, daemon=True).start()

    def _on_update_result(self, info: dict, manual: bool) -> None:
        self._update_checking = False
        if not self.winfo_exists():
            return
        if info.get("ok") and info.get("has_update"):
            self._update_available = True
            self._update_url = info.get("url") or core.RELEASES_PAGE_URL
            latest = info.get("latest", "")
            self.update_btn.configure(text=f"新版 {latest} · 去下载")
            if manual:
                messagebox.showinfo("发现新版本", f"发现新版本 {latest}（当前 v{core.APP_VERSION}）。\n点击右下角「去下载」按钮即可打开下载页面。")
        elif info.get("ok"):
            self._update_available = False
            self._update_url = ""
            self.update_btn.configure(text=f"已是最新 v{core.APP_VERSION}")
            if manual:
                messagebox.showinfo("检查更新", f"当前已是最新版本（v{core.APP_VERSION}）。")
                self.after(6000, lambda: (not self._update_available) and self.update_btn.configure(text="检查更新"))
        else:
            self._update_available = False
            self._update_url = ""
            self.update_btn.configure(text="检查更新")
            if manual:
                messagebox.showwarning(
                    "检查更新未完成",
                    f"暂时无法访问 GitHub 检查更新，可稍后再试或直接打开下载页。\n\n错误信息：{info.get('error', '')[:120]}",
                )

    def on_update_button(self) -> None:
        if self._update_available and self._update_url:
            webbrowser.open(self._update_url)
        else:
            self.check_update(manual=True)

    def open_log_window(self) -> None:
        if self.log_win is not None:
            try:
                if self.log_win.winfo_exists():
                    self.log_win.deiconify()
                    self.log_win.lift()
                    return
            except Exception:
                pass
        win = tk.Toplevel(self)
        win.title("运行日志")
        win.geometry("940x540")
        self.log_win = win
        tw = ttk.Frame(win, padding=(10, 10, 10, 4))
        tw.pack(fill="both", expand=True)
        txt = tk.Text(tw, wrap="word", font=("Consolas", 9), bg="#fafafa", relief="solid", borderwidth=1)
        sb = ttk.Scrollbar(tw, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        txt.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        for tag, color in (("info", "#374151"), ("ok", "#047857"), ("warn", "#b45309"), ("error", "#b91c1c")):
            txt.tag_configure(tag, foreground=color)
        for tag, line in self.log_records:
            txt.insert("end", line + "\n", tag)
        txt.see("end")
        self.log_text_widget = txt

        bar = ttk.Frame(win, padding=(10, 4, 10, 10))
        bar.pack(fill="x")
        ttk.Button(bar, text="清空显示", command=lambda: (txt.configure(state="normal"), txt.delete("1.0", "end"))).pack(side="left", padx=(0, 8))
        ttk.Button(bar, text="打开日志目录", command=self._open_log_dir).pack(side="left", padx=(0, 8))
        ttk.Button(bar, text="导出日志…", command=lambda: self._save_text_file("运行日志", txt.get("1.0", "end-1c"), "phone_remote.log")).pack(side="left")
        ttk.Button(bar, text="关闭", command=win.destroy).pack(side="right")

        def _on_close(_e=None):
            if _e is not None and _e.widget is not win:
                return
            self.log_win = None
            self.log_text_widget = None

        win.bind("<Destroy>", _on_close)
        win.protocol("WM_DELETE_WINDOW", win.destroy)

    def _open_log_dir(self) -> None:
        self._open_dir(core.LOG_DIR)

    def open_doc_window(self) -> None:
        self._show_text_dialog("PhoneRemote 使用说明", DOC_TEXT, mono=False)

    def _view_watchdog_log(self) -> None:
        path = os.path.join(core.LOG_DIR, "watchdog.log")
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
            content = "\n".join(lines[-300:]) or "（日志为空）"
        else:
            content = "尚无守护日志。"
        self._show_text_dialog("守护日志（最近 300 行）", content, mono=True)

    # ------------------------------------------------------------------ 队列与日志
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
        items = []
        try:
            while True:
                line = self.q.get_nowait()
                m = re.search(r"\[(INFO|WARN|ERROR|OK)\]", line)
                tag = m.group(1).lower() if m else "info"
                self.log_records.append((tag, line))
                items.append((tag, line))
        except queue.Empty:
            pass
        if items:
            if len(self.log_records) > 2000:
                self.log_records = self.log_records[-1500:]
            txt = self.log_text_widget
            if txt is not None:
                try:
                    if txt.winfo_exists():
                        txt.configure(state="normal")
                        for tag, line in items:
                            txt.insert("end", line + "\n", tag)
                        txt.see("end")
                except Exception:
                    self.log_text_widget = None
        self.after(120, self._drain_log)

    # ------------------------------------------------------------------ 状态轮询
    def _refresh_control_label(self) -> None:
        proc = self.backend.proc
        if proc is None:
            self.control_var.set("控制窗口：未运行")
        elif proc.poll() is None:
            self.control_var.set(f"控制窗口：运行中（PID {proc.pid}）")
        else:
            self.control_var.set("控制窗口：已退出")

    def _status_tick(self) -> None:
        running, pid = core.watchdog_status()
        self.daemon_state_var.set(f"后台守护：运行中（PID {pid}）" if running else "后台守护：未运行")
        if bool(self.v_daemon_on.get()) != running:
            self.v_daemon_on.set(running)
        auto_path = core.autostart_path()
        info = (f"已安装：{auto_path}") if core.autostart_installed() else \
            "未安装（勾选后写入当前用户「启动」文件夹 PhoneRemoteWatchdog.bat，不修改注册表）"
        if self.autostart_info_var.get() != info:
            self.autostart_info_var.set(info)
        installed = core.autostart_installed()
        if bool(self.v_autostart.get()) != installed:
            self.v_autostart.set(installed)
        self._refresh_control_label()

        # 定期静默轮询设备列表（约每 7.5 秒），插拔数据线或手机授权后界面状态能自动更新
        self._tick_count += 1
        if self._tick_count % 5 == 0 and not self.busy and not self._devices_polling:
            self._poll_devices()

        dev = next((d for d in self.devices if d["serial"] == self.selected_serial), None)
        if dev and dev["state"] == "device":
            self.header_status_var.set(f"已连接（{'无线' if dev['wifi'] else 'USB'}）")
            self.header_status_label.configure(bg="#ecfdf5", fg="#047857")
        elif dev and dev["state"] == "unauthorized":
            self.header_status_var.set("待手机授权")
            self.header_status_label.configure(bg="#fef3c7", fg="#b45309")
        else:
            self.header_status_var.set("未连接设备")
            self.header_status_label.configure(bg="#f3f4f6", fg="#6b7280")
        self.after(1500, self._status_tick)

    def _poll_devices(self) -> None:
        self._devices_polling = True

        def work():
            try:
                devs = self.backend.list_devices(quiet=True)
            except Exception as e:
                self.backend.log(f"轮询设备状态失败: {e}", "WARN")
                devs = None
            # 借用同一轮询线程做自适应码率检测（周期与设备轮询一致，约 7.5 秒）
            try:
                self._abr_check()
            except Exception as e:
                self.backend.log(f"自动流畅模式检测异常: {e}", "WARN")
            self.ui_q.put(lambda: self._on_polled_devices(devs))

        threading.Thread(target=work, daemon=True).start()

    def _on_polled_devices(self, devs) -> None:
        self._devices_polling = False
        if devs is None:
            return
        def sig(items):
            return [(d["serial"], d["state"], d["model"], d["wifi"]) for d in items]
        if sig(devs) != sig(self.devices):
            self._render_devices(devs, False)

    # ------------------------------------------------------------------ 参数同步
    def _on_preset_change(self) -> None:
        name = self.preset.get()
        val = PRESETS.get(name)
        if val:
            self.cfg["max_size"], self.cfg["max_fps"], self.cfg["video_bit_rate"] = val
            self._log(f"画质已切换为 {name}")
        self._sync_options(log_change=False)

    def _sync_options(self, log_change: bool = True) -> None:
        self.cfg.update({
            "no_audio": bool(self.v_no_audio.get()),
            "turn_screen_off": bool(self.v_screen_off.get()),
            "show_touches": bool(self.v_touches.get()),
            "record_on_start": bool(self.v_record.get()),
            "adaptive_bitrate": bool(self.v_adaptive.get()),
            "video_codec": self.codec.get(),
        })
        self._save_config()
        if log_change:
            self._log("画面参数已保存")

    def _toggle_daemon_enabled(self) -> None:
        want = bool(self.v_daemon_on.get())
        self.cfg["watchdog_enabled"] = want
        self._save_config()
        self.status_var.set("状态：正在启动后台守护…" if want else "状态：正在停止后台守护…")

        def work():
            if want:
                ok, msg = core.start_watchdog()
            else:
                ok, msg = core.stop_watchdog()
            self.backend.log(msg, "OK" if ok else "ERROR")
            self.ui_q.put(lambda: self.status_var.set("状态：自动重连已" + ("开启" if want and ok else ("关闭" if ok else "操作失败"))))

        threading.Thread(target=work, daemon=True).start()

    def _sync_daemon_options(self) -> None:
        self.cfg["auto_relaunch_scrcpy"] = bool(self.v_auto_relaunch.get())
        self.cfg["minimize_to_tray"] = bool(self.v_tray.get())
        try:
            self.cfg["watchdog_interval"] = max(5, int(self.watchdog_interval.get()))
        except Exception:
            self.cfg["watchdog_interval"] = 10
        self._save_config()
        self._log(f"重连参数已更新：间隔 {self.cfg['watchdog_interval']} 秒，"
                  f"自动拉起投屏={'开' if self.cfg['auto_relaunch_scrcpy'] else '关'}，"
                  f"关闭主窗口最小化到托盘={'开' if self.cfg['minimize_to_tray'] else '关'}")

    def _toggle_autostart(self) -> None:
        want = bool(self.v_autostart.get())
        if want:
            ok, msg = core.install_autostart()
        else:
            ok, msg = core.remove_autostart()
        self.backend.log((f"已安装登录自启：{msg}") if (want and ok) else
                         (f"已移除登录自启：{msg}") if ok else f"修改自启失败：{msg}",
                         "OK" if ok else "ERROR")
        if not ok:
            self.v_autostart.set(not want)
            messagebox.showwarning("操作失败", f"无法修改启动项：\n{msg}")
        self.v_autostart.set(core.autostart_installed())

    def daemon_check_once(self) -> None:
        self.status_var.set("状态：正在检测并尝试重连…")

        def work():
            import watchdog as wd
            try:
                ok = wd.check_once(core.load_config(), verbose=True)
            except Exception as e:
                self.backend.log(f"单次检测异常: {e}", "ERROR")
                ok = False
            self.ui_q.put(lambda: (self.status_var.set("状态：无线在线" if ok else "状态：无线未连接"),
                                   self.refresh_devices()))

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------ 设备与连接
    def _remembered_text(self) -> str:
        addr = str(self.cfg.get("last_wifi_addr") or "").strip()
        if addr:
            return addr
        if self.cfg.get("wifi_ip"):
            return f"{self.cfg['wifi_ip']}:{self.cfg.get('wifi_port', 5555)}"
        return "未保存"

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
            self.tree.insert("", "end", values=(d["serial"], d["model"] or "未知型号", d["state"],
                                               "Wi-Fi" if d["wifi"] else "USB"))
        if devs:
            online = [d for d in devs if d["state"] == "device"]
            wifi_online = [d for d in online if d["wifi"]]
            kept = [d for d in devs if d["serial"] == self.selected_serial and d["state"] == "device"]
            target = (kept or wifi_online or online or devs)[0]
            prev = self.selected_serial
            self.selected_serial = target["serial"]
            idx = devs.index(target)
            children = self.tree.get_children()
            if idx < len(children):
                self.tree.selection_set(children[idx])
            self._on_select_device()
            if target["state"] == "unauthorized":
                self.status_var.set("状态：设备已连接，待手机授权 USB 调试")
                if initial:
                    self._log("设备未授权：请在手机上勾选『始终允许』并点击允许", "WARN")
            elif target["state"] == "device":
                mode_txt = "无线" if target["wifi"] else "USB"
                self.status_var.set(f"状态：已连接（{mode_txt}）")
            else:
                self.status_var.set(f"状态：设备 {target['state']}")
            self.overview_vars["连接方式"].set("Wi-Fi（无线）" if target["wifi"] else ("USB（有线）" if target["state"] == "device" else target["state"]))
            self.overview_vars["记忆无线地址"].set(self._remembered_text())
            if target["state"] == "device" and (initial or prev != target["serial"] or self._remote_loaded_for == ""):
                self.refresh_device_info(silent=True)
        else:
            self.status_var.set("状态：未检测到设备（可插 USB，或在『自动重连』开启后台守护等待无线）")
            self.current_var.set("尚未连接手机")
            for key in ("型号", "Android 版本", "分辨率", "电量", "连接方式"):
                self.overview_vars[key].set("—")
            self.overview_vars["记忆无线地址"].set(self._remembered_text())
        self._render_saved_devices()

    def _on_select_device(self, _event=None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        item = self.tree.item(sel[0], "values")
        if item:
            self.selected_serial = item[0]
            self.cfg["serial"] = self.selected_serial
            if ":" in self.selected_serial:
                core.remember_device(self.cfg, self.selected_serial, model=str(item[1] or ""))
            self._save_config()
            link = str(item[3]) if len(item) > 3 else ""
            self.current_var.set(f"{item[1] or 'Android 设备'} · {item[0]}（{item[2]} / {link}）")

    def _require_serial(self) -> str | None:
        serial = self.selected_serial
        dev = next((d for d in self.devices if d["serial"] == serial), None)
        if not serial or not dev:
            messagebox.showwarning("未连接手机", "请先连接手机（USB 或无线），或点击「自动连接（推荐）」。", parent=self)
            return None
        if dev["state"] != "device":
            messagebox.showwarning("设备未就绪", f"设备当前状态为 {dev['state']}，请在手机上允许 USB 调试后重试。", parent=self)
            return None
        return serial

    def _run_async(self, fn, done=None) -> None:
        if self.busy:
            messagebox.showinfo("请稍候", "已有一项连接操作正在进行。", parent=self)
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
            done(result)

    def auto_connect(self) -> None:
        def work():
            self.backend.log("自动连接：优先复用在线无线设备…")
            devs = self.backend.list_devices()
            online = [d for d in devs if d["state"] == "device"]
            wifi = [d for d in online if d["wifi"]]
            if wifi:
                self.selected_serial = wifi[0]["serial"]
                self.cfg["last_wifi_addr"] = wifi[0]["serial"]
                self.cfg["serial"] = wifi[0]["serial"]
                core.remember_device(self.cfg, wifi[0]["serial"], model=wifi[0].get("model", ""))
                self._save_config()
                self.backend.log(f"已复用无线设备：{wifi[0]['serial']}", "OK")
                return True, "已复用无线连接"
            addr = self.cfg.get("last_wifi_addr") or (
                f"{self.cfg['wifi_ip']}:{self.cfg.get('wifi_port', 5555)}" if self.cfg.get("wifi_ip") else ""
            )
            if addr:
                _, out, _ = self.backend.run(["connect", addr], timeout=12, quiet=True)
                if self.backend._connect_ok(out):
                    self.selected_serial = addr
                    self.cfg["serial"] = addr
                    core.remember_device(self.cfg, addr)
                    self._save_config()
                    self.backend.log(f"已通过记忆地址连接：{addr}", "OK")
                    return True, f"已连接 {addr}"
                self.backend.log("记忆地址暂不可达，尝试 USB 兜底", "WARN")
            usb = [d for d in online if not d["wifi"]]
            if usb:
                self.selected_serial = usb[0]["serial"]
                if self.cfg.get("prefer_wifi", True):
                    self.backend.log("当前 USB 在线：尝试开启无线连接")
                    ok, ip = self.backend.enable_wireless(usb[0]["serial"])
                    if ok:
                        return True, f"无线已连接 {ip}"
                self.backend.log("已切换为 USB 有线控制", "OK")
                return True, "已连接 USB"
            unauth = [d for d in devs if d["state"] == "unauthorized"]
            if unauth:
                self.selected_serial = unauth[0]["serial"]
                return False, "设备待授权：请在手机上点击『允许 USB 调试』"
            return False, "未检测到手机：请插 USB 数据线，或确认手机 Wi-Fi 与电脑同网段"

        self._run_async(work, self._after_connect_result)

    def _after_connect_result(self, result) -> None:
        ok, msg = result if isinstance(result, tuple) else (False, str(result))
        self.overview_vars["记忆无线地址"].set(self._remembered_text())
        self.status_var.set("状态：" + msg)
        self._log(msg, "OK" if ok else "WARN")
        if not ok:
            messagebox.showinfo("连接未完成", msg, parent=self)

    def enable_wireless_simple(self) -> None:
        # 现场查询一次 USB 设备，避免使用缓存列表：刚插线或刚完成授权时缓存可能还是空的
        def work():
            devs = self.backend.list_devices()
            usb = next((d for d in devs if not d["wifi"] and d["state"] == "device"), None)
            if usb:
                ok, ip = self.backend.enable_wireless(usb["serial"])
                return {"kind": "done", "ok": ok, "ip": ip, "serial": usb["serial"]}
            unauth = next((d for d in devs if not d["wifi"] and d["state"] == "unauthorized"), None)
            if unauth:
                return {"kind": "unauth", "serial": unauth["serial"]}
            return {"kind": "no_usb"}

        def done(res):
            if not isinstance(res, dict):
                self.status_var.set("状态：检查 USB 设备失败")
                return
            if res["kind"] == "unauth":
                self.selected_serial = res["serial"]
                self.status_var.set("状态：USB 设备待授权")
                messagebox.showinfo("待手机授权", "已检测到手机，但还没允许 USB 调试。请在手机弹窗勾选「始终允许」并点允许后再试。", parent=self)
                return
            if res["kind"] == "no_usb":
                self.status_var.set("状态：未检测到 USB 设备")
                messagebox.showinfo("请连接 USB", "USB 激活无线需要先插一次 USB 数据线（仅这一次用于开启无线端口）。\n若手机已在 Wi-Fi 在线，可直接点「自动连接」。", parent=self)
                return
            self.selected_serial = res["serial"]
            self.overview_vars["记忆无线地址"].set(self._remembered_text())
            if res["ok"]:
                self.status_var.set(f"状态：无线已激活 {res['ip']}（现在可以拔线）")
            else:
                self.status_var.set("状态：USB 激活无线失败")
                messagebox.showwarning("激活失败", "未能通过 USB 开启无线端口。\n请确认手机已连接 Wi-Fi、允许了 USB 调试；详情可点左下角「运行日志」查看。", parent=self)

        self._run_async(work, done)

    def hotspot_connect_ui(self) -> None:
        # 连接手机热点：优先携带当前 USB 序列号，便于后端定位手机（也可不插线直接尝试）
        dev = next((d for d in self.devices if not d["wifi"] and d["state"] == "device"), None)
        serial = dev["serial"] if dev else ""

        def work():
            return self.backend.hotspot_connect(serial)

        def done(res):
            ok, msg = res if isinstance(res, tuple) else (False, str(res))
            self._log(f"连接手机热点：{msg}", "OK" if ok else "WARN")
            self.status_var.set("状态：" + msg)
            if ok:
                # 与「USB 激活无线」成功后一致：刷新记忆地址显示（设备列表由 _async_done 统一刷新）
                self.overview_vars["记忆无线地址"].set(self._remembered_text())

        self._run_async(work, done)

    def open_manual_dialog(self) -> None:
        win = tk.Toplevel(self)
        win.title("手动 IP 连接 / 无线调试配对")
        win.geometry("620x320")
        win.transient(self)

        box1 = ttk.LabelFrame(win, text="手动输入无线地址（手机已开启 TCP/IP 时）", padding=10)
        box1.pack(fill="x", padx=12, pady=(12, 6))
        r = ttk.Frame(box1)
        r.pack(fill="x")
        ttk.Label(r, text="IP").pack(side="left")
        ip_var = tk.StringVar(value=str(self.cfg.get("wifi_ip") or ""))
        ttk.Entry(r, textvariable=ip_var, width=16).pack(side="left", padx=(4, 10))
        ttk.Label(r, text="端口").pack(side="left")
        port_var = tk.StringVar(value=str(self.cfg.get("wifi_port") or 5555))
        ttk.Entry(r, textvariable=port_var, width=7).pack(side="left", padx=(4, 10))

        def do_manual():
            ip, port = ip_var.get().strip(), port_var.get().strip() or "5555"
            if not ip or not port.isdigit():
                messagebox.showwarning("格式错误", "请填写有效的 IP 与数字端口。", parent=win)
                return
            addr = f"{ip}:{port}"

            def work():
                _, out, err = self.backend.run(["connect", addr], timeout=15, quiet=True)
                ok = self.backend._connect_ok(out)
                if ok:
                    self.cfg.update({"wifi_ip": ip, "wifi_port": int(port), "last_wifi_addr": addr, "serial": addr})
                    self.selected_serial = addr
                    core.remember_device(self.cfg, addr)
                    self._save_config()
                    self.backend.log(f"已连接：{addr}", "OK")
                else:
                    self.backend.log(f"连接失败：{out or err}", "ERROR")
                return ok

            self._run_async(work, lambda ok: self._finish(ok, f"已连接 {addr}" if ok else f"连接 {addr} 失败", win))

        ttk.Button(r, text="连接此地址", command=do_manual).pack(side="left", padx=(0, 8))
        ttk.Button(r, text="忘记记忆地址", command=self._forget_wifi).pack(side="left")
        ttk.Label(box1, text="记忆地址：" + self._remembered_text(), foreground="#047857").pack(anchor="w", pady=(6, 0))

        box2 = ttk.LabelFrame(win, text="无线调试配对（Android 11+，首次免线连接）", padding=10)
        box2.pack(fill="x", padx=12, pady=6)
        r2 = ttk.Frame(box2)
        r2.pack(fill="x")
        ttk.Label(r2, text="配对地址").pack(side="left")
        paddr_var = tk.StringVar()
        ttk.Entry(r2, textvariable=paddr_var, width=20).pack(side="left", padx=(4, 10))
        ttk.Label(r2, text="配对码").pack(side="left")
        code_var = tk.StringVar()
        ttk.Entry(r2, textvariable=code_var, width=8).pack(side="left", padx=(4, 10))
        ttk.Label(r2, text="连接端口").pack(side="left")
        cport_var = tk.StringVar(value="5555")
        ttk.Entry(r2, textvariable=cport_var, width=6).pack(side="left", padx=(4, 10))

        def do_pair():
            parts = paddr_var.get().strip().rsplit(":", 1)
            code, cport = code_var.get().strip(), cport_var.get().strip() or "5555"
            if len(parts) != 2 or not parts[1].isdigit() or not code or not cport.isdigit():
                messagebox.showwarning("参数不完整", "请填写配对地址（如 192.168.1.20:37123）、配对码与数字连接端口。\n若手机无「无线调试」开关，请用 USB 激活无线。", parent=win)
                return
            host, pport = parts[0].strip(), parts[1].strip()

            def work():
                ok = self.backend.pair_wireless(host, pport, code, cport)
                if ok and self.cfg.get("last_wifi_addr"):
                    self.selected_serial = self.cfg["last_wifi_addr"]
                return ok

            self._run_async(work, lambda ok: self._finish(ok, "无线配对成功" if ok else "配对失败（详见日志）", win))

        ttk.Button(r2, text="配对并连接", command=do_pair).pack(side="left")
        ttk.Label(box2, text="配对地址格式为 手机IP:配对端口，与「连接端口」（默认 5555）不同。", foreground="#6b7280").pack(anchor="w", pady=(6, 0))
        ttk.Button(win, text="关闭窗口", command=win.destroy).pack(anchor="e", padx=12, pady=8)

    def _finish(self, ok: bool, msg: str, win) -> None:
        self.overview_vars["记忆无线地址"].set(self._remembered_text())
        self.status_var.set("状态：" + msg)
        self._log(msg, "OK" if ok else "WARN")
        if ok:
            win.destroy()
        else:
            messagebox.showwarning("未完成", msg, parent=win)

    def _forget_wifi(self) -> None:
        self.cfg["last_wifi_addr"] = ""
        self.cfg["wifi_ip"] = ""
        self.cfg["saved_devices"] = []
        self._save_config()
        self.overview_vars["记忆无线地址"].set("未保存")
        self._render_saved_devices()
        self._log("已清除记忆的无线地址与已保存设备列表")

    def copy_wifi_address(self) -> None:
        addr = ""
        if self.selected_serial and ":" in self.selected_serial:
            addr = self.selected_serial
        else:
            ip = self.cfg.get("wifi_ip") or ""
            if ip:
                addr = f"{ip}:{self.cfg.get('wifi_port', 5555)}"
        if not addr:
            messagebox.showinfo("暂无无线地址", "当前尚未记录无线地址。")
            return
        self._clip_set(addr)
        self.status_var.set(f"已复制无线地址：{addr}")

    # ------------------------------------------------------------------ 投屏与快捷按键
    def start_control(self, read_only: bool) -> None:
        self._sync_options(log_change=False)
        self._ctrl_read_only = bool(read_only)  # 记住只读标记，自适应码率重启投屏时保持原模式
        self._abr_reset_session()               # 新投屏会话重置自适应码率状态与降档上限
        serial = self._require_serial()
        if not serial:
            return
        if self.backend.proc is not None and self.backend.proc.poll() is None:
            messagebox.showinfo("控制窗口已打开", "投屏控制窗口正在运行；如需重开请先点「停止」。", parent=self)
            return
        if self.backend.start_scrcpy(serial, read_only=read_only):
            self.control_var.set("控制窗口：启动中…")

    def stop_control(self) -> None:
        self.backend.stop_scrcpy()
        self._refresh_control_label()

    # ------------------------------------------------------------------ 自动流畅模式（自适应码率）
    def _abr_reset_session(self) -> None:
        """新投屏会话开始时清空自适应码率的统计状态与降档上限。"""
        self._abr_rtt_hist.clear()
        self._abr_slow_streak = 0
        self._abr_fast_streak = 0
        self._abr_ceiling = ""
        self._abr_last_restart = 0.0
        self._abr_busy = False

    def _abr_check(self) -> None:
        """自适应码率检测（在设备轮询线程中调用）：无线投屏运行中时按 RTT 均值决定是否降/升档。

        守卫条件：开关开启、scrcpy 存活、当前设备为无线（serial 含 ":"）、码率在阶梯内、
        没有正在进行的重启。任意条件不满足则本周期完全不动作。
        """
        if not bool(self.cfg.get("adaptive_bitrate", True)):
            return
        proc = self.backend.proc
        if proc is None or proc.poll() is not None:
            return
        serial = str(self.selected_serial or "")
        if ":" not in serial:
            return  # 仅无线（ip:port）设备参与自适应
        if self._abr_busy:
            return
        cur = str(self.cfg.get("video_bit_rate", "4M"))
        if cur not in ABR_LADDER:
            return  # 自定义码率完全不动作
        ip = serial.split(":", 1)[0]
        rtt = core.ping_rtt(ip)
        if rtt is None:
            return
        self._abr_rtt_hist.append(rtt)
        if len(self._abr_rtt_hist) > 3:
            self._abr_rtt_hist.pop(0)
        if len(self._abr_rtt_hist) < 3:
            return  # 样本不足，先积累最近 3 次
        avg = sum(self._abr_rtt_hist) / len(self._abr_rtt_hist)
        if avg > 60:
            self._abr_slow_streak += 1
            self._abr_fast_streak = 0
        elif avg < 25:
            self._abr_fast_streak += 1
            self._abr_slow_streak = 0
        else:
            self._abr_slow_streak = 0
            self._abr_fast_streak = 0
        idx = ABR_LADDER.index(cur)  # 0 = 最高码率，值越大码率越低
        # 连续 2 次均值 > 60ms：降一档，并把降档前档位记为升档上限
        if avg > 60 and self._abr_slow_streak >= 2 and idx < len(ABR_LADDER) - 1:
            self._abr_ceiling = ABR_LADDER[idx]
            self._abr_slow_streak = 0
            self._abr_rtt_hist.clear()
            self._abr_apply(ABR_LADDER[idx + 1], down=True)
            return
        # 连续 6 次均值 < 25ms：升一档，但不超过降档前档位
        if avg < 25 and self._abr_fast_streak >= 6 and idx > 0:
            min_idx = ABR_LADDER.index(self._abr_ceiling) if self._abr_ceiling in ABR_LADDER else 0
            if idx - 1 >= min_idx:
                self._abr_fast_streak = 0
                self._abr_rtt_hist.clear()
                self._abr_apply(ABR_LADDER[idx - 1], down=False)

    def _abr_apply(self, target: str, down: bool) -> None:
        """写入新码率并重启用同 serial 的投屏（30 秒内最多重启一次；在新线程执行避免阻塞轮询）。"""
        now = time.monotonic()
        if now - self._abr_last_restart < 30:
            return
        self._abr_busy = True
        self._abr_last_restart = now
        serial = self.selected_serial
        old = str(self.cfg.get("video_bit_rate", "4M"))
        self.cfg["video_bit_rate"] = target
        self._save_config()
        if down:
            self._log(f"网络较慢，码率已自动降至 {target}（原 {old}）", "WARN")
        else:
            self._log(f"网络恢复良好，码率已自动升至 {target}（原 {old}）", "OK")

        def work():
            try:
                self.backend.stop_scrcpy()
                time.sleep(1.0)  # 等待旧进程完全退出后再以新码率拉起
                if serial:
                    self.backend.start_scrcpy(serial, read_only=self._ctrl_read_only)
            except Exception as e:
                self.backend.log(f"自适应码率重启投屏失败: {e}", "ERROR")
            finally:
                self._abr_busy = False
            self.ui_q.put(self._refresh_control_label)

        threading.Thread(target=work, daemon=True).start()

    def screenshot(self) -> None:
        serial = self._require_serial()
        if not serial:
            return

        def work():
            path = self.backend.capture_screenshot(serial)
            if path:
                self.ui_q.put(lambda p=path: (self._open_local(p), self.status_var.set(f"已保存截图：{os.path.basename(p)}")))

        threading.Thread(target=work, daemon=True).start()

    def quick_action(self, action: str) -> None:
        serial = self._require_serial()
        if not serial:
            return
        label = QUICK_LABELS.get(action, action)
        self.status_var.set(f"状态：已发送「{label}」")

        def work():
            self.backend.quick_action(serial, action)

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------ 文件管理
    def _default_local_dir(self) -> str:
        d = str(self.cfg.get("last_local_dir") or "")
        if d and os.path.isdir(d):
            return d
        dl = os.path.join(os.path.expanduser("~"), "Downloads")
        return dl if os.path.isdir(dl) else os.path.expanduser("~")

    def _remember_local_dir(self, path: str) -> None:
        if path and os.path.isdir(path):
            self.cfg["last_local_dir"] = path
            self._save_config()

    def jump_remote(self, path: str) -> None:
        self.remote_path_var.set(path)
        self.remote_go(path)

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
            path = self.remote_path_var.get().strip() or "/sdcard/"
        norm = posixpath.normpath(path)
        if not norm.startswith("/"):
            norm = "/" + norm
        self.remote_path_var.set(norm)
        self.cfg["remote_path"] = norm
        self._save_config()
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
            self.remote_status_var.set(f"读取失败：{err[:120] or '路径不存在或无权限'}")
            self._remote_loaded_for = ""
            return
        for idx, it in enumerate(items):
            self.remote_tree.insert("", "end", iid=str(idx), values=(it["name"], "目录" if it["is_dir"] else "文件"))
        self._remote_loaded_for = self.selected_serial
        self.remote_status_var.set(f"{path} · 共 {len(items)} 项")

    def _remote_double_click(self, _event=None) -> None:
        sel = self.remote_tree.selection()
        if not sel:
            return
        try:
            item = self.remote_items[int(sel[0])]
        except Exception:
            return
        current = self.remote_path_var.get().strip() or "/"
        if item["is_dir"]:
            self.remote_go(posixpath.join(current, item["name"]))
        else:
            self.pull_selected()

    def remote_up(self) -> None:
        current = self.remote_path_var.get().strip() or "/"
        parent = posixpath.dirname(current.rstrip("/")) or "/"
        if parent != current:
            self.remote_go(parent)

    def _selected_remote_items(self) -> list[dict]:
        out = []
        for iid in self.remote_tree.selection():
            try:
                out.append(self.remote_items[int(iid)])
            except Exception:
                continue
        return out

    def pull_selected(self) -> None:
        serial = self._require_serial()
        if not serial:
            return
        selected = self._selected_remote_items()
        if not selected:
            messagebox.showinfo("未选择项目", "请先在列表中选中要拉取的文件或目录（可按住 Ctrl / Shift 多选）。", parent=self)
            return
        local_dir = filedialog.askdirectory(title="选择电脑保存目录", initialdir=self._default_local_dir())
        if not local_dir:
            return
        self._remember_local_dir(local_dir)
        current = self.remote_path_var.get().strip() or "/"
        remotes = [posixpath.join(current, it["name"]) for it in selected]
        self.status_var.set("状态：正在拉取文件…")

        def work():
            for r in remotes:
                self.backend.pull_path(serial, r, local_dir)
            self.ui_q.put(lambda: (self.status_var.set("状态：拉取完成"), self._log(f"拉取完成，目录：{local_dir}", "OK")))

        threading.Thread(target=work, daemon=True).start()

    def push_to_current_remote(self) -> None:
        serial = self._require_serial()
        if not serial:
            return
        target = self.remote_path_var.get().strip() or "/sdcard/Download/"
        files = filedialog.askopenfilenames(title="选择要推送的文件（可多选）", initialdir=self._default_local_dir())
        if not files:
            return
        self._remember_local_dir(os.path.dirname(files[0]))
        self.status_var.set("状态：正在推送文件…")

        def work():
            ok = self.backend.push_paths(serial, list(files), target)
            self.ui_q.put(lambda: (self.remote_go(target, silent=True),
                                  self.status_var.set("状态：推送完成" if ok else "状态：部分推送失败")))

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

        def work():
            ok = self.backend.install_apk(serial, path)
            self.ui_q.put(lambda: self.status_var.set("状态：APK 安装完成" if ok else "状态：APK 安装失败"))

        threading.Thread(target=work, daemon=True).start()

    def create_folder_ui(self) -> None:
        serial = self._require_serial()
        if not serial:
            return
        name = simpledialog.askstring("新建文件夹", "请输入手机当前目录下新文件夹的名称：", parent=self)
        if not name:
            return
        parent = self.remote_path_var.get().strip() or "/sdcard/"

        def work():
            ok = self.backend.create_remote_dir(serial, parent, name)
            self.ui_q.put(lambda: (self.remote_go(parent, silent=True),
                                  self.status_var.set("状态：已创建文件夹" if ok else "状态：创建文件夹失败")))

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------ 剪贴板与通知
    def _clip_get(self) -> str:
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

    def send_clipboard_text_ui(self) -> None:
        serial = self._require_serial()
        if not serial:
            return
        text = self.clip_input.get("1.0", "end-1c").strip("\n")
        if not text.strip():
            messagebox.showinfo("内容为空", "请先在文本框中输入或粘贴要发送的文字。", parent=self)
            return
        self.clip_status_var.set("状态：正在发送（首次需部署助手，请保持手机亮屏解锁）…")

        def work():
            ok = self.backend.ensure_clipboard_helper(serial) and self.backend.clipboard_to_phone(serial, text)
            return ok

        def done(ok):
            self.clip_status_var.set(f"已发送到手机剪贴板（{len(text)} 字符）" if ok else "发送失败：请确认手机亮屏解锁后重试")
            self.status_var.set("状态：文本已发送至手机" if ok else "状态：剪贴板发送失败")

        self._run_async(work, done)

    def read_clipboard_ui(self) -> None:
        serial = self._require_serial()
        if not serial:
            return
        self.clip_status_var.set("状态：正在读取手机剪贴板…")

        def work():
            ok = self.backend.ensure_clipboard_helper(serial)
            text = self.backend.clipboard_from_phone(serial) if ok else ""
            return text

        def done(text):
            if text:
                self.clip_input.delete("1.0", "end")
                self.clip_input.insert("1.0", text)
                self._clip_set(text)
                self.clip_status_var.set(f"已读取手机剪贴板（{len(text)} 字符），并已同步到电脑剪贴板")
                self.status_var.set("状态：已读取手机剪贴板")
            else:
                self.clip_status_var.set("未读取到内容（可能手机剪贴板为空、未亮屏解锁或部署失败）")

        self._run_async(work, done)

    def fill_from_pc_clip(self) -> None:
        text = self._clip_get()
        self.clip_input.delete("1.0", "end")
        self.clip_input.insert("1.0", text)
        self.clip_status_var.set("已填入电脑当前剪贴板内容（可编辑后发送）")

    def clear_clip_input(self) -> None:
        self.clip_input.delete("1.0", "end")
        self.clip_status_var.set("已清空")

    def show_notifications(self) -> None:
        serial = self._require_serial()
        if not serial:
            return
        self.status_var.set("状态：正在读取通知快照…")

        def work():
            text = self.backend.dump_notifications(serial)
            self.ui_q.put(lambda: self._show_text_dialog(
                "手机通知快照", text or "（未读取到通知内容）", mono=True))

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------ 设备信息与诊断
    def refresh_device_info(self, silent: bool = False) -> None:
        serial = self.selected_serial
        dev = next((d for d in self.devices if d["serial"] == serial), None)
        if not serial or not dev or dev["state"] != "device":
            if not silent:
                serial = self._require_serial()
                if not serial:
                    return
            else:
                return
        self.overview_vars["记忆无线地址"].set(self._remembered_text())
        if self._info_busy:
            # 上一次设备信息查询还在进行：记下待刷新标记，完成后按当前选中设备重新查询
            self._info_pending = True
            return
        self._info_busy = True

        def work():
            try:
                rows = self.backend.collect_device_info(serial)
            except Exception as e:
                self.backend.log(f"读取设备信息异常: {e}", "ERROR")
                rows = None
            self.ui_q.put(lambda: self._apply_device_info(rows, serial))

        threading.Thread(target=work, daemon=True).start()

    def _apply_device_info(self, rows, serial: str | None = None) -> None:
        self._info_busy = False
        # 查询返回时若用户已切换到别的设备，丢弃这份过期结果
        if serial is not None and serial == self.selected_serial:
            for key, value in (rows or []):
                if key in self.info_vars:
                    self.info_vars[key].set(value)
                if key in self.overview_vars:
                    self.overview_vars[key].set(value)
        if self._info_pending:
            self._info_pending = False
            self.refresh_device_info(silent=True)

    def check_inject(self) -> None:
        serial = self._require_serial()
        if not serial:
            return

        def work():
            rc, out, err = self.backend.run(["-s", serial, "shell", "input", "keyevent", "0"], timeout=15, quiet=True)
            combined = out + err
            if "INJECT_EVENTS" in combined or "Permission Denial" in combined:
                msg = "权限不足：请开启「USB 调试（安全设置）」并重启手机。"
            elif rc == 0:
                msg = "输入注入权限正常，键鼠与触控可正常使用。"
            else:
                msg = f"返回异常：{combined[:160]}"
            self.backend.log(msg, "OK" if rc == 0 else "WARN")
            self.ui_q.put(lambda m=msg: messagebox.showinfo("控制权限检测", m, parent=self))

        threading.Thread(target=work, daemon=True).start()

    def _diag_serial(self) -> str:
        dev = next((d for d in self.devices if d["serial"] == self.selected_serial), None)
        return self.selected_serial if (dev and dev["state"] == "device") else ""

    def run_diagnostics(self) -> None:
        serial = self._diag_serial()

        def work():
            items = self.backend.collect_diagnostics(serial)
            text = "\n".join(f"[{lv}] {t}" for lv, t in items)
            self._diag_text = text
            self.backend.log("环境自检完成", "OK")
            self.ui_q.put(lambda: self._show_text_dialog("环境自检结果", text, mono=False))

        threading.Thread(target=work, daemon=True).start()

    def optimize_wifi_power_save(self) -> None:
        """一键关闭 Wi-Fi 网卡省电（后端会弹出 UAC 授权；后台线程执行避免卡界面）。"""

        def work():
            try:
                self.backend.disable_wifi_power_save_elevated()
            except Exception as e:
                self.backend.log(f"优化网卡省电设置失败: {e}", "ERROR")

        threading.Thread(target=work, daemon=True).start()
        self._log("已弹出管理员授权窗口（UAC），确认后生效；稍后可重跑环境自检确认")

    def export_diagnostics(self) -> None:
        serial = self._diag_serial()
        existing = self._diag_text

        def work():
            text = existing
            if not text:
                items = self.backend.collect_diagnostics(serial)
                text = "\n".join(f"[{lv}] {t}" for lv, t in items)
            fname = f"diagnostic_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
            self.ui_q.put(lambda: self._save_text_file("诊断报告", text, fname))

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------ 工具链
    def _refresh_tool_status(self) -> None:
        self.backend.refresh_tools()
        adb, scr = self.backend.adb, self.backend.scrcpy
        helper_ok = os.path.isfile(self.backend.clip_helper) and os.path.isfile(self.backend.clip_script)
        self.tool_adb_var.set("adb：" + (f"已就绪（{adb}）" if adb else "未找到"))
        self.tool_scrcpy_var.set("scrcpy：" + (f"已就绪（{scr}）" if scr else "未找到"))
        self.tool_clip_var.set("剪贴板助手：" + ("已就绪（已下载）" if helper_ok else "未下载（可点下方按钮一起准备）"))

    def redetect_tools(self) -> None:
        self._refresh_tool_status()
        self._log("已重新检测工具链路径", "OK")

    def _proc_progress(self, done: int, total: int) -> None:
        if total > 0:
            frac = done / total
            text = f"下载中 {done / 1048576:.1f} / {total / 1048576:.1f} MB（{frac * 100:.0f}%）"
        else:
            frac = 0.0
            text = f"下载中 {done / 1048576:.1f} MB"
        self.ui_q.put(lambda t=text, f=frac: self._apply_progress(t, f))

    def _apply_progress(self, text: str, frac) -> None:
        self.progress_var.set(text)
        try:
            self.progress["value"] = max(0.0, min(1.0, float(frac))) * 100
        except Exception:
            pass

    def download_tools_ui(self) -> None:
        if self.downloading:
            messagebox.showinfo("请稍候", "工具链下载正在进行中。", parent=self)
            return
        self.downloading = True
        self.btn_dl_tools.configure(state="disabled")
        self._apply_progress("开始准备工具链…", 0.0)

        def work():
            try:
                exe = core.download_scrcpy(self.cfg, progress_cb=self._proc_progress, log=self.backend.log)
                self.backend.log("scrcpy 与 adb 已就绪，继续准备剪贴板助手…", "OK")
                self.ui_q.put(lambda: self._apply_progress("scrcpy 完成，正在下载剪贴板助手…", 1.0))
                try:
                    core.download_clip_helper(self.cfg, log=self.backend.log)
                except Exception as ce:
                    self.backend.log(f"剪贴板助手下载失败（不影响投屏）：{ce}", "WARN")
                self.ui_q.put(lambda: self._finish_tools(True, f"工具链已就绪：{exe}"))
            except Exception as e:
                self.backend.log(f"准备工具链失败：{e}", "ERROR")
                self.ui_q.put(lambda: self._finish_tools(False, f"下载失败：{e}"))

        threading.Thread(target=work, daemon=True).start()

    def _finish_tools(self, ok: bool, msg: str) -> None:
        self.downloading = False
        self.btn_dl_tools.configure(state="normal")
        self._refresh_tool_status()
        self.progress_var.set(msg)
        if ok:
            self.progress["value"] = 100
        self._log(msg, "OK" if ok else "ERROR")

    # ------------------------------------------------------------------ 配置导出 / 导入
    def export_config_ui(self) -> None:
        path = filedialog.asksaveasfilename(
            parent=self, title="导出配置", defaultextension=".json", initialfile="PhoneRemote-config.json",
            filetypes=[("JSON 配置", "*.json"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            core.export_config(self.cfg, path)
            self._log(f"配置已导出：{path}", "OK")
            self.status_var.set(f"已导出配置：{path}")
        except Exception as e:
            messagebox.showerror("导出失败", str(e), parent=self)

    def import_config_ui(self) -> None:
        path = filedialog.askopenfilename(
            parent=self, title="导入配置",
            filetypes=[("JSON 配置", "*.json"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            new_cfg = core.import_config(path)
        except Exception as e:
            messagebox.showerror("导入失败", f"配置文件无效：{e}", parent=self)
            return
        self._apply_imported_config(new_cfg)
        self._log(f"已导入配置：{path}", "OK")
        messagebox.showinfo(
            "导入成功",
            "配置已应用并保存。\n"
            "· 画面/重连等选项已同步到界面；\n"
            "· 后台守护开关以实际运行状态为准，可在「自动重连」页手动切换；\n"
            "· 后台守护进程会在下一轮读取到新的间隔等参数。",
            parent=self,
        )

    def _apply_imported_config(self, new_cfg: dict) -> None:
        self.cfg = new_cfg
        self.backend.cfg = new_cfg
        core.save_config(new_cfg)
        # 导入即重置本地基准快照，避免把导入前的旧值误判为“未改动”而回填
        self._cfg_base = dict(new_cfg)
        self.selected_serial = str(new_cfg.get("serial") or self.selected_serial)
        self.v_no_audio.set(bool(new_cfg.get("no_audio", True)))
        self.v_screen_off.set(bool(new_cfg.get("turn_screen_off", False)))
        self.v_touches.set(bool(new_cfg.get("show_touches", True)))
        self.v_record.set(bool(new_cfg.get("record_on_start", False)))
        self.codec.set(str(new_cfg.get("video_codec", "auto")))
        cur_tuple = (new_cfg.get("max_size", 1080), new_cfg.get("max_fps", 30),
                     str(new_cfg.get("video_bit_rate", "4M")))
        cur_preset = "自定义"
        for name, val in PRESETS.items():
            if val == cur_tuple:
                cur_preset = name
                break
        self.preset.set(cur_preset)
        self.v_auto_relaunch.set(bool(new_cfg.get("auto_relaunch_scrcpy", False)))
        iv = str(new_cfg.get("watchdog_interval", 10))
        self.watchdog_interval.set(iv if iv in ("10", "15", "30", "60") else "10")
        self.v_tray.set(bool(new_cfg.get("minimize_to_tray", True)))
        self.remote_path_var.set(str(new_cfg.get("remote_path") or "/sdcard/Download/"))
        self.overview_vars["记忆无线地址"].set(self._remembered_text())
        # 导入的配置可能修改了 adb/scrcpy/vendor 路径，立即重新定位工具链
        self._refresh_tool_status()
        self._render_saved_devices()

    # ------------------------------------------------------------------ 多设备记忆
    def _render_saved_devices(self) -> None:
        try:
            items = core.saved_devices(self.cfg)
            active = str(self.cfg.get("last_wifi_addr") or "").strip()
            for iid in list(self.saved_tree.get_children()):
                self.saved_tree.delete(iid)
            for it in items:
                self.saved_tree.insert(
                    "", "end", iid=it["addr"],
                    values=(it.get("model") or "未知型号", it["addr"],
                            "当前" if it["addr"] == active else ""))
        except Exception:
            pass

    def connect_saved_device(self) -> None:
        sel = self.saved_tree.selection()
        if not sel:
            messagebox.showinfo("请选择设备", "请先在列表中选中一台已保存设备。", parent=self)
            return
        addr = sel[0]
        self.status_var.set(f"状态：正在连接已保存设备 {addr}…")

        def work():
            _, out, err = self.backend.run(["connect", addr], timeout=15, quiet=True)
            ok = self.backend._connect_ok(out)
            if ok:
                core.set_active_addr(self.cfg, addr)
                core.remember_device(self.cfg, addr)
                self._save_config()
                self.selected_serial = addr
                self.backend.log(f"已连接到已保存设备：{addr}", "OK")
            else:
                self.backend.log(f"连接已保存设备失败：{addr}：{(out or err)[:200]}", "ERROR")
            return ok

        def done(ok):
            self.status_var.set(f"状态：已连接 {addr}" if ok else f"状态：连接 {addr} 失败")
            if not ok:
                messagebox.showwarning("连接失败", f"无法连接 {addr}。\n请确认该设备在线且与电脑处于同一局域网。", parent=self)

        self._run_async(work, done)

    def delete_saved_device(self) -> None:
        sel = self.saved_tree.selection()
        if not sel:
            messagebox.showinfo("请选择设备", "请先在列表中选中要删除的已保存设备。", parent=self)
            return
        addr = sel[0]
        if not messagebox.askyesno("删除已保存设备", f"从已保存列表中删除 {addr}？\n不会影响当前连接。", parent=self):
            return
        core.forget_device(self.cfg, addr)
        if addr == str(self.cfg.get("last_wifi_addr") or ""):
            self.cfg["last_wifi_addr"] = ""
            self.cfg["wifi_ip"] = ""
            self.cfg["serial"] = ""
        self._save_config()
        self.backend.log(f"已删除已保存设备：{addr}", "INFO")
        self._render_saved_devices()
        self.overview_vars["记忆无线地址"].set(self._remembered_text())

    # ------------------------------------------------------------------ 基础工具方法
    def _open_local(self, path: str) -> None:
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


DOC_TEXT = """PhoneRemote 使用说明与功能边界（v2.1.5 · 通用 Android）

一、界面结构
左侧为 6 个功能页 +「使用说明」「运行日志」；顶部右侧显示当前设备连接状态，底部状态栏显示当前操作进度。

二、首次配置（手机端，一次性）
1. 设置 → 关于手机 → 连点「版本号」7 次开启开发者选项。
2. 开发者选项中开启：
   - USB 调试（必需）
   - USB 调试（安全设置）（华为 / 荣耀等机型必需，开启后需重启手机，否则键鼠/快捷按键无法注入）
   - 无线调试（Android 11+ 可选；部分 HarmonyOS 4 机型无此开关，可直接用 USB 激活无线）
3. USB 连接电脑，通知栏选「传输文件」，弹窗勾选「始终允许」并点「允许」。

三、快速上手
- 连接设备页：
  · 自动连接（推荐）：自动复用在线无线 → 记忆地址 → USB 自动开无线 → USB 有线兜底。
  · USB 激活无线：插着 USB 一键开启 tcpip 5555 无线连接（无需手机端「无线调试」开关）。
  · 手动 IP / 配对…：弹窗中可手动输入 IP:端口，或用 Android 11+「无线调试配对码」免线连接。
- 投屏控制页：
  · 启动投屏控制：打开 scrcpy 窗口；只读查看仅看不控；截屏直接保存并打开 PNG。
  · 画质三档预设 + 编码器选择；勾选「同时录制 MP4」后，启动投屏时自动录像到 logs\\recordings。
  · 快捷按键：返回、主页、最近任务、亮屏/息屏、展开通知栏、切换横竖屏、音量±（直接作用于手机）。
- 文件管理页：
  · 顶部输入路径回车或双击目录进入；快速跳转按钮直达 下载/图片/相机/文档/根目录。
  · 底部四个操作：推送文件到这里、拉取选中到电脑（支持多选和整个目录）、安装 APK、新建文件夹。
- 剪贴板页：
  · 文本框里直接编辑文字后点「发送至手机」；或点「读取手机剪贴板」同时显示并复制到电脑。
  · 首次会自动下载并部署 adb-clip 助手（需手机亮屏解锁）。
  · 若投屏窗口已打开，也可直接用 scrcpy 原生同步（手机→电脑自动，电脑→手机 Ctrl+V）。
  · 「查看通知快照」以弹窗展示，支持复制与保存。

四、自动重连（单一后台服务，概念已精简）
- 一个开关控制「断线自动重连」，由独立后台守护执行：关闭主界面后依然有效。
- 智能换 IP 处理：先尝试记忆地址；若失败且手机插着 USB，会自动读取手机当前 WLAN IP 连接并回写新地址。
- 可勾选「登录 Windows 时自动启动后台守护」（写入启动文件夹，可随时取消）以及「无线恢复后自动拉起投屏窗口」。
- 边界：手机重启后 5555 端口被系统关闭；插上 USB 线后守护会自动补开端口并重连（默认 5 分钟冷却防抖），也可手动点「USB 激活无线」。
- 多设备记忆：连接成功过的无线设备会自动保存；在「连接设备」页的「已保存设备」列表可随时切换或删除，当前设备不可达时守护会自动尝试其它已保存设备。
- 托盘与配置：关闭主窗口默认最小化到系统托盘（托盘右键菜单可退出，可在「自动重连」页关闭该行为）；「设备与工具」页支持导出 / 导入 config.json，并可在那里再次打开「新手引导」。

五、常用快捷键（投屏控制窗口内）
右键 = 返回    中键 = 主页    滚轮 = 滑动
Ctrl+C / X / V = 复制 / 剪切 / 粘贴    Alt+F = 全屏

六、功能边界与排错
- 银行 / 支付 / DRM 应用禁止截屏或注入输入属于系统保护，无法绕过。
- 报 INJECT_EVENTS：开启「USB 调试（安全设置）」并重启手机。
- 连上黑屏：降画质档位、编码器切 h264，确认手机已解锁。
- 无线投屏卡顿：优先切「流畅」档；编码器选 h265（同画质更省带宽，不支持时自动回落 h264）；手机与电脑尽量连同一路由的 5GHz Wi-Fi，电脑走有线网更稳；程序已默认关闭 adb 的 mDNS 扫描（旧 adb server 需重启后生效）。
- 无线投屏偶发卡顿：可在控制页开「自动流畅模式」，网络差时自动降码率、恢复后自动升回；也可运行环境自检查看电脑 Wi-Fi 频段与网卡省电状态。
- 手机开热点、电脑连上后点「连接手机热点」可直连手机（不经路由器），适合路由器拥堵或不在同一网络时使用。
- 中文粘贴异常：在 config.json 将 legacy_paste 设为 true（或改用手机输入法）。
- 提示找不到 adb / scrcpy：到「设备与工具」点「一键准备 / 更新工具链」，或运行环境自检。
"""


def _ensure_stdio() -> None:
    """无控制台打包模式下 sys.stdout/stderr 可能为 None，避免 print 崩溃。"""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


if __name__ == "__main__":
    _ensure_stdio()
    if os.name != "nt":
        print("PhoneRemote 当前仅面向 Windows 10/11。")
        sys.exit(1)
    if any(a in sys.argv[1:] for a in ("--watchdog", "--start", "--stop", "--status", "--once")):
        import watchdog
        if "--watchdog" in sys.argv[1:]:
            sys.argv = [sys.argv[0]] + [a for a in sys.argv[1:] if a != "--watchdog"]
        code = 0
        try:
            watchdog.main()
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 0
        finally:
            # 无窗口打包模式下用 os._exit 立即退出，避免引导器处理非零退出码时弹窗阻塞
            os._exit(code)
    App().mainloop()
