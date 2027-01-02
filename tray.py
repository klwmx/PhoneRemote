# -*- coding: utf-8 -*-
"""轻量 Windows 系统托盘图标（纯 ctypes，无第三方依赖）。

用法（在主线程 / Tkinter 主循环中）：
    t = TrayIcon("PhoneRemote", tooltip="PhoneRemote", on_show=cb_show, on_exit=cb_exit)
    if t.start():
        t.notify("PhoneRemote", "已最小化到托盘，仍在后台运行")
    ...
    t.stop()

非 Windows 或初始化失败时 start() 返回 False，调用方应回退为普通关闭行为。
"""
from __future__ import annotations

import ctypes
import os
import sys

DWORD = ctypes.c_uint32
UINT = ctypes.c_uint32
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
LRESULT = ctypes.c_ssize_t
HANDLE = ctypes.c_void_p
HWND = HANDLE
HICON = HANDLE
HINSTANCE = HANDLE
HCURSOR = HANDLE
HBRUSH = HANDLE
HMENU = HANDLE

_WM_APP = 0x8000
_TRAY_CB = _WM_APP + 20
_WM_COMMAND = 0x0111
_WM_LBUTTONUP = 0x0202
_WM_LBUTTONDBLCLK = 0x0203
_WM_RBUTTONUP = 0x0205
_WM_CONTEXTMENU = 0x007B
_NIM_ADD, _NIM_MODIFY, _NIM_DELETE = 0, 1, 2
_NIF_MESSAGE, _NIF_ICON, _NIF_TIP, _NIF_INFO = 0x1, 0x2, 0x4, 0x10
_NIIF_INFO = 0x1
_TPM_RIGHTBUTTON = 0x0002
_TPM_RETURNCMD = 0x0100
_MF_STRING = 0x0
_ID_SHOW, _ID_EXIT = 1001, 1002


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16), ("Data3", ctypes.c_uint16),
                ("Data4", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", DWORD),
        ("hWnd", HWND),
        ("uID", UINT),
        ("uFlags", UINT),
        ("uCallbackMessage", UINT),
        ("hIcon", HICON),
        ("szTip", ctypes.c_wchar * 128),
        ("dwState", DWORD),
        ("dwStateMask", DWORD),
        ("szInfo", ctypes.c_wchar * 256),
        ("uTimeoutOrVersion", UINT),
        ("szInfoTitle", ctypes.c_wchar * 64),
        ("dwInfoFlags", DWORD),
        ("guidItem", _GUID),
        ("hBalloonIcon", HICON),
    ]


_WNDPROC = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(LRESULT, HWND, UINT, WPARAM, LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", UINT),
        ("lpfnWndProc", _WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", HINSTANCE),
        ("hIcon", HICON),
        ("hCursor", HCURSOR),
        ("hbrBackground", HBRUSH),
        ("lpszMenuName", ctypes.c_wchar_p),
        ("lpszClassName", ctypes.c_wchar_p),
    ]


_APIS_READY = False


def _prepare_apis() -> bool:
    """声明 Win32 函数签名，避免 64 位下句柄被截断。返回是否可用。"""
    global _APIS_READY
    if _APIS_READY:
        return True
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        shell32 = ctypes.windll.shell32

        kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        kernel32.GetModuleHandleW.restype = HINSTANCE

        user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        user32.RegisterClassW.restype = ctypes.c_ushort
        user32.UnregisterClassW.argtypes = [ctypes.c_wchar_p, HINSTANCE]
        user32.UnregisterClassW.restype = ctypes.c_int
        user32.CreateWindowExW.argtypes = [
            DWORD, ctypes.c_wchar_p, ctypes.c_wchar_p, DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            HWND, HMENU, HINSTANCE, ctypes.c_void_p,
        ]
        user32.CreateWindowExW.restype = HWND
        user32.DestroyWindow.argtypes = [HWND]
        user32.DestroyWindow.restype = ctypes.c_int
        user32.DefWindowProcW.argtypes = [HWND, UINT, WPARAM, LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.LoadIconW.argtypes = [HINSTANCE, ctypes.c_void_p]
        user32.LoadIconW.restype = HICON
        user32.CreatePopupMenu.argtypes = []
        user32.CreatePopupMenu.restype = HMENU
        user32.AppendMenuW.argtypes = [HMENU, UINT, ctypes.c_size_t, ctypes.c_wchar_p]
        user32.AppendMenuW.restype = ctypes.c_int
        user32.DestroyMenu.argtypes = [HMENU]
        user32.DestroyMenu.restype = ctypes.c_int
        user32.TrackPopupMenu.argtypes = [HMENU, UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                          HWND, ctypes.c_void_p]
        user32.TrackPopupMenu.restype = ctypes.c_int
        user32.SetForegroundWindow.argtypes = [HWND]
        user32.SetForegroundWindow.restype = ctypes.c_int
        user32.GetCursorPos.argtypes = [ctypes.c_void_p]
        user32.GetCursorPos.restype = ctypes.c_int
        user32.PostMessageW.argtypes = [HWND, UINT, WPARAM, LPARAM]
        user32.PostMessageW.restype = ctypes.c_int

        shell32.Shell_NotifyIconW.argtypes = [DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
        shell32.Shell_NotifyIconW.restype = ctypes.c_int
        shell32.ExtractIconW.argtypes = [HINSTANCE, ctypes.c_wchar_p, UINT]
        shell32.ExtractIconW.restype = HICON
        _APIS_READY = True
        return True
    except Exception:
        return False


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class TrayIcon:
    """系统托盘图标：左键显示主窗口，右键弹出「显示主窗口 / 退出」菜单。"""

    def __init__(self, tooltip: str = "PhoneRemote", on_show=None, on_exit=None, icon_path: str | None = None):
        self.tooltip = (tooltip or "PhoneRemote")[:127]
        self.on_show = on_show
        self.on_exit = on_exit
        self.icon_path = icon_path or sys.executable
        self.hwnd: int | None = None
        self._class_name = f"PhoneRemoteTrayWnd_{os.getpid()}"
        self._proc_ref = None
        self._hicon = None
        self._nid = None

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> bool:
        if not _prepare_apis():
            return False
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            shell32 = ctypes.windll.shell32
            hinst = kernel32.GetModuleHandleW(None)

            hicon = None
            try:
                hicon = shell32.ExtractIconW(hinst, self.icon_path, 0)
            except Exception:
                hicon = None
            if not hicon:
                hicon = user32.LoadIconW(None, ctypes.c_void_p(32512))  # IDI_APPLICATION
            self._hicon = hicon

            self._proc_ref = _WNDPROC(self._wnd_proc)
            wc = WNDCLASSW()
            wc.style = 0
            wc.lpfnWndProc = self._proc_ref
            wc.cbClsExtra = 0
            wc.cbWndExtra = 0
            wc.hInstance = hinst
            wc.hIcon = hicon
            wc.hCursor = None
            wc.hbrBackground = None
            wc.lpszMenuName = None
            wc.lpszClassName = self._class_name
            user32.RegisterClassW(ctypes.byref(wc))
            hwnd = user32.CreateWindowExW(0, self._class_name, self._class_name, 0,
                                          0, 0, 0, 0, None, None, hinst, None)
            if not hwnd:
                return False
            self.hwnd = hwnd

            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = hwnd
            nid.uID = 1
            nid.uFlags = _NIF_MESSAGE | _NIF_ICON | _NIF_TIP
            nid.uCallbackMessage = _TRAY_CB
            nid.hIcon = hicon
            nid.szTip = self.tooltip
            if not shell32.Shell_NotifyIconW(_NIM_ADD, ctypes.byref(nid)):
                user32.DestroyWindow(hwnd)
                self.hwnd = None
                return False
            self._nid = nid
            return True
        except Exception:
            self.hwnd = None
            return False

    def stop(self) -> None:
        try:
            if self.hwnd and _prepare_apis():
                shell32 = ctypes.windll.shell32
                user32 = ctypes.windll.user32
                if self._nid is not None:
                    shell32.Shell_NotifyIconW(_NIM_DELETE, ctypes.byref(self._nid))
                user32.DestroyWindow(self.hwnd)
                try:
                    user32.UnregisterClassW(self._class_name, ctypes.windll.kernel32.GetModuleHandleW(None))
                except Exception:
                    pass
        except Exception:
            pass
        finally:
            self.hwnd = None
            self._nid = None

    # ------------------------------------------------------------------ 气泡通知
    def notify(self, title: str, text: str, timeout_ms: int = 4000) -> None:
        if not self.hwnd or not _prepare_apis():
            return
        try:
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = self.hwnd
            nid.uID = 1
            nid.uFlags = _NIF_INFO
            nid.szInfoTitle = (title or "")[:63]
            nid.szInfo = (text or "")[:255]
            nid.dwInfoFlags = _NIIF_INFO
            nid.uTimeoutOrVersion = int(timeout_ms)
            ctypes.windll.shell32.Shell_NotifyIconW(_NIM_MODIFY, ctypes.byref(nid))
        except Exception:
            pass

    # ------------------------------------------------------------------ 消息处理
    def _invoke(self, cb) -> None:
        if not cb:
            return
        try:
            cb()
        except Exception:
            pass

    def _show_menu(self) -> None:
        user32 = ctypes.windll.user32
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            user32.AppendMenuW(menu, _MF_STRING, _ID_SHOW, "显示主窗口")
            user32.AppendMenuW(menu, _MF_STRING, _ID_EXIT, "退出 PhoneRemote")
            pt = _POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(self.hwnd)
            cmd = user32.TrackPopupMenu(menu, _TPM_RIGHTBUTTON | _TPM_RETURNCMD,
                                        pt.x, pt.y, 0, self.hwnd, None)
            if cmd == _ID_SHOW:
                self._invoke(self.on_show)
            elif cmd == _ID_EXIT:
                self._invoke(self.on_exit)
            user32.PostMessageW(self.hwnd, 0, 0, 0)
        finally:
            user32.DestroyMenu(menu)

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == _TRAY_CB:
                low = int(lparam) & 0xFFFF
                if low in (_WM_LBUTTONUP, _WM_LBUTTONDBLCLK):
                    self._invoke(self.on_show)
                elif low in (_WM_RBUTTONUP, _WM_CONTEXTMENU):
                    self._show_menu()
                return 0
            if msg == _WM_COMMAND:
                cmd = int(wparam) & 0xFFFF
                if cmd == _ID_SHOW:
                    self._invoke(self.on_show)
                elif cmd == _ID_EXIT:
                    self._invoke(self.on_exit)
                return 0
        except Exception:
            pass
        return ctypes.windll.user32.DefWindowProcW(hwnd, msg, wparam, lparam)
