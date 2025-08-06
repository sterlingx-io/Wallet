# -*- mode: python ; coding: utf-8 -*-

import os
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

block_cipher = None

# Get the absolute path to the project directory
project_dir = os.getcwd()

# Collect all Python modules
hiddenimports = collect_submodules('flask')
hiddenimports += collect_submodules('werkzeug')
hiddenimports += collect_submodules('cryptography')
hiddenimports += collect_submodules('pywebview')
hiddenimports += collect_submodules('flask_cors')
hiddenimports += collect_submodules('Crypto')
hiddenimports += collect_submodules('ecdsa')
hiddenimports += collect_submodules('websockets')
hiddenimports += collect_submodules('aiohttp')
hiddenimports += collect_submodules('asyncio')
hiddenimports += collect_submodules('mnemonic')
hiddenimports += ['gi', 'gi.repository.Gtk', 'gi.repository.WebKit2']

# Add additional required modules
hiddenimports += [
    'flask',
    'werkzeug',
    'requests',
    'python_dotenv',
    'cryptography',
    'websockets',
    'flask_cors',
    'Crypto',
    'ecdsa',
    'base58',
    'yaml',
    'aiohttp',
    'asyncio',
    'tabulate',
    'colorama',
    'mnemonic',
    'pywebview',
    'logging.handlers',
    'pathlib',
    'tempfile',
    'shutil',
    'subprocess',
    'webbrowser',
    'signal',
    'atexit'
]

a = Analysis(
    ['launch_wallet.py'],
    pathex=[project_dir],
    binaries=[],
    datas=[
        ('templates', 'templates'),
        ('static', 'static'),
        *collect_data_files('flask'),
        *collect_data_files('werkzeug'),
        *collect_data_files('cryptography'),
        *collect_data_files('pywebview'),
        ('/usr/lib/python3/dist-packages/gi', 'gi'),
    ],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='SterlingX_Wallet',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,
)
