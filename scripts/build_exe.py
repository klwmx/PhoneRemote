# -*- coding: utf-8 -*-
"""一键构建 PhoneRemote Windows 单文件 exe（无需用户安装 Python）。

用法：
    python scripts/build_exe.py

产物：
    dist/PhoneRemote.exe

构建要求：Python 3.9+（含 tkinter），已安装 pyinstaller（pip install pyinstaller）。
"""
from __future__ import annotations

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main() -> int:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("未找到 PyInstaller，请先运行：pip install pyinstaller", file=sys.stderr)
        return 1

    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name", "PhoneRemote",
        "--distpath", os.path.join(ROOT, "dist"),
        "--workpath", os.path.join(ROOT, "build"),
        "--specpath", os.path.join(ROOT, "build"),
        "--paths", ROOT,
        os.path.join(ROOT, "phone_remote.py"),
    ]
    print("执行打包：", " ".join(args), flush=True)
    p = subprocess.run(args, cwd=ROOT)
    if p.returncode != 0:
        return p.returncode
    out = os.path.join(ROOT, "dist", "PhoneRemote.exe")
    size = os.path.getsize(out)
    print(f"打包完成：{out}（{size / 1024 / 1024:.2f} MB）")
    print("提示：将 PhoneRemote.exe 放到任意目录双击运行；首次使用在「设备与工具」页点「一键准备 / 更新工具链」即可。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
