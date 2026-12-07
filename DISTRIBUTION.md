# Portable Quick Clip Editor (Windows x64)

On the developer PC, run PACKAGE.bat. It builds dist/QuickClipEditor/QuickClipEditor.exe and its accompanying runtime folder. Keep the entire directory together. The package includes Python, PySide6/Qt, the Qt multimedia plugins, and separately executable FFmpeg/FFprobe in bin/. No Python or FFmpeg installation is required on the recipient PC. GPU drivers remain system prerequisites, not bundled application libraries. CPU x264 is the fallback for systems with no supported hardware encoder.

The build downloads the publisher's FFmpeg essentials archive over HTTPS and verifies its published SHA-256 before extraction. It records archive provenance and retains available license/readme files in bin/ffmpeg-notices. Package versions and available third-party notices are recorded in licenses/.

This is a local build recipe, not a signed or tested public release. Test the result on a clean Windows x64 machine before redistribution. Do not publish a binary ZIP until you have satisfied the license obligations for the exact included Python, Qt/PySide6, PyInstaller, FFmpeg and linked libraries, including providing corresponding source/build materials where required. Keep dynamically linked Qt libraries replaceable and preserve notices. The FFmpeg build includes GPL components such as x264. Upstream project links and a checksum record alone do not satisfy corresponding-source obligations.

Reference:
- https://ffmpeg.org/legal.html
- https://www.gyan.dev/ffmpeg/builds/
- https://doc.qt.io/qtforpython-6/licenses.html
- https://pyinstaller.org/en/stable/license.html
