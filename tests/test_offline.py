# -*- coding: utf-8 -*-
"""PhoneRemote 离线测试（不依赖真实手机）。

运行：python tests\\test_offline.py
覆盖：scrcpy 参数组装、设备解析、无线激活/配对、远程目录解析、设备信息采集、工具命名等。
"""

from __future__ import annotations

import os
import queue
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import core  # noqa: E402
import phone_remote as pr  # noqa: E402


class StubBackend(pr.AdbBackend):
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
        self.assertTrue(pr.AdbBackend._connect_ok("connected to 192.168.1.5:5555"))
        self.assertFalse(pr.AdbBackend._connect_ok("cannot connect to 192.168.1.5:5555: Connection refused"))
        self.assertFalse(pr.AdbBackend._connect_ok("failed to connect to '192.168.1.5:5555'"))


class BackendStubTests(unittest.TestCase):
    def test_list_devices(self):
        out = (
            "List of devices attached\n"
            "R58M12345AB\tdevice product:a52x model:Galaxy_A52 device:a52x transport_id:1\n"
            "192.168.1.20:5555\tdevice product:demo model:Pixel_7 device:demo transport_id:2\n"
            "2LP9K00000000001\tunauthorized usb:1-1 transport_id:3\n"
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
            with mock.patch.object(pr.time, "sleep"):
                ok, ip = b.enable_wireless("R58M12345AB")
        b.close()
        self.assertTrue(ok)
        self.assertEqual(ip, "192.168.1.23")
        self.assertEqual(cfg["last_wifi_addr"], "192.168.1.23:5555")
        self.assertEqual(cfg["serial"], "192.168.1.23:5555")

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
