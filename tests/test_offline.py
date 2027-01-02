# -*- coding: utf-8 -*-
"""PhoneRemote 离线测试（不依赖真实手机）。

运行：python tests\\test_offline.py
覆盖：scrcpy 参数组装、设备解析、无线激活/配对、远程目录解析、设备信息采集、工具命名等。
"""

from __future__ import annotations

import json
import os
import queue
import sys
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import core  # noqa: E402
import backend as bk  # noqa: E402
import watchdog as wd  # noqa: E402


class StubBackend(bk.AdbBackend):
    """重写 run() 的桩后端：按规则返回预设输出，不执行真实 adb。"""

    def __init__(self, cfg, responses=None):
        patches = [
            mock.patch.object(core, "find_adb", return_value="adb.exe"),
            mock.patch.object(core, "find_scrcpy", return_value="scrcpy.exe"),
            mock.patch.object(core, "vendor_paths", return_value=("clip.jar", "clip")),
        ]
        for p in patches:
            p.start()
        self._patches = patches
        super().__init__(queue.Queue(), cfg)
        self.responses = responses or []
        self.calls: list[list[str]] = []

    def close(self):
        for p in self._patches:
            p.stop()

    def run(self, args, timeout=30, quiet=False):
        self.calls.append(list(args))
        for match, resp in self.responses:
            try:
                if match(args):
                    return resp if isinstance(resp, tuple) else (0, resp, "")
            except Exception:
                continue
        return 0, "", ""


def cfg_set(**kw) -> dict:
    cfg = dict(core.DEFAULT_CONFIG)
    cfg.update(kw)
    return cfg


class CoreTests(unittest.TestCase):
    def test_asset_name(self):
        name = core.scrcpy_asset_name()
        self.assertIn("scrcpy-win", name)
        self.assertTrue(name.endswith(core.SCRCPY_VERSION + ".zip"))

    def test_scrcpy_args(self):
        args = core.build_scrcpy_args(
            "scrcpy.exe", "192.168.1.20:5555",
            cfg_set(show_touches=True, turn_screen_off=True, video_codec="h264", no_audio=True),
            title="PhoneRemote - Demo", read_only=True, record_path=r"C:\tmp\a b.mp4",
        )
        self.assertIn("--serial", args)
        self.assertIn("--window-title", args)
        self.assertIn("--no-audio", args)
        self.assertIn("--show-touches", args)
        self.assertIn("--turn-screen-off", args)
        self.assertIn("--video-codec=h264", args)
        self.assertIn("--no-control", args)
        self.assertTrue(any(a.startswith("--record=") for a in args))

        args2 = core.build_scrcpy_args(
            "scrcpy.exe", "SERIAL",
            cfg_set(show_touches=False, no_audio=False, video_codec="auto",
                    clipboard_autosync=False, legacy_paste=True, max_size=720, max_fps=15),
        )
        for removed in ("--show-touches", "--no-audio", "--no-control"):
            self.assertNotIn(removed, args2)
        self.assertIn("--no-clipboard-autosync", args2)
        self.assertIn("--legacy-paste", args2)
        self.assertFalse(any(a.startswith("--record=") for a in args2))
        self.assertEqual(args2[args2.index("--max-size") + 1], "720")
        self.assertEqual(args2[args2.index("--max-fps") + 1], "15")

    def test_connect_ok(self):
        self.assertTrue(bk.AdbBackend._connect_ok("connected to 192.168.1.5:5555"))
        self.assertFalse(bk.AdbBackend._connect_ok("cannot connect to 192.168.1.5:5555: Connection refused"))
        self.assertFalse(bk.AdbBackend._connect_ok("failed to connect to '192.168.1.5:5555'"))


class BackendStubTests(unittest.TestCase):
    def test_list_devices(self):
        out = (
            "List of devices attached\n"
            "R58M12345AB\tdevice product:a52x model:Galaxy_A52 device:a52x transport_id:1\n"
            "192.168.1.20:5555\tdevice product:demo model:Pixel_7 device:demo transport_id:2\n"
            "DEMO00000001\tunauthorized usb:1-1 transport_id:3\n"
        )
        b = StubBackend(cfg_set(), [(lambda a: "devices" in a and "-l" in a, out)])
        devs = b.list_devices()
        b.close()
        self.assertEqual(len(devs), 3)
        self.assertEqual(devs[0]["serial"], "R58M12345AB")
        self.assertEqual(devs[0]["model"], "Galaxy_A52")
        self.assertFalse(devs[0]["wifi"])
        self.assertTrue(devs[1]["wifi"])
        self.assertEqual(devs[1]["state"], "device")
        self.assertEqual(devs[2]["state"], "unauthorized")

    def test_enable_wireless(self):
        cfg = cfg_set(wifi_port=5555)
        b = StubBackend(cfg, [
            (lambda a: "wlan0" in a, (0, "    inet 192.168.1.23/24 brd 192.168.1.255 scope global wlan0", "")),
            (lambda a: "tcpip" in a, (0, "restarting in TCP mode port: 5555", "")),
            (lambda a: "connect" in a, (0, "connected to 192.168.1.23:5555", "")),
        ])
        with mock.patch.object(core, "save_config"):
            with mock.patch.object(bk.time, "sleep"):
                ok, ip = b.enable_wireless("R58M12345AB")
        b.close()
        self.assertTrue(ok)
        self.assertEqual(ip, "192.168.1.23")
        self.assertEqual(cfg["last_wifi_addr"], "192.168.1.23:5555")
        self.assertEqual(cfg["serial"], "192.168.1.23:5555")
        self.assertIn("192.168.1.23:5555", [d["addr"] for d in core.saved_devices(cfg)])

    def test_enable_wireless_failure(self):
        cfg = cfg_set()
        b = StubBackend(cfg, [
            (lambda a: "wlan0" in a, (0, "    inet 10.0.0.8/24 scope global wlan0", "")),
            (lambda a: "tcpip" in a, (1, "", "error: device 'X' not found")),
        ])
        with mock.patch.object(core, "save_config"):
            ok, ip = b.enable_wireless("X")
        b.close()
        self.assertFalse(ok)
        self.assertEqual(ip, "10.0.0.8")
        self.assertEqual(cfg["last_wifi_addr"], "")

    def test_pair_wireless(self):
        cfg = cfg_set()
        b = StubBackend(cfg, [
            (lambda a: "pair" in a, (0, "Successfully paired to 192.168.1.10:37000 [guid=adb-abc]", "")),
            (lambda a: "connect" in a, (0, "connected to 192.168.1.10:5555", "")),
        ])
        with mock.patch.object(core, "save_config"):
            ok = b.pair_wireless("192.168.1.10", "37000", "123456", "5555")
        b.close()
        self.assertTrue(ok)
        self.assertEqual(cfg["wifi_ip"], "192.168.1.10")
        self.assertEqual(cfg["wifi_port"], 5555)
        self.assertEqual(cfg["last_wifi_addr"], "192.168.1.10:5555")

    def test_list_remote(self):
        out = "Download/\nPictures/\nnote.txt\n中文 文件.txt\n"
        b = StubBackend(cfg_set(), [(lambda a: any("ls -1p" in x for x in a), (0, out, ""))])
        ok, items, err = b.list_remote("SERIAL", "/sdcard/")
        b.close()
        self.assertTrue(ok)
        self.assertEqual(err, "")
        self.assertEqual([i["name"] for i in items], ["Download", "Pictures", "note.txt", "中文 文件.txt"])
        self.assertTrue(items[0]["is_dir"])
        self.assertFalse(items[2]["is_dir"])

    def test_list_remote_error(self):
        b = StubBackend(cfg_set(), [
            (lambda a: any("ls -1p" in x for x in a), (1, "", "ls: /nope: No such file or directory")),
        ])
        ok, items, err = b.list_remote("SERIAL", "/nope")
        b.close()
        self.assertFalse(ok)
        self.assertEqual(items, [])
        self.assertIn("No such file", err)

    def test_collect_device_info(self):
        props = {
            "ro.product.model": "DEMO-AL00",
            "ro.product.manufacturer": "DemoCorp",
            "ro.build.version.release": "12",
            "ro.build.version.sdk": "31",
            "ro.build.display.id": "DemoOS 4.0.0",
            "ro.serialno": "SER123",
        }

        def match_prop(a):
            return "getprop" in a

        b = StubBackend(cfg_set(), [
            (match_prop, (0, "", "")),
            (lambda a: "wm" in a, (0, "Physical size: 1080x2400\n", "")),
            (lambda a: "battery" in a, (0, "Current Battery Service state:\n  level: 85\n  status: 2\n", "")),
            (lambda a: "wlan0" in a, (0, "    inet 192.168.1.23/24 scope global wlan0", "")),
        ])
        b.get_prop = lambda serial, prop: props.get(prop, "")
        rows = dict(b.collect_device_info("192.168.1.23:5555"))
        b.close()
        self.assertEqual(rows["型号"], "DEMO-AL00")
        self.assertEqual(rows["Android 版本"], "12")
        self.assertEqual(rows["分辨率"], "1080x2400")
        self.assertIn("85%", rows["电池电量"])
        self.assertIn("充电中", rows["电池电量"])
        self.assertEqual(rows["WLAN IP"], "192.168.1.23")
        self.assertIn("Wi-Fi", rows["连接方式"])


class RemoteBrowserParsingTests(unittest.TestCase):
    def test_posixpath_behaviour_for_remote_paths(self):
        import posixpath
        self.assertEqual(posixpath.normpath("/sdcard/Download/"), "/sdcard/Download")
        self.assertEqual(posixpath.join("/sdcard/Download", "a.txt"), "/sdcard/Download/a.txt")


class QuickActionAndFolderTests(unittest.TestCase):
    def test_quick_action_keyevents(self):
        b = StubBackend(cfg_set())
        ok_back = b.quick_action("SERIAL", "back")
        ok_unknown = b.quick_action("SERIAL", "not_a_key")
        b.close()
        self.assertTrue(ok_back)
        self.assertFalse(ok_unknown)
        flat = [x for call in b.calls for x in call]
        self.assertIn("input", flat)
        self.assertIn("4", flat)

    def test_quick_action_rotate_toggles(self):
        b = StubBackend(cfg_set(), [(lambda a: "get" in a and "user_rotation" in a, (0, "0", ""))])
        ok = b.quick_action("SERIAL", "rotate")
        calls = list(b.calls)
        b.close()
        self.assertTrue(ok)
        self.assertTrue(any("user_rotation" in " ".join(c) and c[-1] == "1" for c in calls if "wm" in c))

    def test_create_remote_dir(self):
        b = StubBackend(cfg_set())
        ok1 = b.create_remote_dir("SERIAL", "/sdcard/Download", "旅行照片")
        ok2 = b.create_remote_dir("SERIAL", "/sdcard/", "")
        ok3 = b.create_remote_dir("SERIAL", "/sdcard/", "a/b")
        ok4 = b.create_remote_dir("SERIAL", "/sdcard/", "..")
        b.close()
        self.assertTrue(ok1)
        self.assertFalse(ok2 or ok3 or ok4)
        mkdir_calls = [c for c in b.calls if any("mkdir -p" in x for x in c)]
        self.assertEqual(len(mkdir_calls), 1)


class WatchdogSmartReconnectTests(unittest.TestCase):
    def test_usb_fallback_updates_ip_when_remembered_fails(self):
        cfg = cfg_set(last_wifi_addr="192.168.1.5:5555", wifi_ip="192.168.1.5", wifi_port=5555)

        def fake_run_adb(adb, args, timeout=12):
            if "devices" in args:
                return 0, "List of devices attached\nUSB-DEV-01\tdevice product:x model:y\n", ""
            if "wlan0" in args:
                return 0, "    inet 192.168.1.99/24 brd 192.168.1.255 scope global wlan0\n", ""
            if args and args[0] == "connect":
                target = args[1]
                if target == "192.168.1.99:5555":
                    return 0, "connected to 192.168.1.99:5555", ""
                return 0, f"cannot connect to {target}: Connection refused", ""
            return 0, "", ""

        saved = []
        with mock.patch.object(core, "find_adb", return_value="adb.exe"), \
             mock.patch.object(wd, "run_adb", side_effect=fake_run_adb), \
             mock.patch.object(wd, "is_online", return_value=False), \
             mock.patch.object(wd, "maybe_relaunch_scrcpy"), \
             mock.patch.object(core, "save_config", side_effect=lambda c: saved.append(dict(c))):
            ok = wd.check_once(cfg, verbose=False)

        self.assertTrue(ok)
        self.assertEqual(cfg["last_wifi_addr"], "192.168.1.99:5555")
        self.assertEqual(cfg["wifi_ip"], "192.168.1.99")
        self.assertTrue(saved and saved[-1]["last_wifi_addr"] == "192.168.1.99:5555")

    def test_no_usb_means_no_fallback_success(self):
        cfg = cfg_set(last_wifi_addr="192.168.1.5:5555", wifi_ip="192.168.1.5")

        def fake_run_adb(adb, args, timeout=12):
            if "devices" in args:
                return 0, "List of devices attached\n", ""
            if args and args[0] == "connect":
                return 0, "cannot connect to 192.168.1.5:5555: Connection refused", ""
            return 0, "", ""

        with mock.patch.object(core, "find_adb", return_value="adb.exe"), \
             mock.patch.object(wd, "run_adb", side_effect=fake_run_adb), \
             mock.patch.object(wd, "is_online", return_value=False), \
             mock.patch.object(wd, "maybe_relaunch_scrcpy"):
            ok = wd.check_once(cfg, verbose=False)
        self.assertFalse(ok)



class DiagnosticsOfflineTests(unittest.TestCase):
    def test_collect_diagnostics_without_device(self):
        import types
        b = StubBackend(cfg_set(), [(lambda a: a[:1] == ["version"], (0, "Android Debug Bridge version 1.0.41", ""))])
        fake_proc = types.SimpleNamespace(stdout="scrcpy 2.x\n", stderr="")
        with mock.patch.object(bk.subprocess, "run", return_value=fake_proc):
            items = b.collect_diagnostics("")
        b.close()
        self.assertTrue(len(items) >= 8)
        self.assertTrue(any("Python" in txt for _, txt in items))
        self.assertTrue(any("跳过设备侧检测" in txt for _, txt in items))


class FrozenModeTests(unittest.TestCase):
    def test_watchdog_command_frozen(self):
        fake_exe = r"C://Apps//PhoneRemote//PhoneRemote.exe"
        with mock.patch.object(sys, "frozen", True, create=True), \
             mock.patch.object(sys, "executable", fake_exe):
            self.assertEqual(core.watchdog_command(), [fake_exe, "--watchdog"])

    def test_install_autostart_frozen(self):
        import tempfile
        fake_exe = r"C://Apps//PhoneRemote//PhoneRemote.exe"
        with tempfile.TemporaryDirectory() as tmp:
            bat = os.path.join(tmp, "PhoneRemoteWatchdog.bat")
            with mock.patch.object(sys, "frozen", True, create=True), \
                 mock.patch.object(sys, "executable", fake_exe), \
                 mock.patch.object(core, "autostart_path", return_value=bat):
                ok, path = core.install_autostart()
                self.assertTrue(ok)
                raw = open(bat, "rb").read()
            self.assertIn(b"--watchdog", raw)
            self.assertIn(b"PhoneRemote.exe", raw)
            self.assertNotIn(b"watchdog.py", raw)

    def test_start_watchdog_frozen_launches_self(self):
        import sys as _sys
        fake_exe = r"C://Apps//PhoneRemote//PhoneRemote.exe"
        calls = []
        class FakePopen:
            def __init__(self, cmd, **kw):
                calls.append(cmd)
        statuses = [(False, 0)] + [(True, 4321)] * 20
        with mock.patch.object(_sys, "frozen", True, create=True), \
             mock.patch.object(_sys, "executable", fake_exe), \
             mock.patch.object(core, "watchdog_status", side_effect=statuses), \
             mock.patch.object(core.subprocess, "Popen", FakePopen):
            ok, msg = core.start_watchdog()
        self.assertTrue(ok)
        self.assertEqual(calls[0], [fake_exe, "--watchdog"])


class AutoTcpipRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.cfg = core.DEFAULT_CONFIG.copy()
        self.cfg["wifi_ip"] = "192.168.1.50"
        self.cfg["wifi_port"] = 5555
        self.cfg["last_wifi_addr"] = "192.168.1.50:5555"
        self.saved = []

    def run_check(self, is_online_map, connect_results, usb_serial="USBSERIAL1", ip="192.168.1.50"):
        adb_calls = []

        def fake_run_adb(adb, args, timeout=12):
            adb_calls.append(args)
            if args[:1] == ["-s"] and "tcpip" in args:
                return 0, f"restarting in TCP mode port: {args[-1]}", ""
            return 0, "", ""

        with mock.patch.object(wd.core, "find_adb", return_value="/fake/adb"), \
             mock.patch.object(wd.core, "save_config", side_effect=lambda c: self.saved.append(dict(c))), \
             mock.patch.object(wd, "is_online", side_effect=lambda adb, s: is_online_map.get(s, False)), \
             mock.patch.object(wd, "usb_online_serial", return_value=usb_serial), \
             mock.patch.object(wd, "phone_wlan_ip", return_value=ip), \
             mock.patch.object(wd, "try_connect", side_effect=list(connect_results)), \
             mock.patch.object(wd, "run_adb", side_effect=fake_run_adb), \
             mock.patch.object(wd.time, "sleep", return_value=None):
            ok = wd.check_once(self.cfg, verbose=False)
        tcpip_calls = [a for a in adb_calls if "tcpip" in a]
        return ok, tcpip_calls

    def test_online_wifi_never_triggers_tcpip(self):
        ok, tcpip = self.run_check({"192.168.1.50:5555": True}, [])
        self.assertTrue(ok)
        self.assertEqual(tcpip, [])

    def test_reboot_phone_with_usb_auto_tcpip_recovers(self):
        # 记忆地址和候选地址首次 connect 均失败（端口未开），tcpip 后第二次 connect 成功
        ok, tcpip = self.run_check({}, [False, True], ip="192.168.1.50")
        self.assertTrue(ok)
        self.assertEqual(tcpip, [["-s", "USBSERIAL1", "tcpip", "5555"]])
        self.assertEqual(self.cfg["last_wifi_addr"], "192.168.1.50:5555")
        self.assertIn("_last_auto_tcpip_ts", self.cfg)
        self.assertTrue(len(self.saved) >= 2)

    def test_cooldown_blocks_repeated_tcpip(self):
        self.cfg["_last_auto_tcpip_ts"] = time.time()
        ok, tcpip = self.run_check({}, [False], ip="192.168.1.50")
        self.assertFalse(ok)
        self.assertEqual(tcpip, [])

    def test_no_usb_does_not_tcpip(self):
        ok, tcpip = self.run_check({}, [False], usb_serial="", ip="")
        self.assertFalse(ok)
        self.assertEqual(tcpip, [])


class UpdateCheckTests(unittest.TestCase):
    def test_version_parse_and_compare(self):
        self.assertEqual(core.parse_version("v2.1.1"), (2, 1, 1))
        self.assertEqual(core.parse_version("PhoneRemote-2.2"), (2, 2))
        self.assertTrue(core.is_newer_version("v2.2.0", "2.1.1"))
        self.assertTrue(core.is_newer_version("2.1.0.1", "2.1.0"))
        self.assertFalse(core.is_newer_version("2.1", "2.1.0"))
        self.assertFalse(core.is_newer_version("v2.1.0", "2.1.1"))

    def _fake_response(self, payload):
        import io
        body = json.dumps(payload).encode("utf-8")
        class Resp(io.BytesIO):
            def __enter__(self):
                return self
            def __exit__(self, *a):
                self.close()
        return Resp(body)

    def test_check_for_update_found_and_uptodate(self):
        with mock.patch.object(core.urllib.request, "urlopen",
                               return_value=self._fake_response({"tag_name": "v9.9.9", "html_url": "https://github.com/klwmx/PhoneRemote/releases/tag/v9.9.9"})):
            r = core.check_for_update(current="2.1.1")
        self.assertTrue(r["ok"] and r["has_update"])
        self.assertEqual(r["latest"], "v9.9.9")
        with mock.patch.object(core.urllib.request, "urlopen",
                               return_value=self._fake_response({"tag_name": "v2.1.1", "html_url": "x"})):
            r2 = core.check_for_update(current="2.1.1")
        self.assertTrue(r2["ok"] and not r2["has_update"])

    def test_check_for_update_network_error_is_soft(self):
        with mock.patch.object(core.urllib.request, "urlopen", side_effect=OSError("timeout")):
            r = core.check_for_update(current="2.1.1")
        self.assertFalse(r["ok"])
        self.assertFalse(r["has_update"])
        self.assertIn("timeout", r["error"])

class SyncToDirTests(unittest.TestCase):
    def test_whitelist_sync_preserves_personal_data(self):
        import importlib.util
        import tempfile
        spec = importlib.util.spec_from_file_location(
            "sync_to_dir", os.path.join(ROOT, "scripts", "sync_to_dir.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src")
            dst = os.path.join(tmp, "dst")
            os.makedirs(os.path.join(src, "scripts"))
            os.makedirs(os.path.join(dst, "logs"))
            for rel in ("core.py", "watchdog.py", "scripts/build_exe.py"):
                with open(os.path.join(src, rel.replace("/", os.sep)), "w", encoding="utf-8") as f:
                    f.write("NEW\n")
            with open(os.path.join(src, "config.json"), "w", encoding="utf-8") as f:
                f.write("SHOULD_NOT_COPY")
            with open(os.path.join(dst, "config.json"), "w", encoding="utf-8") as f:
                f.write("PERSONAL_CFG")
            with open(os.path.join(dst, "logs", "keep.log"), "w", encoding="utf-8") as f:
                f.write("LOG")
            with open(os.path.join(dst, "PhoneRemote.exe"), "wb") as f:
                f.write(b"EXE")

            # dry-run 不写入文件
            preview = mod.sync_dir(src, dst, dry_run=True)
            self.assertIn("core.py", preview)
            self.assertNotIn("config.json", preview)
            self.assertFalse(os.path.exists(os.path.join(dst, "core.py")))

            done = mod.sync_dir(src, dst)
            self.assertIn("core.py", done)
            with open(os.path.join(dst, "config.json"), encoding="utf-8") as f:
                self.assertEqual(f.read(), "PERSONAL_CFG")
            with open(os.path.join(dst, "logs", "keep.log"), encoding="utf-8") as f:
                self.assertEqual(f.read(), "LOG")
            self.assertTrue(os.path.exists(os.path.join(dst, "PhoneRemote.exe")))
            self.assertFalse(os.path.exists(os.path.join(dst, "config.json.bak")))
            with self.assertRaises(ValueError):
                mod.sync_dir(src, src)


class HardeningTests(unittest.TestCase):
    def test_safe_int_and_float(self):
        self.assertEqual(core.safe_int("30", 10, 5), 30)
        self.assertEqual(core.safe_int("abc", 10, 5), 10)
        self.assertEqual(core.safe_int(None, 10, 5), 10)
        self.assertEqual(core.safe_int("", 10, 5), 10)
        self.assertEqual(core.safe_int(2, 10, 5), 5)
        self.assertEqual(core.safe_int(True, 10, 5), 10)
        self.assertEqual(core.safe_float("abc", 2.0), 2.0)
        self.assertAlmostEqual(core.safe_float("123.5", 0.0), 123.5)

    def test_pid_file_roundtrip_and_reuse_mismatch(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "watchdog.pid")
            core.write_pid_file(p, os.getpid())
            self.assertEqual(core.pid_file_alive(p), (True, os.getpid()))
            # 模拟 PID 被无关进程复用：同一 PID 但进程创建时间不匹配
            if os.name == "nt" and core.process_create_time(os.getpid()) is not None:
                with open(p, "w", encoding="utf-8") as f:
                    f.write(f"{os.getpid()}\n1.000\n")
                self.assertEqual(core.pid_file_alive(p), (False, 0))
            # 旧版纯 PID 文件兼容
            with open(p, "w", encoding="utf-8") as f:
                f.write(str(os.getpid()))
            self.assertEqual(core.pid_file_alive(p), (True, os.getpid()))
            with open(p, "w", encoding="utf-8") as f:
                f.write("999999\n")
            self.assertEqual(core.pid_file_alive(p), (False, 0))

    def test_scrcpy_pins_present_and_tampered_zip_rejected(self):
        import tempfile
        self.assertTrue(core.SCRCPY_SHA256.get("scrcpy-win64-v5.2.zip"))
        self.assertTrue(core.SCRCPY_SHA256.get("scrcpy-win32-v5.2.zip"))

        def fake_download(urls, dest, **kw):
            with open(dest, "wb") as f:
                f.write(b"not the official zip")
            return urls[0]

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(core, "TOOLS_DIR", tmp), \
                 mock.patch.object(core, "_download_to", side_effect=fake_download):
                with self.assertRaises(core.DownloadError) as cm:
                    core.download_scrcpy(cfg_set())
            self.assertIn("SHA256", str(cm.exception))
            self.assertFalse(os.path.exists(os.path.join(tmp, core.scrcpy_asset_name())))

    def test_clip_helper_pin_rejects_tampered_and_accepts_match(self):
        import hashlib
        import tempfile
        orig_vendor = core.VENDOR_DIR
        orig_pins = dict(core.ADB_CLIP_SHA256)

        def fake_download(urls, dest, **kw):
            with open(dest, "wb") as f:
                f.write(b"payload")
            return urls[0]

        try:
            with tempfile.TemporaryDirectory() as tmp:
                core.VENDOR_DIR = tmp
                cfg = cfg_set(tool_dir=tmp, vendor_dir=tmp)
                with mock.patch.object(core, "_download_to", side_effect=fake_download):
                    with self.assertRaises(core.DownloadError):
                        core.download_clip_helper(cfg)
                self.assertFalse(os.path.exists(os.path.join(tmp, "clip.jar")))

                good = hashlib.sha256(b"payload").hexdigest()
                core.ADB_CLIP_SHA256 = {"clip.jar": good, "clip": good}
                with mock.patch.object(core, "_download_to", side_effect=fake_download):
                    jar, script = core.download_clip_helper(cfg)
                self.assertTrue(os.path.isfile(jar) and os.path.isfile(script))
        finally:
            core.VENDOR_DIR = orig_vendor
            core.ADB_CLIP_SHA256 = orig_pins

    def test_clipboard_helper_ready_requires_both_files(self):
        import tempfile
        b = StubBackend(cfg_set())
        try:
            with tempfile.TemporaryDirectory() as tmp:
                jar = os.path.join(tmp, "clip.jar")
                scr = os.path.join(tmp, "clip")
                open(jar, "wb").close()
                open(scr, "wb").close()
                b.clip_helper, b.clip_script = jar, scr
                with mock.patch.object(b, "run", return_value=(0, "/data/local/tmp/clip.jar\n", "")):
                    self.assertFalse(b.clipboard_helper_ready("SER"))
                with mock.patch.object(b, "run",
                                       return_value=(0, "/data/local/tmp/clip.jar\n/data/local/tmp/clip\n", "")):
                    self.assertTrue(b.clipboard_helper_ready("SER"))
                with mock.patch.object(b, "run",
                                       return_value=(0, "ls: /data/local/tmp/clip: No such file or directory\n"
                                                        "/data/local/tmp/clip.jar\n", "")):
                    self.assertFalse(b.clipboard_helper_ready("SER"))
        finally:
            b.close()

    def test_enable_wireless_retries_connect_until_ready(self):
        cfg = cfg_set(wifi_port=5555)
        attempts = {"n": 0}
        b = StubBackend(cfg, [
            (lambda a: "wlan0" in a, (0, "    inet 192.168.1.23/24 scope global wlan0", "")),
            (lambda a: "tcpip" in a, (0, "restarting in TCP mode port: 5555", "")),
        ])

        def run_with_retry(args, timeout=30, quiet=False):
            b.calls.append(list(args))
            if "connect" in args:
                attempts["n"] += 1
                if attempts["n"] < 3:
                    return 0, "failed to connect to '192.168.1.23:5555'", ""
                return 0, "connected to 192.168.1.23:5555", ""
            for match, resp in b.responses:
                if match(args):
                    return resp
            return 0, "", ""

        b.run = run_with_retry
        with mock.patch.object(core, "save_config"), mock.patch.object(bk.time, "sleep"):
            ok, ip = b.enable_wireless("R58M12345AB")
        b.close()
        self.assertTrue(ok)
        self.assertEqual(attempts["n"], 3)
        self.assertEqual(cfg["last_wifi_addr"], "192.168.1.23:5555")


class V214FeatureTests(unittest.TestCase):
    def test_log_rotation(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "app.log")
            for i in range(12):
                core.append_log_line(p, f"line-{i}-" + "x" * 20, max_bytes=40, backups=2)
            self.assertTrue(os.path.isfile(p + ".1"))
            self.assertTrue(os.path.isfile(p + ".2"))
            # 主文件不会随写入次数线性增长（超过阈值后即轮转，仅保留最近几行）
            self.assertLess(os.path.getsize(p), 90)
            with open(p, encoding="utf-8") as f:
                self.assertIn("line-11", f.read())

    def test_config_export_import_roundtrip(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "cfg.json")
            cfg = cfg_set(serial="192.168.1.7:5555", wifi_port=5556)
            cfg["_internal"] = 123
            core.export_config(cfg, p)
            with open(p, encoding="utf-8") as f:
                raw = json.load(f)
            self.assertNotIn("_internal", raw)
            self.assertEqual(raw["wifi_port"], 5556)

            with open(p, "w", encoding="utf-8") as f:
                json.dump({"serial": "192.168.1.9:5555", "max_fps": 60, "_x": 1}, f)
            merged = core.import_config(p)
            self.assertEqual(merged["serial"], "192.168.1.9:5555")
            self.assertEqual(merged["max_fps"], 60)
            self.assertEqual(merged["wifi_port"], 5555)       # 缺省字段用默认值补齐
            self.assertNotIn("_x", merged)
            with open(p, "w", encoding="utf-8") as f:
                f.write("[1, 2, 3]")
            with self.assertRaises(ValueError):
                core.import_config(p)

    def test_saved_devices_multi_device(self):
        cfg = cfg_set()
        cfg["last_wifi_addr"] = "192.168.1.5:5555"
        # 旧配置兼容：没有 saved_devices 时把当前记忆地址视为一台已保存设备
        self.assertEqual([d["addr"] for d in core.saved_devices(cfg)], ["192.168.1.5:5555"])
        core.remember_device(cfg, "192.168.1.6:5555", model="BON_AL00", serial="USB1")
        addrs = [d["addr"] for d in core.saved_devices(cfg)]
        self.assertEqual(addrs, ["192.168.1.5:5555", "192.168.1.6:5555"])
        core.remember_device(cfg, "192.168.1.6:5555", model="NEW_MODEL")
        self.assertEqual(len(core.saved_devices(cfg)), 2)
        self.assertEqual(core.saved_devices(cfg)[1]["model"], "NEW_MODEL")
        core.set_active_addr(cfg, "192.168.1.6:5556")
        self.assertEqual((cfg["wifi_ip"], cfg["wifi_port"], cfg["last_wifi_addr"], cfg["serial"]),
                         ("192.168.1.6", 5556, "192.168.1.6:5556", "192.168.1.6:5556"))
        core.forget_device(cfg, "192.168.1.5:5555")
        self.assertEqual([d["addr"] for d in core.saved_devices(cfg)], ["192.168.1.6:5555"])

    def test_watchdog_switches_to_other_saved_device(self):
        cfg = cfg_set(last_wifi_addr="192.168.1.50:5555", wifi_ip="192.168.1.50", wifi_port=5555)
        cfg["saved_devices"] = [
            {"addr": "192.168.1.50:5555", "model": "", "serial": ""},
            {"addr": "192.168.1.88:5555", "model": "PIXEL", "serial": ""},
        ]
        saved = []
        with mock.patch.object(wd.core, "find_adb", return_value="/fake/adb"), \
             mock.patch.object(wd.core, "save_config", side_effect=lambda c: saved.append(dict(c))), \
             mock.patch.object(wd, "is_online", side_effect=lambda adb, s: False), \
             mock.patch.object(wd, "usb_online_serial", return_value=""), \
             mock.patch.object(wd, "try_connect", side_effect=lambda adb, a, c: a == "192.168.1.88:5555"), \
             mock.patch.object(wd, "run_adb", return_value=(0, "", "")):
            ok = wd.check_once(cfg, verbose=False)
        self.assertTrue(ok)
        self.assertEqual((cfg["wifi_ip"], cfg["wifi_port"], cfg["last_wifi_addr"], cfg["serial"]),
                         ("192.168.1.88", 5555, "192.168.1.88:5555", "192.168.1.88:5555"))
        self.assertTrue(saved)

    def test_tray_module_structures(self):
        import ctypes
        import tray as tray_mod
        self.assertTrue(hasattr(tray_mod, "TrayIcon"))
        if os.name == "nt":
            self.assertGreaterEqual(ctypes.sizeof(tray_mod.NOTIFYICONDATAW), 900)
            self.assertGreaterEqual(ctypes.sizeof(tray_mod.WNDCLASSW), 48)


class BugfixRegressionTests(unittest.TestCase):
    """针对审查发现的缺陷补充的回归测试。"""

    def test_config_save_three_way_merge_keeps_watchdog_updates(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with mock.patch.object(core, "CONFIG_PATH", cfg_path):
                # 磁盘上守护已更新无线地址并写入冷却时间戳
                disk = cfg_set(serial="192.168.1.20:5555", wifi_ip="192.168.1.20",
                               last_wifi_addr="192.168.1.20:5555", max_fps=30, remote_path="/sdcard/")
                disk["_last_auto_tcpip_ts"] = 111.0
                with open(cfg_path, "w", encoding="utf-8") as f:
                    json.dump(disk, f)

                base = cfg_set(serial="192.168.1.10:5555", wifi_ip="192.168.1.10",
                               last_wifi_addr="192.168.1.10:5555", max_fps=30, remote_path="/sdcard/")
                local = dict(base)
                local["remote_path"] = "/sdcard/Download"  # 界面本地改动

                merged = core.save_config(local, base=base)
                # 本地未改动的字段保留守护写入的新值；本地改动保留本地值
                self.assertEqual(merged["last_wifi_addr"], "192.168.1.20:5555")
                self.assertEqual(merged["serial"], "192.168.1.20:5555")
                self.assertEqual(merged["remote_path"], "/sdcard/Download")
                self.assertEqual(merged["_last_auto_tcpip_ts"], 111.0)
                with open(cfg_path, encoding="utf-8") as f:
                    on_disk = json.load(f)
                self.assertEqual(on_disk["last_wifi_addr"], "192.168.1.20:5555")
                self.assertEqual(on_disk["remote_path"], "/sdcard/Download")
                self.assertEqual(on_disk["_last_auto_tcpip_ts"], 111.0)
                # 本地显式修改的字段优先于磁盘
                local2 = dict(merged)
                base2 = dict(on_disk)
                local2["max_fps"] = 60
                with open(cfg_path, "w", encoding="utf-8") as f:
                    json.dump(dict(disk, max_fps=30, _last_auto_tcpip_ts=222.0), f)
                merged2 = core.save_config(local2, base=base2)
                self.assertEqual(merged2["max_fps"], 60)
                # 无 base 保存也不应抹掉下划线运行态字段
                plain = cfg_set(serial="x")
                merged3 = core.save_config(plain)
                self.assertEqual(merged3["_last_auto_tcpip_ts"], 222.0)
                # 不应遗留临时文件
                self.assertEqual([n for n in os.listdir(tmp) if n.endswith(".tmp")], [])

    def test_saved_devices_dedupe_and_forget_last_device(self):
        cfg = cfg_set(saved_devices=[
            {"addr": "192.168.1.2:5555", "model": "M1", "serial": ""},
            {"addr": "192.168.1.2:5555", "model": "M2", "serial": ""},
        ])
        items = core.saved_devices(cfg)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["model"], "M1")

        # 旧式仅有 wifi_ip 的配置：删除唯一设备后不应被兼容回退重新生成
        legacy = cfg_set(saved_devices=[], last_wifi_addr="", wifi_ip="192.168.1.7")
        derived = [d["addr"] for d in core.saved_devices(legacy)]
        self.assertEqual(derived, ["192.168.1.7:5555"])
        core.forget_device(legacy, "192.168.1.7:5555")
        self.assertEqual(core.saved_devices(legacy), [])
        self.assertEqual(legacy["wifi_ip"], "")
        self.assertEqual(legacy["last_wifi_addr"], "")
        self.assertEqual(legacy["serial"], "")

    def test_frozen_start_watchdog_waits_for_slow_onedir_cold_start(self):
        import sys as _sys
        clock = [1000.0]
        fake_exe = r"C://Apps//PhoneRemote//PhoneRemote.exe"

        def fake_time():
            return clock[0]

        def fake_sleep(dt):
            clock[0] += dt

        def slow_status():
            ready = clock[0] >= 1004.0  # 模拟 4 秒后才写入 PID 文件（超过旧版 3 秒上限）
            return (ready, 4321 if ready else 0)

        class FakePopen:
            def __init__(self, cmd, **kw):
                pass

        with mock.patch.object(_sys, "frozen", True, create=True), \
             mock.patch.object(_sys, "executable", fake_exe), \
             mock.patch.object(core, "watchdog_status", side_effect=slow_status), \
             mock.patch.object(core.subprocess, "Popen", FakePopen), \
             mock.patch.object(core.time, "time", side_effect=fake_time), \
             mock.patch.object(core.time, "sleep", side_effect=fake_sleep):
            ok, msg = core.start_watchdog()
        self.assertTrue(ok, msg)
        self.assertGreaterEqual(clock[0], 1004.0)

    def test_tcpip_failure_does_not_consume_cooldown(self):
        cfg = cfg_set()
        cfg["_last_auto_tcpip_ts"] = 0.0
        calls = {"n": 0}

        def fake_run(adb, args, timeout=12):
            if "tcpip" in args:
                calls["n"] += 1
                return 1, "", "error: device offline"
            return 0, "", ""

        with mock.patch.object(wd, "run_adb", side_effect=fake_run), \
             mock.patch.object(core, "save_config"), \
             mock.patch.object(wd, "log"):
            ok1 = wd.try_usb_tcpip_recovery("adb.exe", "USB1", "192.168.1.5", "5555", cfg)
            ok2 = wd.try_usb_tcpip_recovery("adb.exe", "USB1", "192.168.1.5", "5555", cfg)
        self.assertFalse(ok1)
        self.assertFalse(ok2)
        self.assertEqual(calls["n"], 2)  # 失败未消耗冷却时间，第二次仍会尝试
        self.assertEqual(cfg.get("_last_auto_tcpip_ts"), 0.0)

    def test_download_clip_helper_returns_downloaded_paths_not_stale_custom(self):
        import hashlib
        import tempfile
        orig_vendor = core.VENDOR_DIR
        orig_pins = dict(core.ADB_CLIP_SHA256)
        payload = b"verified-clip-payload"
        digest = hashlib.sha256(payload).hexdigest()

        def fake_download(urls, dest, **kw):
            with open(dest, "wb") as f:
                f.write(payload)
            return urls[0]

        try:
            with tempfile.TemporaryDirectory() as tmp:
                vendor = os.path.join(tmp, "vendor")
                custom = os.path.join(tmp, "old_custom")
                os.makedirs(vendor)
                os.makedirs(custom)
                for d in (vendor, custom):
                    open(os.path.join(d, "clip.jar"), "wb").close()
                    open(os.path.join(d, "clip"), "wb").close()
                core.VENDOR_DIR = vendor
                core.ADB_CLIP_SHA256 = {"clip.jar": digest, "clip": digest}
                cfg = cfg_set(tool_dir="", vendor_dir=custom)
                with mock.patch.object(core, "_download_to", side_effect=fake_download):
                    jar, script = core.download_clip_helper(cfg)
                self.assertEqual(os.path.dirname(jar), vendor)
                self.assertEqual(os.path.dirname(script), vendor)
                with open(jar, "rb") as f:
                    self.assertEqual(f.read(), payload)
        finally:
            core.VENDOR_DIR = orig_vendor
            core.ADB_CLIP_SHA256 = orig_pins

    def test_screenshot_paths_unique_within_same_millisecond(self):
        import tempfile
        import types
        b = StubBackend(cfg_set())
        fake_proc = types.SimpleNamespace(returncode=0, stdout=b"\x89PNG\r\n\x1a\nDATA", stderr=b"")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                with mock.patch.object(core, "SHOT_DIR", tmp), \
                     mock.patch.object(core, "ensure_log_dirs"), \
                     mock.patch.object(bk.subprocess, "run", return_value=fake_proc):
                    p1 = b.capture_screenshot("SERIAL")
                    p2 = b.capture_screenshot("SERIAL")
                self.assertTrue(p1 and p2)
                self.assertNotEqual(p1, p2)
                self.assertTrue(os.path.isfile(p1) and os.path.isfile(p2))
        finally:
            b.close()


class SmoothStreamingTests(unittest.TestCase):
    """无线投屏流畅度优化：mDNS 关闭、H.265 自动回落判定。"""

    def test_adb_mdns_disabled_by_default(self):
        # core 导入时即设置 ADB_MDNS=0，由本进程传给所有 adb 子进程
        self.assertEqual(os.environ.get("ADB_MDNS"), "0")

    def test_codec_error_text_positive(self):
        samples = [
            "ERROR: Video codec 'h265' not supported by this device",
            "[server] ERROR: Could not find video encoder for HEVC",
            "WARN: h265 encoder failed to initialize",
        ]
        for s in samples:
            self.assertTrue(bk.codec_error_text(s), s)

    def test_codec_error_text_negative(self):
        samples = [
            "",
            "INFO: scrcpy 5.2 <https://github.com/Genymobile/scrcpy>",
            "Keyboard shortcut MOD+H is not supported on this device",  # 与视频编码无关
            "录屏文件已保存",
        ]
        for s in samples:
            self.assertFalse(bk.codec_error_text(s), s)

    def test_scrcpy_args_h265_passthrough(self):
        cfg = cfg_set(video_codec="h265")
        args = core.build_scrcpy_args("scrcpy", "1.2.3.4:5555", cfg)
        self.assertIn("--video-codec=h265", args)


class NetProtocolTests(unittest.TestCase):
    """RTT 测量、网卡省电解析与 tar 批量打包的离线验证。"""

    def test_parse_ping_output(self):
        # 中文 Windows 输出（注意"平均 = 4ms"中带空格）
        self.assertEqual(core.parse_ping_output(
            "最短 = 3ms，最长 = 5ms，平均 = 4ms"), 4.0)
        # 英文输出
        self.assertEqual(core.parse_ping_output(
            "Minimum = 2ms, Maximum = 9ms, Average = 6ms"), 6.0)
        self.assertEqual(core.parse_ping_output("Reply: time=13ms TTL=54"), 13.0)
        self.assertIsNone(core.parse_ping_output("Request timed out."))
        self.assertIsNone(core.parse_ping_output(""))

    def test_parse_power_mgmt_json(self):
        # JSON 数组样例
        arr = json.dumps([
            {"Name": "Wi-Fi", "AllowComputerToTurnOffDevice": True},
            {"Name": "WLAN", "AllowComputerToTurnOffDevice": False},
        ])
        self.assertEqual(bk.parse_power_mgmt_json(arr),
                         [("Wi-Fi", True), ("WLAN", False)])
        # PowerShell 单对象时不是数组
        single = json.dumps({"Name": "WLAN", "AllowComputerToTurnOffDevice": False})
        self.assertEqual(bk.parse_power_mgmt_json(single), [("WLAN", False)])
        # true/false 混合大小写字符串
        mixed = json.dumps({"Name": "Wi-Fi", "AllowComputerToTurnOffDevice": "True"})
        self.assertEqual(bk.parse_power_mgmt_json(mixed), [("Wi-Fi", True)])
        # 非法输入返回空列表
        self.assertEqual(bk.parse_power_mgmt_json("garbage"), [])
        self.assertEqual(bk.parse_power_mgmt_json(""), [])
        self.assertEqual(bk.parse_power_mgmt_json("null"), [])

    def test_build_tar_roundtrip(self):
        import tarfile
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            files = []
            for name, content in (("a.txt", "hello"), ("b 数据.bin", "world 中文")):
                p = os.path.join(tmp, name)
                with open(p, "w", encoding="utf-8") as f:
                    f.write(content)
                files.append(p)
            tar_path = bk._build_tar(files)
            try:
                with tarfile.open(tar_path) as tf:
                    extracted = {m.name: tf.extractfile(m).read() for m in tf.getmembers() if m.isfile()}
            finally:
                os.remove(tar_path)
            self.assertIn("a.txt", extracted)
            self.assertIn("b 数据.bin", extracted)
            self.assertEqual(extracted["a.txt"].decode("utf-8"), "hello")
            self.assertEqual(extracted["b 数据.bin"].decode("utf-8"), "world 中文")

    def test_push_paths_tar_batch(self):
        import tempfile
        b = StubBackend(cfg_set())
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name in ("x.txt", "y.txt"):
                p = os.path.join(tmp, name)
                with open(p, "w", encoding="utf-8") as f:
                    f.write(name)
                paths.append(p)
            tar_calls = []
            b._exec_tar_push = lambda serial, tar_path, remote_dir: (
                tar_calls.append((serial, remote_dir)) or (True, ""))
            ok = b.push_paths("SERIAL", paths, "/sdcard/Download/")
            b.close()
        self.assertTrue(ok)
        self.assertEqual(tar_calls, [("SERIAL", "/sdcard/Download/")])
        self.assertEqual([c for c in b.calls if "push" in c], [])  # 不应回退逐文件

    def test_push_paths_fallback_on_tar_failure(self):
        import tempfile
        b = StubBackend(cfg_set())
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name in ("x.txt", "y.txt"):
                p = os.path.join(tmp, name)
                with open(p, "w", encoding="utf-8") as f:
                    f.write(name)
                paths.append(p)
            b._exec_tar_push = lambda serial, tar_path, remote_dir: (False, "tar: not found")
            ok = b.push_paths("SERIAL", paths, "/sdcard/Download/")
            b.close()
        self.assertTrue(ok)
        push_calls = [c for c in b.calls if "push" in c]
        self.assertEqual(len(push_calls), 2)  # 失败回退为逐文件推送

    def test_hotspot_connect_via_gateway(self):
        cfg = cfg_set(wifi_port=5555)
        out_devices = "List of devices attached\nUSBSER\tdevice product:x model:y\n"
        b = StubBackend(cfg, [
            (lambda a: "devices" in a, out_devices),
            (lambda a: "wlan0" in a, (0, "    inet 192.168.43.5/24 brd 192.168.43.255 scope global wlan0", "")),
            (lambda a: "connect" in a and "192.168.43.5" in a[1], (0, "cannot connect to 192.168.43.5:5555", "")),
            (lambda a: "connect" in a, (0, "connected to 192.168.43.1:5555", "")),
        ])
        with mock.patch.object(core, "save_config"):
            ok, msg = b.hotspot_connect("USBSER")
        b.close()
        self.assertTrue(ok)
        self.assertIn("192.168.43.1:5555", msg)
        self.assertEqual(cfg["last_wifi_addr"], "192.168.43.1:5555")

    def test_hotspot_connect_failure_message(self):
        b = StubBackend(cfg_set(), [
            (lambda a: "connect" in a, (0, "cannot connect to 192.168.43.1:5555: Connection refused", "")),
        ])
        ok, msg = b.hotspot_connect("")
        b.close()
        self.assertFalse(ok)
        self.assertIn("失败", msg)


if __name__ == "__main__":
    unittest.main(verbosity=2)
