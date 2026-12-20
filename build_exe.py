#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PyInstaller 普通打包脚本
输出: dist/昆仑触摸屏地址表生成器.exe
"""
import os
import shutil
import subprocess
import sys


SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
GUI_SCRIPT = os.path.join(SCRIPT_DIR, 'export_modbus_gui.py')
APP_NAME = '昆仑触摸屏地址表生成器'
APP_ICON = os.path.join(SCRIPT_DIR, 'assets', 'icon.ico')


def cleanup_build_files():
    for directory in [
        os.path.join(SCRIPT_DIR, 'build'),
        os.path.join(SCRIPT_DIR, '__pycache__'),
    ]:
        if os.path.isdir(directory):
            shutil.rmtree(directory)

    spec = os.path.join(SCRIPT_DIR, f'{APP_NAME}.spec')
    if os.path.isfile(spec):
        os.remove(spec)


def build():
    try:
        import tkinterdnd2  # noqa: F401
    except ImportError:
        print('[错误] tkinterdnd2 未安装，请执行: pip install tkinterdnd2')
        return False

    try:
        subprocess.check_call(
            [sys.executable, '-m', 'PyInstaller', '--version'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        print('[错误] PyInstaller 无法正常启动，请尝试重新安装。')
        return False

    cleanup_build_files()

    print('=' * 60)
    print('Step 1/2: 检查打包环境')
    print('=' * 60)
    print(f'Python: {sys.executable}')
    print(f'入口: {GUI_SCRIPT}')
    print()

    print('=' * 60)
    print('Step 2/2: PyInstaller build')
    print('=' * 60)

    cmd = [
        sys.executable, '-m', 'PyInstaller',
        '--onefile', '--windowed',
        '--name', APP_NAME,
        '--icon', APP_ICON,
        '--clean', '--noconfirm',
        '--paths', SCRIPT_DIR,
        '--hidden-import', 'json',
        '--hidden-import', 'base64',
        '--hidden-import', 'csv',
        '--hidden-import', 'io',
        '--hidden-import', 'argparse',
        '--hidden-import', 'threading',
        '--hidden-import', 'tkinter',
        '--hidden-import', 'tkinter.ttk',
        '--hidden-import', 'tkinter.filedialog',
        '--hidden-import', 'tkinter.messagebox',
        '--hidden-import', 'tkinter.scrolledtext',
        '--hidden-import', 'tkinterdnd2',
        '--collect-all', 'tkinterdnd2',
        '--hidden-import', 'export_modbus_csv',
        '--exclude-module', 'matplotlib',
        '--exclude-module', 'numpy',
        '--exclude-module', 'pandas',
        '--exclude-module', 'PIL',
        '--exclude-module', 'tkinter.test',
        GUI_SCRIPT,
    ]

    print(' '.join(cmd))
    print()

    try:
        subprocess.check_call(cmd, cwd=SCRIPT_DIR)
    except subprocess.CalledProcessError as exc:
        print(f'\n[错误] PyInstaller 打包失败，退出码: {exc.returncode}')
        cleanup_build_files()
        return False

    exe_path = os.path.join(SCRIPT_DIR, 'dist', f'{APP_NAME}.exe')
    if not os.path.isfile(exe_path):
        print(f'\n[错误] 打包结束但未找到输出文件: {exe_path}')
        cleanup_build_files()
        return False

    size_mb = os.path.getsize(exe_path) / 1024 / 1024
    print(f'\n完成: {exe_path} ({size_mb:.1f} MB)')

    cleanup_build_files()
    print('清理完成 (build, spec, __pycache__)')
    return True


if __name__ == '__main__':
    sys.exit(0 if build() else 1)
