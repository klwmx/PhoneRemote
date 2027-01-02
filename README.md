# PhoneRemote

[![Release](https://img.shields.io/github/v/release/klwmx/PhoneRemote)](https://github.com/klwmx/PhoneRemote/releases)
[![Release Build](https://github.com/klwmx/PhoneRemote/actions/workflows/release.yml/badge.svg)](https://github.com/klwmx/PhoneRemote/actions/workflows/release.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**简体中文** ｜ [English](README_EN.md)

![界面速览：连接设备、投屏控制、文件管理、剪贴板、自动重连、设备与工具](docs/images/demo-tour.gif)

> 上图为演示数据下的 6 页界面速览动图（约 10 秒循环）。

**用 Windows 电脑远程控制 Android 手机**：实时画面、鼠标触控、键盘输入、剪贴板双向同步、文件传输、APK 安装、截图录屏、通知快照，以及断线自动重连与登录自启。全部功能都可以在图形界面中完成，无需命令行操作。

底层基于 [ADB](https://developer.android.com/tools/adb) 与 [scrcpy](https://github.com/Genymobile/scrcpy)：**免 Root、手机端无需安装 App**，适配任意可开启 USB 调试的 Android 手机（不绑定品牌或机型）。

> 当前版本：v2.1.6 · 平台：Windows 10/11 · Python 3.9+ · 许可证：MIT

---

## 功能特性

| 模块 | 能力 | 说明 |
| --- | --- | --- |
| 连接 | 无线优先、有线兜底 | 自动复用在线无线设备 → 尝试记忆地址 → 仅有 USB 时自动执行 `adb tcpip 5555` 激活无线 → 仍失败直接用 USB 控制 |
| 无线调试配对 | Android 11+ 首次免线连接 | 在手机「无线调试」中查看 IP:配对端口 与 6 位配对码，填入即可 |
| USB 激活无线 | 一键开启无线端口 | 插 USB 点击按钮即自动完成 读取 IP → tcpip 激活 → 无线连接 → 记忆地址 |
| 远程控制 | 画面 + 触控 + 键鼠 | 最大边长 / 帧率 / 码率 / 编码器可调；支持只读模式、停止控制、截屏 |
| 录屏 | 启动控制时录制 MP4 | 在「投屏控制」勾选「同时录制 MP4」后，随控制窗口自动录制到 `logs/recordings/` |
| 剪贴板 | 双向同步 | scrcpy 原生同步（手机→电脑自动；电脑→手机在控制窗口按 `Ctrl+V`）；可选 adb-clip 独立读写兜底 |
| 文件 | 推送 / 拉取 / 浏览 | 可多选推送、远程目录浏览与双击进入、拉取到本地；支持 APK 安装 |
| 多设备 | 已保存设备记忆与切换 | 成功连接过的无线设备自动记住（型号 + 地址）；连接页可一键连接或删除，当前设备不可达时守护会自动尝试其它已保存设备 |
| 桌面体验 | 系统托盘最小化 | 关闭主窗口默认收进系统托盘继续后台运行，托盘右键可退出；可在「自动重连」页关闭；首次使用提供 3 步新手引导 |
| 配置迁移 | 导出 / 导入 JSON | 「设备与工具」页一键导出 `config.json`（自动去除内部运行字段），换机或重装后导入即可恢复设置 |
| 通知 | 快照查看与保存 | 读取 `dumpsys notification`，受 Android 9+ 隐私策略限制 |
| 设备信息 | 型号、系统、分辨率、电量、IP 等 | 一键刷新；支持输入注入权限检测与环境自检、诊断报告导出 |
| 守护 | 断线自动重连 + 插线无感恢复（单一后台服务） | 一个开关控制后台守护；手机换 IP 自动读取最新地址；手机重启导致 5555 关闭时插 USB 线自动补开端口恢复（5 分钟冷却防抖） |
| 自动流畅模式 | 自适应码率 | 投屏时自动检测无线延迟，网络变差逐档降码率、恢复后升回，减少卡顿；可关闭 |
| 直连模式 | 连接手机热点 | 手机开热点、电脑接入后一键直连，数据不经路由器，独享链路延迟更低 |
| 批量传输 | 多文件 tar 单流推送 | 推送多个文件时单次连接打包传输，小文件多时明显更快，失败自动回退逐文件 |
| 网卡省电 | 检测与一键优化 | 自检报告 Wi-Fi 频段与网卡省电状态（偶发卡顿常见根因），支持管理员一键关闭 |
| 更新 | 在线更新检测（无需服务器） | 通过 GitHub 公开 Releases API 检查新版；状态栏按钮提示，启动静默检测一次，失败不打扰，点击跳转 Release 下载页 |
| 自启 | 登录 Windows 自动启动守护 | 界面勾选即可写入 / 移除当前用户启动项，无需改注册表 |
| 快捷按键 | 8 个常用手机按键 | 返回 / 主页 / 最近任务 / 亮屏息屏 / 展开通知栏 / 横竖屏切换 / 音量±，直接作用于手机 |
| 工具链 | 一键准备 scrcpy 与 adb-clip | 镜像优先、GitHub 直连兜底；scrcpy 与 adb-clip 使用内置固定 SHA256 校验，防镜像篡改；一个按钮同时备齐 |

## 界面概览

v2.1.0 改为**左侧导航栏 + 独立工作页**布局：每页只聚焦一类任务，底部只有一行状态栏；运行日志、环境自检、通知快照与使用说明都在独立窗口弹出，不再常驻挤占页面。

![连接设备界面预览](docs/images/overview-connect.png)

![投屏控制与快捷按键](docs/images/overview-control.png)

> 以上截图均为虚构示例数据，仅用于展示布局。

1. **连接设备**：设备列表、自动连接（推荐）、USB 激活无线、手动 IP / 配对弹窗、当前设备概览、截屏与复制无线地址。
2. **投屏控制**：启动 / 只读 / 停止投屏、截屏、画质三档预设与编码器、4 个常用行为开关（含 MP4 录屏），以及 8 个手机快捷按键。
3. **文件管理**：路径输入、快捷目录跳转（下载 / 图片 / 相机 / 文档 / 根目录）、文件列表（双击进入或拉取）、推送 / 拉取 / 安装 APK / 新建文件夹。
4. **剪贴板**：可直接编辑的文本框，支持「发送至手机」「读取手机剪贴板」「填入电脑剪贴板」；下方为通知快照入口。
5. **自动重连**：一个「启用断线自动重连」开关（后台服务运行，关界面也生效）、检测间隔、立即检测一次、登录自启与恢复后拉起投屏。
6. **设备与工具**：详细设备信息、控制权限检测、工具链状态与一键准备 / 更新、环境自检、诊断报告导出与日志入口。

## 下载与安装

### 方式 A：直接下载 exe（推荐，无需安装 Python）

打开仓库的 [Releases 页面](https://github.com/klwmx/PhoneRemote/releases/latest)，按喜好二选一：

- **zip 绿色版（推荐日常用，启动快，约 1~2 秒出窗口）**：下载 `PhoneRemote-2.1.6-windows-x64-portable.zip`，右键「全部解压缩」后进入 `PhoneRemote` 文件夹，双击 `PhoneRemote.exe`。
- **单文件 exe 版（免解压）**：下载 `PhoneRemote-2.1.6-windows-x64.exe`，放到任意固定目录双击即可。单文件版每次启动会先自解压运行时到临时目录，首次或杀毒扫描时可能需要等待 8~15 秒才会出现窗口，属正常现象。
2. 首次使用：进入左侧 **设备与工具** 页，点 **一键准备 / 更新工具链**，程序会自动下载 scrcpy / adb（到 exe 同级的 `tools/`）和剪贴板助手（到 `vendor/`）并校验哈希。
3. 配置、日志、截图等都会保存在 **exe 所在目录**（`config.json`、`logs/`、`tools/`、`vendor/`）；后台守护与登录自启直接复用 `PhoneRemote.exe --watchdog`，不依赖本机 Python。
4. 如果 Windows SmartScreen 提示「未知发布者」（开源个人项目未购买代码签名证书的常见提示），点「更多信息」→「仍要运行」即可；也可核对 Releases 页面提供的 SHA256。

### 方式 B：从源码运行（适合二次开发）

需要本机安装 Python 3.9+（含 tkinter）：

```bash
git clone https://github.com/klwmx/PhoneRemote.git
cd PhoneRemote
python phone_remote.py          # 或双击 start_phone_remote.bat
```

首次进入 **设备与工具** 页点 **一键准备 / 更新工具链** 下载 scrcpy 与剪贴板助手。

### 自行打包 exe

```bash
pip install pyinstaller
python scripts/build_exe.py --all
# 单文件 exe 位于 dist/PhoneRemote.exe，便携 zip 位于 dist/PhoneRemote-portable.zip
```

### 云端自动发版（维护者）

仓库内置 GitHub Actions（`.github/workflows/release.yml`）：推送形如 `v2.1.2` 的标签后，GitHub 云端 Windows 会自动运行离线测试、打包上述两种安装包、计算 SHA256 并发布对应 Release；在 Actions 页面手动运行工作流则只做测试与打包验证、不创建 Release。软件内的「检查更新」按钮会自动检测到新发布的 Release。

---

## 快速开始

### 1. 准备

- Windows 10 / 11（64 位）
- Python 3.9+（官网安装包默认包含 tkinter，本项目仅使用标准库，无第三方依赖）
- 手机端一次性设置（见下文）
- scrcpy / adb：首次进入「设备与工具」页点击 **一键准备 / 更新工具链**（下载到 `tools/` 与 `vendor/`），或自行安装并加入 `PATH`

### 2. 手机端一次性设置

1. 打开开发者选项：设置 → 关于手机 → 连续点击「版本号」7 次（不同品牌可能是「HarmonyOS 版本」「MIUI 版本」等）。
2. 在「开发者选项」中开启：
   - **USB 调试**
   - **USB 调试（安全设置）**：华为 / 荣耀等机型用于允许模拟点击与输入，不开则键鼠 / 触控无法控制，开启后需重启手机
   - **无线调试**：Android 11 及以上提供，用于免线配对；部分 HarmonyOS 4 机型没有此开关，可直接用 USB 激活无线
3. 用 USB 数据线连接电脑，手机通知栏选择「传输文件」，在弹窗中勾选「始终允许使用这台计算机进行调试」→ 允许。

### 3. 启动

双击 `start_phone_remote.bat`（或中文名 `启动PhoneRemote.bat`）。

- 若系统找不到 Python：将 `python.exe` 的完整路径写入程序目录下的 `python_path.txt`，或把便携版 Python 放到 `python\` 子目录（保持 `python\python.exe`）；启动器也支持 `py -3` 与 PATH 中的 `python`。
- 仓库不包含 scrcpy 二进制（遵循上游分发方式，减小仓库体积），由程序内一键下载。
- 若你把源码 clone 在另一个开发目录、日常却在固定运行目录使用，可执行 `python scripts/sync_to_dir.py <运行目录> --dry-run` 预览后再去掉 `--dry-run` 同步：它只覆盖白名单源码与启动脚本，不会改动运行目录的 `config.json`、日志、工具链或 exe。

### 4. 连接并控制

- 在「连接设备」页点 **自动连接（推荐）**；或插 USB 线点 **USB 激活无线**，成功后即可拔线。
- 切到左侧 **投屏控制** 页点 **启动投屏控制**，在 scrcpy 控制窗口中用键鼠操作手机；也可直接用页面上的快捷按键。

## 无线连接策略与稳定性建议

| 场景 | 做法 |
| --- | --- |
| Android 11+ 且手机有「无线调试」 | 主界面填写配对地址、配对码与连接端口 → **配对并连接** |
| Android 11 以下 / 无「无线调试」开关的机型 | 插 USB → **USB 激活无线**（内部执行 `adb tcpip 5555` + `adb connect`） |
| 手机重启 / 切换 Wi-Fi 后 | 手机重启后 5555 端口会关闭；若已开启后台守护，只需插一下 USB 线，守护会自动补开 tcpip 并无线重连（默认 5 分钟冷却防抖），也可手动点 **USB 激活无线** |
| 无线频繁掉线 / IP 常变 | 首选在路由器为手机绑定「静态 DHCP / 地址保留」固定 IP（手机端同时关闭该 Wi-Fi 的「随机 MAC」，否则绑定可能失效）；关闭路由器 AP 隔离；关闭手机省电限制；或改用 USB |

> 省电防窥小技巧：在「投屏控制」页勾选「投屏时关闭手机屏幕」再启动投屏，电脑可操作手机而手机屏幕保持熄灭（scrcpy `--turn-screen-off`）。

## 后台守护与登录自启

- **统一后台守护**：「自动重连」页只有一个主开关控制独立后台守护进程，关闭主界面（最小化到托盘）后仍生效，不再区分界面内与后台两套重连。
- **智能换 IP 重连**：守护先试记忆无线地址；失败时依次尝试其它已保存设备，仍无果且检测到手机通过 USB 在线时，会自动读取手机当前 WLAN IP 重连，并把新地址写回配置。
- **插线无感恢复**：手机重启导致 5555 端口关闭时，插上 USB 线守护会自动补执行 `adb tcpip` 并重连无线（默认 5 分钟冷却防抖）。
- **登录自启**：勾选「登录 Windows 时自动启动后台守护」即可写入当前用户启动项 `PhoneRemoteWatchdog.bat`，取消勾选即移除。
- 命令行等价入口（脚本或排错用）：

```bat
python watchdog.py --start    :: 启动后台守护
python watchdog.py --status   :: 查看状态
python watchdog.py --once     :: 单次检测并重连
python watchdog.py --stop     :: 停止后台守护
```

## 功能边界

| 类别 | 项目 | 说明 |
| --- | --- | --- |
| 稳定实现 | 画面、键鼠触控、剪贴板、文件、截图、录屏 | 基于 ADB + scrcpy 的通用能力 |
| 有条件实现 | 无线直连 | 首次通常需要一次 USB 授权或 Android 11+ 配对；需同网段且关闭 AP 隔离 |
| 关键前提 | 触控 / 键鼠注入 | 需开启「USB 调试（安全设置）」（部分机型叫法不同）并重启，否则报 `INJECT_EVENTS` |
| 可选组件 | 剪贴板独立读写、通知快照 | 依赖 adb-clip 且需手机亮屏解锁；通知正文受 Android 9+ 限制可能缺失 |
| 系统限制 | 银行 / 支付 / DRM 应用黑屏、锁屏输入受限 | 系统级保护，无合法绕过方式 |
| 非目标 | 手机控制电脑 | 不在本项目范围内 |

## 常用快捷键（scrcpy 控制窗口）

| 操作 | 快捷键 |
| --- | --- |
| 返回 | 鼠标右键 |
| 主页 | 鼠标中键 |
| 上下滑动 | 滚轮 |
| 复制 / 剪切 / 粘贴 | `Ctrl+C` / `Ctrl+X` / `Ctrl+V` |
| 全屏 | `Alt+F` |
| 以按键事件粘贴电脑剪贴板 | `Ctrl+Shift+V` |

更多快捷键见 scrcpy 官方文档。

## 目录结构

```text
PhoneRemote/
├─ phone_remote.py          主程序（Tkinter 左侧导航 GUI 与交互逻辑）
├─ backend.py               ADB 后端（连接、scrcpy、剪贴板、文件、快捷按键、诊断）
├─ core.py                  配置、工具链定位与下载、自启、守护控制、Win32 剪贴板
├─ watchdog.py              后台无线守护（命令行 + 被界面调用）
├─ tray.py                  Windows 系统托盘图标（纯 ctypes，无第三方依赖）
├─ scripts/                 一键打包脚本 build_exe.py 与白名单源码同步 sync_to_dir.py
├─ start_phone_remote.bat   主启动器（ASCII 文件名）
├─ 启动PhoneRemote.bat      同一启动器的中文别名
├─ watchdog_start.bat       后台守护启动（命令行备用）
├─ watchdog_stop.bat        后台守护停止（命令行备用）
├─ config.example.json      配置示例（首次运行自动生成 config.json）
├─ tests/test_offline.py    离线单元测试（不依赖真机）
├─ docs/使用说明.md          详细使用手册
├─ docs/images/             README 演示动图、界面截图与 Social 预览图
├─ README_EN.md             英文说明（English README）
├─ config.json              运行时生成，已被 .gitignore 忽略
├─ python_path.txt          可选，指定 python.exe 路径，已被忽略
├─ logs/                    日志、截图、录屏、通知快照，已被忽略
├─ tools/                   scrcpy / adb 下载目录，已被忽略
└─ vendor/                  adb-clip 下载目录，已被忽略
```

## 配置说明

`config.json` 首次运行自动生成，与 `config.example.json` 字段一致；界面中的修改会立即保存。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `wifi_ip` / `wifi_port` | 空 / `5555` | 最近使用的无线地址 |
| `last_wifi_addr` | 空 | 记忆的 `IP:端口`，自动重连与「直连记忆」使用 |
| `serial` | 空 | 上次选中的设备序列号或无线地址 |
| `max_size` / `max_fps` / `video_bit_rate` / `video_codec` | `1080` / `30` / `4M` / `auto` | 画面参数（界面用三档画质预设修改） |
| `no_audio` / `turn_screen_off` / `show_touches` / `legacy_paste` | 按界面默认 | scrcpy 行为开关（`legacy_paste` 在 config.json 中修改） |
| `clipboard_autosync` | `true` | scrcpy 剪贴板自动同步 |
| `record_on_start` | `false` | 启动控制时同时录制 MP4 |
| `watchdog_enabled` / `watchdog_interval` | `true` / `10` | 自动重连开关与间隔（秒，最小 5） |
| `auto_tcpip_cooldown` | `300` | 无线断开后经 USB 自动开启 5555 的冷却秒数（防抖） |
| `auto_relaunch_scrcpy` | `false` | 无线恢复后自动拉起控制窗口 |
| `saved_devices` | `[]` | 多设备记忆列表：`[{"addr": "IP:端口", "model": "...", "serial": "..."}]` |
| `minimize_to_tray` / `onboarding_done` | `true` / `false` | 关闭主窗口是否最小化到托盘；是否已看过首次运行引导 |
| `push_target` / `remote_path` / `last_local_dir` | `/sdcard/Download/` 等 | 文件推送目标、远程浏览路径、本地默认目录 |
| `adb_override` / `tool_dir` / `vendor_dir` | 空 | 高级：自定义 adb、工具或助手目录 |

## 常见问题

| 现象 | 处理 |
| --- | --- |
| `adb devices` 显示 `unauthorized` | 在手机弹窗勾选「始终允许」并点允许；未弹出时重新插拔数据线 |
| `INJECT_EVENTS` / `SecurityException` | 开启「USB 调试（安全设置）」并重启手机 |
| 连上了但黑屏 | 降低最大边长、切换 `h264` 编码器，确认手机已解锁且未被省电策略限制 |
| 电脑 → 手机粘贴无效 | 在控制窗口按 `Ctrl+V`；或在「剪贴板」页输入文字点「发送至手机」 |
| 中文粘贴乱码 | 在 `config.json` 将 `legacy_paste` 设为 `true`，或改用「剪贴板」页文本发送 |
| 手机找不到「无线调试」 | 属正常现象（部分 HarmonyOS 4 机型没有），请使用「USB 激活无线」 |
| 无线连不上 | 确认同一 Wi-Fi、关闭 AP 隔离；USB 激活一次；重启手机后需重新激活 |
| 双击 BAT 闪退或找不到 Python | 安装 python.org 的 Python 3.9+（勾选 Add to PATH），或写 `python_path.txt` |
| 一键准备工具链失败 | 检查网络；程序会按多个镜像 + GitHub 直连依次重试；也可手动下载 scrcpy 压缩包解压到 `tools/` |
| 剪贴板独立读写失败 | 需亮屏解锁并部署 adb-clip；优先用 scrcpy 原生同步 |

## 开发与测试

```bat
python -m py_compile core.py watchdog.py phone_remote.py
python tests\test_offline.py
```

离线测试（共 39 项）通过桩后端覆盖 scrcpy 参数组装、设备解析、无线激活 / 配对、远程目录解析、设备信息采集、自动 tcpip 恢复、在线更新检测、PID 身份校验、固定 SHA256 校验、多设备记忆与守护切换、日志轮转、配置导出 / 导入、白名单同步脚本等逻辑，不依赖真实手机；真机验证需连接一台已授权调试的 Android 手机。

## 隐私与合规

- 本工具仅在电脑与本机 USB / 局域网连接的手机之间通过 ADB 通信，不上传任何数据、不依赖云端服务。
- 请仅用于**你本人拥有或已获明确授权**的设备；遵守当地法律法规与设备使用条款。
- 银行、支付、DRM 等应用的截屏 / 输入限制属于系统保护，本项目不提供任何绕过手段。

## 致谢

- [scrcpy](https://github.com/Genymobile/scrcpy)（Apache-2.0）：画面传输与键鼠触控注入
- [adb-clip](https://github.com/polygraphene/adb-clip)（可选组件）：手机剪贴板独立读写
- [Android platform-tools](https://developer.android.com/tools/releases/platform-tools)：adb

本项目仅分发自身源代码；上述第三方工具由程序运行时按用户操作从官方发布页下载，其许可证与版权归各自作者所有。

## License

[MIT](LICENSE) © 2026 klwmx

---

## English Overview

**PhoneRemote** is a Windows desktop GUI for controlling Android phones over ADB + scrcpy. It supports wireless-first connections (USB activation or Android 11+ wireless debugging pairing) with USB fallback, live screen with mouse and keyboard control, bidirectional clipboard sync, file transfer and APK installs, screenshots and MP4 recording, notification snapshots, device diagnostics, multi-device memory, automatic reconnection daemon (with USB plug-in tcpip recovery), tray minimization, config export/import, and Windows logon autostart. No root and no phone-side app installation required. All features are available from the Tkinter GUI; only the Python standard library is needed. The scrcpy/adb toolchain can be downloaded and pinned-SHA-256 verified from within the app. Requires Windows 10/11 and Python 3.9+.

See **[README_EN.md](README_EN.md)** for the full English documentation.
