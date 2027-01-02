# PhoneRemote

[![Release](https://img.shields.io/github/v/release/klwmx/PhoneRemote)](https://github.com/klwmx/PhoneRemote/releases)
[![Release Build](https://github.com/klwmx/PhoneRemote/actions/workflows/release.yml/badge.svg)](https://github.com/klwmx/PhoneRemote/actions/workflows/release.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

[简体中文](README.md) ｜ **English**

![UI tour: connect, control, files, clipboard, auto-reconnect, tools](docs/images/demo-tour.gif)

> A ~10-second looped tour of the six pages, captured with fictional demo data.

**Control your Android phone from a Windows PC over Wi-Fi or USB**: live screen, keyboard & mouse input, bidirectional clipboard sync, file transfer, APK install, screenshots & MP4 recording, notification snapshots, automatic reconnection daemon, and Windows logon autostart. Everything is available from a Tkinter GUI — no command line needed.

Built on [ADB](https://developer.android.com/tools/adb) and [scrcpy](https://github.com/Genymobile/scrcpy): **no root, no phone-side app required**, works with any Android phone that supports USB debugging (verified on Huawei HarmonyOS 4.0).

> Current version: v2.1.6 · Platform: Windows 10/11 · Python 3.9+ · License: MIT

---

## Features

| Module | Capability | Details |
| --- | --- | --- |
| Connection | Wireless first, USB fallback | Reuses online wireless devices → tries remembered address → activates `adb tcpip 5555` over USB → falls back to USB control |
| Wireless pairing | Android 11+ pairing without cable | Enter the IP:pairing-port and 6-digit code shown in "Wireless debugging"; or skip it on phones without that menu and use USB activation |
| Remote control | Screen + touch + keyboard/mouse | Adjustable max size / FPS / bitrate / codec; read-only mode; stop control; screenshots |
| Recording | Record MP4 while mirroring | Tick "同时录制 MP4" to record to `logs/recordings/` |
| Clipboard | Bidirectional sync | scrcpy native sync (phone→PC automatic; PC→phone with `Ctrl+V` in the control window) or adb-clip helper for standalone read/write |
| Files | Push / pull / browse | Multi-select upload, remote directory browsing, pull to local; APK installation |
| Multi-device | Saved devices & switching | Each wireless device you connect is remembered (model + address). Connect or remove saved devices from the Connect page; the daemon tries other saved devices when the current one is unreachable |
| Desktop UX | Minimize to system tray | Closing the main window hides it to the tray so the background daemon keeps running; right-click the tray icon to exit. Toggle in the Auto-reconnect page; a 3-step onboarding guide appears on first run |
| Config portability | Export / import JSON | One-click export of `config.json` (internal runtime fields stripped) and import on another machine |
| Notifications | Snapshot viewer | Reads `dumpsys notification`; body text may be hidden by Android 9+ privacy policy |
| Device info | Model, OS, resolution, battery, IP, etc. | Refresh on demand; input-injection permission check; diagnostics & self-check report export |
| Daemon | Auto-reconnect + plug-in recovery | Single background service: detects IP changes via USB, auto-runs `adb tcpip` when the phone rebooted (5-minute cooldown), optional auto-relaunch of the mirror window |
| Adaptive bitrate | Auto smooth mode | Measures wireless latency during mirroring and steps bitrate down/up automatically to reduce stutter; can be disabled |
| Direct link | Connect via phone hotspot | One-click connection through the phone's hotspot, bypassing the router for lower latency |
| Batch transfer | tar single-stream push | Multiple files are pushed over a single packed tar stream — much faster for many small files, with automatic per-file fallback |
| NIC power saving | Detection & one-click fix | Self-check reports Wi-Fi band and adapter power management (a common cause of stutter spikes), with an elevated one-click fix |
| Updates | Online update check (no server) | Uses the public GitHub Releases API; status-bar button turns into "New version · Download"; silent check on startup, never auto-overwrites files |
| Autostart | Logon autostart | Writes/removes the current-user Startup item (no registry edits) |
| Quick keys | 8 common phone actions | Back / Home / Recents / Power / Notification shade / Rotate / Volume ± via ADB |
| Toolchain | One-click scrcpy + adb-clip | Mirror-first download with GitHub fallback; **pinned SHA-256 verification** against built-in official hashes |

## Screenshots

![Connect page](docs/images/overview-connect.png)

![Control page](docs/images/overview-control.png)

> Screenshots use fictional demo data.

## Download & Install

### Option A: Download the executable (recommended, no Python required)

Open the [Releases page](https://github.com/klwmx/PhoneRemote/releases/latest) and choose:

- **Portable zip (recommended, starts in ~1–2 s)**: download `PhoneRemote-2.1.6-windows-x64-portable.zip`, extract it, then run `PhoneRemote.exe` inside the `PhoneRemote` folder.
- **Single-file exe (no extraction)**: download `PhoneRemote-2.1.6-windows-x64.exe` and run it anywhere. A single-file build self-extracts its runtime on every launch, so the first window may take 8–15 seconds while antivirus scans it — that is expected.

1. On first use, open **设备与工具 (Devices & Tools)** and click **一键准备 / 更新工具链 (Prepare / Update toolchain)**. scrcpy/adb are downloaded to `tools/` and the clipboard helper to `vendor/`, with SHA-256 verification.
2. Configuration, logs, screenshots, tools and vendor files are stored **next to the exe** (`config.json`, `logs/`, `tools/`, `vendor/`). The daemon and logon autostart reuse `PhoneRemote.exe --watchdog`, so no local Python is needed.
3. If Windows SmartScreen warns "unknown publisher" (normal for an unsigned open-source project), choose **More info → Run anyway**, and optionally verify the SHA-256 listed on the Release page.

### Option B: Run from source (for development)

Requires Python 3.9+ with tkinter:

```bash
git clone https://github.com/klwmx/PhoneRemote.git
cd PhoneRemote
python phone_remote.py          # or double-click start_phone_remote.bat
```

Then click **一键准备 / 更新工具链** on the Devices & Tools page.

### Build the exe yourself

```bash
pip install pyinstaller
python scripts/build_exe.py --all
# Single-file exe: dist/PhoneRemote.exe
# Portable zip:   dist/PhoneRemote-portable.zip
```

### Automated releases (maintainers)

`.github/workflows/release.yml` runs on every `v*` tag: it executes the offline test suite, builds both artifacts, computes SHA-256 values and publishes a GitHub Release with generated notes. Manually triggering the workflow only tests and builds without creating a Release.

---

## Quick Start

### 1. Requirements

- Windows 10 / 11 (64-bit)
- Python 3.9+ (standard library only — no third-party dependencies) for the source edition
- scrcpy / adb: prepared via **Prepare / Update toolchain** in the app (or install manually and add to `PATH`)

### 2. One-time phone setup

1. Enable Developer options: Settings → About phone → tap "Build number / Version" 7 times.
2. In Developer options enable:
   - **USB debugging**
   - **USB debugging (Security settings)**: required on Huawei / Honor to allow simulated taps and key input; reboot after enabling
   - **Wireless debugging** (Android 11+, optional): some HarmonyOS 4 phones do not expose this toggle — just use **Activate wireless over USB** instead
3. Connect the phone via USB, select "File transfer" in the notification, then allow the debugging prompt (tick "Always allow").

### 3. Connect and control

- On the **连接设备 (Connect)** page click **自动连接 (Auto connect)**; or plug USB once and click **USB 激活无线 (Activate wireless over USB)**, then unplug.
- On the **投屏控制 (Control)** page click **启动投屏控制 (Start mirroring)** to open the scrcpy window with mouse/keyboard control; or use the on-page quick keys.

## Wireless Connection Strategy & Stability Tips

| Scenario | What to do |
| --- | --- |
| Android 11+ with "Wireless debugging" | Use the Pair dialog (IP : pairing port + code) to pair and connect without a cable |
| No "Wireless debugging" toggle (some HarmonyOS 4 phones) | Plug USB → **USB 激活无线** (`adb tcpip 5555` + `adb connect`) |
| After phone reboot / Wi-Fi switch | Port 5555 is closed by the system. With the daemon enabled, just **plug in USB once** — the daemon automatically re-enables tcpip and reconnects (default 5-minute cooldown); or click **USB 激活无线** manually |
| Frequent drops / changing IP | Reserve a static DHCP lease for the phone in your router (and disable randomized MAC for that network), disable AP isolation, relax battery optimization — or use USB |

> Power/Privateness tip: tick "投屏时关闭手机屏幕" on the Control page before starting mirroring to keep the phone display off while controlling it (`--turn-screen-off`).

## Background Daemon & Autostart

- **Single daemon**: one switch on the **自动重连 (Auto-reconnect)** page controls an independent background process that keeps working after the main window is closed/minimized to tray.
- **Smart reconnect**: tries the remembered address, then other saved devices, then reads the current WLAN IP over USB if plugged in, and writes the new address back to `config.json`.
- **Plug-in recovery**: when the phone rebooted and port 5555 is closed, the daemon runs `adb tcpip 5555` over USB automatically and reconnects.
- **Logon autostart**: tick "登录 Windows 时自动启动后台守护" to write `PhoneRemoteWatchdog.bat` into the current user's Startup folder; unticking removes it.
- CLI equivalents:

```bat
python watchdog.py --start    :: start background daemon
python watchdog.py --status   :: show status
python watchdog.py --once     :: check and reconnect once
python watchdog.py --stop     :: stop daemon
```

## Multi-device, Tray & Config Migration

- **Saved devices**: wireless devices you connect successfully are stored in `saved_devices` with model and address. Manage them on the Connect page ("已保存设备"): connect to another device or remove stale entries; delete an active one to forget it.
- **Tray**: closing the main window minimizes to the system tray by default (`minimize_to_tray: true`); double-click/left-click the tray icon to restore, right-click for **Show / Exit**. Disable it in the Auto-reconnect page if you prefer closing to exit.
- **Config export/import**: on **设备与工具 (Devices & Tools)** use **导出配置 / 导入配置** to back up or migrate `config.json`.

## Feature Boundaries

| Category | Item | Notes |
| --- | --- | --- |
| Solid support | Screen, input, clipboard, files, screenshots, recording | Standard ADB + scrcpy capabilities |
| Conditional | Wireless connection | First-time setup usually needs one USB authorization or Android 11+ pairing; same subnet & no AP isolation required |
| Prerequisite | Tap / key injection | Requires "USB debugging (Security settings)" on Huawei/Honor and a reboot, otherwise `INJECT_EVENTS` |
| Optional components | Standalone clipboard helper, notification snapshots | adb-clip requires an unlocked screen; notification bodies may be redacted on Android 9+ |
| System limits | Banking / payment / DRM apps, lock-screen input | OS-level protection; no bypass is provided |
| Out of scope | Phone controlling PC | Not part of this project |

## Shortcuts (scrcpy control window)

| Action | Shortcut |
| --- | --- |
| Back | Right mouse button |
| Home | Middle mouse button |
| Scroll | Mouse wheel |
| Copy / Cut / Paste | `Ctrl+C` / `Ctrl+X` / `Ctrl+V` |
| Fullscreen | `Alt+F` |
| Paste PC clipboard as key events | `Ctrl+Shift+V` |

## Configuration (`config.json`)

Created automatically on first run. See `config.example.json`; UI changes are saved immediately.

| Key | Default | Description |
| --- | --- | --- |
| `wifi_ip` / `wifi_port` | empty / `5555` | Last used wireless endpoint |
| `last_wifi_addr` | empty | Remembered `IP:port` for reconnect and direct connect |
| `serial` | empty | Last selected device serial or wireless address |
| `max_size` / `max_fps` / `video_bit_rate` / `video_codec` | `1080` / `30` / `4M` / `auto` | Video parameters (edited via presets in the UI) |
| `no_audio` / `turn_screen_off` / `show_touches` / `legacy_paste` | see example | scrcpy behavior switches |
| `clipboard_autosync` | `true` | scrcpy clipboard auto-sync |
| `record_on_start` | `false` | Record MP4 when starting mirroring |
| `watchdog_enabled` / `watchdog_interval` | `true` / `10` | Auto-reconnect switch and interval (seconds, min 5) |
| `auto_tcpip_cooldown` | `300` | Cooldown (seconds) for automatic `adb tcpip` via USB |
| `auto_relaunch_scrcpy` | `false` | Reopen mirror window after reconnection |
| `saved_devices` | `[]` | Remembered devices: `[{"addr": "IP:port", "model": "...", "serial": "..."}]` |
| `minimize_to_tray` / `onboarding_done` | `true` / `false` | Minimize to tray on close; onboarding shown |
| `push_target` / `remote_path` / `last_local_dir` | `/sdcard/Download/` etc. | File transfer and browsing paths |
| `adb_override` / `tool_dir` / `vendor_dir` | empty | Advanced overrides |

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `unauthorized` in `adb devices` | Accept the USB debugging prompt on the phone with "Always allow"; replug if no prompt appears |
| `INJECT_EVENTS` / `SecurityException` | Enable "USB debugging (Security settings)" and reboot the phone |
| Connected but black screen | Lower max size, switch codec to `h264`, ensure the phone is unlocked and not restricted by battery saver |
| PC → phone paste does nothing | Press `Ctrl+V` in the scrcpy window, or use the Clipboard page's "Send to phone" |
| Garbled Chinese paste | Set `legacy_paste` to `true` in `config.json`, or use the Clipboard page |
| No "Wireless debugging" menu | Normal on some HarmonyOS 4 phones — use "USB activate wireless" instead |
| Wireless won't connect | Same Wi-Fi network, AP isolation off; re-activate over USB; after a reboot either plug USB once (auto-recovery) or click "USB activate wireless" |
| BAT exits immediately / Python not found | Install Python 3.9+ from python.org (Add to PATH) or write the full path into `python_path.txt` |
| Toolchain download fails | Check network; the app retries multiple mirrors then GitHub; you can also download scrcpy manually into `tools/` |
| Clipboard helper fails | Requires unlocked screen and deployed adb-clip; prefer scrcpy native sync |

## Development & Testing

```bat
python -m py_compile core.py backend.py watchdog.py phone_remote.py tray.py
python tests\test_offline.py
```

The 39 offline tests use stub backends and cover scrcpy argument building, device parsing, wireless activation/pairing, remote directory parsing, device info collection, automatic tcpip recovery, update checking, PID identity validation, pinned SHA-256 checks, multi-device memory and daemon switching, log rotation, config export/import, whitelist source syncing and tray structure — no real phone required. Real-device validation needs one authorized Android phone.

## Privacy & Compliance

- All communication happens directly between your PC and your own USB / LAN phone over ADB. Nothing is uploaded; no cloud service is involved.
- Use it only on devices you own or are explicitly authorized to control, and follow local laws and terms of service.
- Screenshot / input restrictions on banking, payment and DRM apps are OS security features and are not bypassed by this project.

## Credits

- [scrcpy](https://github.com/Genymobile/scrcpy) (Apache-2.0): screen streaming and input injection
- [adb-clip](https://github.com/polygraphene/adb-clip) (optional): standalone phone clipboard read/write
- [Android platform-tools](https://developer.android.com/tools/releases/platform-tools): adb

Only this project's own source code is distributed here. Third-party tools are downloaded from their official releases when the user chooses to, under their respective licenses.

## License

[MIT](LICENSE) © 2026 klwmx
