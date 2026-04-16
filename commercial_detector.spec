# PyInstaller spec — builds a standalone app bundle
# macOS: pyinstaller commercial_detector.spec  →  dist/Commercial Detector.app
# Windows: pyinstaller commercial_detector.spec →  dist/Commercial Detector/

import sys
block_cipher = None

a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[
        'sounddevice', 'numpy', 'torch', 'transformers',
        'pystray._darwin', 'pystray._win32',
        'PIL',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'torch.distributions',
        'torch.testing',
        'torch.ao',
        'torch.backends.cuda',
        'torch.backends.cudnn',
        'torch.cuda',
        'torchvision',
        'torchaudio',
        'matplotlib',
        'IPython',
        'jupyter',
        'tkinter',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name='Commercial Detector',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,   # set False to hide terminal on Windows
)

coll = COLLECT(
    exe, a.binaries, a.zipfiles, a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='Commercial Detector',
)

# macOS .app bundle
if sys.platform == 'darwin':
    app = BUNDLE(
        coll,
        name='Commercial Detector.app',
        icon=None,
        bundle_identifier='com.commercial-detector',
        info_plist={
            'LSUIElement': True,         # menu bar only (no dock icon)
            'NSMicrophoneUsageDescription': 'Required to listen for commercials.',
        },
    )
