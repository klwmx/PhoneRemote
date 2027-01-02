# -*- coding: utf-8 -*-
"""把仓库中的白名单源码同步到目标运行目录（例如个人日常目录）。

只覆盖源码与启动脚本，绝不触碰目标目录中的：
- config.json、python_path.txt（个人配置）
- logs/、tools/、vendor/、.git/（运行数据、工具链与版本库）
- 任何 exe 文件

用法：
    python scripts/sync_to_dir.py <目标目录> [--dry-run]
"""
from __future__ import annotations

import os
import shutil
import sys

# 允许同步的相对路径白名单（显式列出，避免误拷测试/缓存/发布产物）
SYNC_FILES = (
    "core.py",
    "backend.py",
    "phone_remote.py",
    "watchdog.py",
    "tray.py",
    "scripts/build_exe.py",
    "scripts/sync_to_dir.py",
    "start_phone_remote.bat",
    "watchdog_start.bat",
    "watchdog_stop.bat",
    "启动PhoneRemote.bat",
    "config.example.json",
    "README.md",
    "README_EN.md",
    "CHANGELOG.md",
    "LICENSE",
    ".gitignore",
    "docs/使用说明.md",
)


def sync_dir(src_dir: str, dst_dir: str, dry_run: bool = False) -> list[str]:
    """同步白名单文件，返回已处理（或 dry-run 将处理）的相对路径列表。"""
    src_abs = os.path.normpath(os.path.abspath(src_dir))
    dst_abs = os.path.normpath(os.path.abspath(dst_dir))
    if src_abs == dst_abs:
        raise ValueError("源目录与目标目录相同，无需同步")
    if not os.path.isdir(src_abs):
        raise FileNotFoundError(f"源目录不存在：{src_abs}")

    done: list[str] = []
    for rel in SYNC_FILES:
        rel_os = rel.replace("/", os.sep)
        s = os.path.join(src_abs, rel_os)
        d = os.path.join(dst_abs, rel_os)
        if not os.path.isfile(s):
            continue
        if not dry_run:
            os.makedirs(os.path.dirname(d), exist_ok=True)
            shutil.copy2(s, d)
        done.append(rel)
    return done


def main() -> int:
    for _s in (sys.stdout, sys.stderr):
        if _s is not None and hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")

    args = [a for a in sys.argv[1:] if a != "--dry-run"]
    dry_run = "--dry-run" in sys.argv[1:]
    if len(args) != 1:
        print(__doc__)
        return 2
    src = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        files = sync_dir(src, args[0], dry_run=dry_run)
    except (ValueError, FileNotFoundError, OSError) as e:
        print(f"同步失败：{e}")
        return 1
    prefix = "[dry-run] 将更新" if dry_run else "已同步更新"
    print(f"{prefix} {len(files)} 个白名单文件到 {os.path.abspath(args[0])}：")
    for rel in files:
        print(f"  - {rel}")
    print("未触碰：config.json、python_path.txt、logs/、tools/、vendor/、.git/ 及任何 exe。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
