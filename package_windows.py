"""Build the portable distribution on a Windows x64 developer machine."""
import importlib.metadata
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
OUT = ROOT/'dist'/'QuickClipEditor'
BUILD = ROOT/'build'/'portable'


def main():
    if sys.platform != 'win32' or platform.machine().lower() not in ('amd64','x86_64'):
        raise SystemExit('Build this package on Windows x64.')
    from PySide6.QtWidgets import QApplication
    from app import video_icon
    from fetch_ffmpeg import install
    BUILD.mkdir(parents=True,exist_ok=True)
    qt = QApplication([])
    icon = BUILD/'video.ico'
    if not video_icon().pixmap(256,256).save(str(icon),'ICO'):
        raise RuntimeError('Failed to create Windows EXE icon')
    # Qt/Python live in an onedir layout: no repeated extraction on launch.
    subprocess.run([sys.executable,'-m','PyInstaller','--noconfirm','--windowed',
                    '--onedir','--name','QuickClipEditor','--icon',str(icon),
                    '--distpath',str(ROOT/'dist'),'--workpath',str(BUILD/'work'),
                    '--specpath',str(BUILD),'--add-data',str(ROOT/'ui')+':ui',str(ROOT/'app.py')],cwd=ROOT,check=True)
    if not (OUT/'QuickClipEditor.exe').is_file():
        raise RuntimeError('Packager did not produce QuickClipEditor.exe')
    if not list(OUT.rglob('qwindows.dll')):
        raise RuntimeError('Missing Qt Windows platform plugin')
    if not any(p.is_file() for p in OUT.rglob('*mediaplugin.dll')):
        raise RuntimeError('Missing Qt Multimedia playback plugin')
    install(OUT/'bin')
    ff = OUT/'bin'/'ffmpeg.exe'
    subprocess.run([str(ff),'-version'],check=True)
    subprocess.run([str(OUT/'bin'/'ffprobe.exe'),'-version'],check=True)
    from engine import detect_encoders
    encoders,failures = detect_encoders(str(ff))
    if 'libx264' not in encoders:
        raise RuntimeError('Bundled FFmpeg failed CPU H.264 smoke test: '+str(failures))
    notices=OUT/'licenses'
    notices.mkdir(exist_ok=True)
    versions={}
    for package in ('PySide6','PySide6_Essentials','PySide6_Addons','shiboken6','pyinstaller'):
        dist=importlib.metadata.distribution(package)
        versions[package]=dist.version
        for f in dist.files or ():
            if any(x.startswith(('license','copying','notice')) for x in f.name.lower().split('.')):
                src=Path(dist.locate_file(f))
                if src.is_file():
                    dst=notices/package/str(f).replace('\\','/').replace('../','_')
                    dst.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copy2(src,dst)
    python_license=Path(sys.base_prefix)/'LICENSE.txt'
    if python_license.is_file():shutil.copy2(python_license,notices/'Python-LICENSE.txt')
    (notices/'VERSIONS.json').write_text(json.dumps(versions,indent=2),encoding='utf-8')
    shutil.copy2(ROOT/'README.md',OUT/'README.md')
    shutil.copy2(ROOT/'DISTRIBUTION.md',OUT/'DISTRIBUTION.md')
    print('\nPortable application built:',OUT/'QuickClipEditor.exe')
    print('No Python, Qt or FFmpeg installation is required on the target PC.')
    print('Test on a clean Windows system; review third-party redistribution requirements before sharing.')
    print('The entire QuickClipEditor folder is required; do not copy only the EXE.')

if __name__=='__main__':main()
