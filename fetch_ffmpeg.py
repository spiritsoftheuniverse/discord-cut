"""Acquire the official FFmpeg Windows essentials distribution.

Used only at developer setup/package time. Verify SHA-256 from the publisher
before extracting. Preserve the publisher archive's license and documentation.
"""
from pathlib import Path
import hashlib
import re
import shutil
import sys
import tempfile
import urllib.request
import zipfile

URL = 'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip'


def install(destination):
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='quickclip-ffmpeg-') as tmp:
        archive = Path(tmp)/'ffmpeg.zip'
        with urllib.request.urlopen(URL+'.sha256', timeout=60) as response:
            match = re.search(r'\b[0-9a-fA-F]{64}\b', response.read(4096).decode('ascii'))
        if not match:
            raise RuntimeError('Publisher checksum missing')
        expected = match.group(0).lower()
        digest = hashlib.sha256()
        print('Downloading verified FFmpeg Windows essentials...', flush=True)
        with urllib.request.urlopen(URL, timeout=90) as response, archive.open('wb') as out:
            final_url = response.geturl()
            while chunk := response.read(1024*1024):
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != expected:
            raise RuntimeError('FFmpeg checksum mismatch; refusing installation')
        with zipfile.ZipFile(archive) as z:
            files = {Path(n).name.lower():n for n in z.namelist() if not n.endswith('/')}
            for name in ('ffmpeg.exe','ffprobe.exe'):
                if name not in files:
                    raise RuntimeError('FFmpeg archive missing '+name)
            notices = destination/'ffmpeg-notices'
            notices.mkdir(exist_ok=True)
            for name, member in files.items():
                if name in ('ffmpeg.exe','ffprobe.exe'):
                    target = destination/name
                elif name.startswith(('license','copying','readme','changelog')):
                    target = notices/Path(member).name
                else:
                    continue
                with z.open(member) as src, target.open('wb') as dst:
                    shutil.copyfileobj(src,dst)
            (notices/'PROVENANCE.txt').write_text(
                f'Publisher: {URL}\nFinal archive URL: {final_url}\nSHA256: {expected}\n'
                f'Archive root: {z.namelist()[0]}\n'
                'FFmpeg upstream: https://ffmpeg.org/download.html\n'
                'Publisher: https://www.gyan.dev/ffmpeg/builds/\n'
                'Licensing: https://ffmpeg.org/legal.html\n',
                encoding='utf-8')
    print('FFmpeg and FFprobe ready:', destination)


if __name__ == '__main__':
    if sys.platform != 'win32':
        raise SystemExit('This bootstrap installs Windows x64 binaries only.')
    install(sys.argv[1] if len(sys.argv)>1 else 'bin')
