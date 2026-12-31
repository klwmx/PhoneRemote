# -*- coding: utf-8 -*-
"""一键构建 PhoneRemote Windows 安装包（无需用户安装 Python）。

用法：
    python scripts/build_exe.py          # 只生成单文件 exe：dist/PhoneRemote.exe
    python scripts/build_exe.py --all    # 同时生成单文件 exe 与 zip 绿色版 dist/PhoneRemote-portable.zip

产物：
    dist/PhoneRemote.exe
    dist/PhoneRemote-portable.zip       # （--all 时生成，解压后内含 PhoneRemote/ 文件夹）

构建要求：Python 3.9+（含 tkinter），已安装 pyinstaller（pip install pyinstaller）。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST_DIR = os.path.join(ROOT, "dist")


def run_pyinstaller(mode: str) -> str:
    """mode 为 onefile 或 onedir，返回生成的 exe 路径。"""
    if mode == "onefile":
        dist_path = DIST_DIR
        work_path = os.path.join(ROOT, "build")
        spec_path = os.path.join(ROOT, "build")
    else:
        dist_path = os.path.join(ROOT, "build", "dist_onedir")
        work_path = os.path.join(ROOT, "build", "work_onedir")
        spec_path = os.path.join(ROOT, "build", "work_onedir")
    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", f"--{mode}", "--windowed",
        "--name", "PhoneRemote",
        "--distpath", dist_path,
        "--workpath", work_path,
        "--specpath", spec_path,
        "--paths", ROOT,
        os.path.join(ROOT, "phone_remote.py"),
    ]
    print("执行打包：", " ".join(args), flush=True)
    subprocess.run(args, cwd=ROOT, check=True)
    if mode == "onefile":
        exe = os.path.join(dist_path, "PhoneRemote.exe")
    else:
        exe = os.path.join(dist_path, "PhoneRemote", "PhoneRemote.exe")
    if not os.path.isfile(exe):
        raise RuntimeError(f"打包产物不存在：{exe}")
    print(f"已生成：{exe}（{os.path.getsize(exe) / 1024 / 1024:.2f} MB）", flush=True)
    return exe


def make_portable_zip() -> str:
    """将 onedir 目录打包为便携 zip（根目录为 PhoneRemote/）。"""
    onedir_root = os.path.join(ROOT, "build", "dist_onedir", "PhoneRemote")
    if not os.path.isdir(onedir_root):
        raise RuntimeError(f"未找到 onedir 目录：{onedir_root}")
    os.makedirs(DIST_DIR, exist_ok=True)
    zip_path = os.path.join(DIST_DIR, "PhoneRemote-portable.zip")
    count = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for root, dirs, files in os.walk(onedir_root):
            rel_root = os.path.relpath(root, onedir_root)
            parts = [] if rel_root == "." else rel_root.split(os.sep)
            dirs[:] = [d for d in dirs if d not in ("logs", "tools", "vendor", "__pycache__")]
            for f in files:
                if not parts and f == "config.json":
                    continue
                full = os.path.join(root, f)
                arc = os.path.join("PhoneRemote", rel_root, f) if rel_root != "." else os.path.join("PhoneRemote", f)
                z.write(full, arc)
                count += 1
    print(f"便携 zip 已生成：{zip_path}（{count} 个文件，{os.path.getsize(zip_path) / 1024 / 1024:.2f} MB）", flush=True)
    return zip_path


def main() -> int:
    # CI 英文系统默认 stdout 编码可能为 cp1252，直接打印中文会抛 UnicodeEncodeError；统一按 UTF-8 输出
    for _s in (sys.stdout, sys.stderr):
        if _s is not None and hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="PhoneRemote Windows 打包脚本")
    parser.add_argument("--all", action="store_true", help="同时生成单文件 exe 与 zip 便携版")
    opts = parser.parse_args()
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("未找到 PyInstaller，请先运行：pip install pyinstaller", file=sys.stderr)
        return 1

    run_pyinstaller("onefile")
    if opts.all:
        run_pyinstaller("onedir")
        make_portable_zip()
        shutil.rmtree(os.path.join(ROOT, "build", "dist_onedir"), ignore_errors=True)
        print("全部产物已就绪（位于 dist/ 目录）")
    else:
        print(f"打包完成：{os.path.join(DIST_DIR, 'PhoneRemote.exe')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
