# Quick Clip Editor

A deliberately small, local video editor for cutting recordings, assembling clips, and exporting Discord-friendly H.264 MP4 files. No accounts, cloud uploads, GPU editing framework, or heavyweight build system. Python/PySide6 handles the interface; FFmpeg handles the media pipeline. The app tests installed H.264 encoders and selects the first usable hardware encoder, with x264 CPU fallback.

## Windows setup

Use standard Windows CPython (3.12 or newer with a compatible PySide6 wheel), Git if you want version control, and FFmpeg with FFprobe. Make sure `ffmpeg -encoders` lists `h264_nvenc` for NVIDIA export. Your NVIDIA display driver must support the FFmpeg build's NVENC API. The Git checkout contains source, not prebuilt binaries; setup fetches FFmpeg automatically if it is missing.

If FFmpeg is not on PATH, SETUP.bat downloads a publisher-checksummed FFmpeg essentials build into bin/. You can also supply your own FFmpeg build. `FFMPEG` and `FFPROBE` environment variables can also point to custom binaries.

```powershell
.\SETUP.bat
.\RUN.bat
```

`RUN.bat` also accepts file arguments, e.g. `.\RUN.bat "F:\captures\fight.mp4"`. Only setup requires dependency installation. No GitHub Actions.

## Portable Windows distribution

On the build PC:

```powershell
.\PACKAGE.bat
```

This produces `dist/QuickClipEditor/QuickClipEditor.exe` with its Python, Qt and FFmpeg runtime files in the same folder. Zip the entire folder for clean-machine testing; recipients do not need Python, Git, pip, Qt or separately installed FFmpeg. GPU acceleration requires the recipient's compatible GPU and driver. See [DISTRIBUTION.md](DISTRIBUTION.md) before publishing a binary package, including third-party corresponding-source requirements. No binary release has been built or validated here.

## Editing

- Drop one or more files from Explorer onto the window or timeline (or use **Add videos**). Clips append end to end; there are no gaps.
- Click or drag on the time ruler to scrub. Click a clip to select it. Space toggles playback; preview includes audio when supported by Qt Multimedia.
- Press **S** or **Slice** to split at the playhead. Select an unwanted piece and press Delete.
- Drag a clip's center to reorder. Drag its left/right edge to trim or extend within the original file. Use the zoom slider for precision.
- Select a clip and press **Ctrl+X** (or **Cut**) to remove it and close the gap. Move the playhead, then press **Ctrl+V** (or **Paste**) to insert it. Pasting inside a clip splits it at the playhead; at a boundary, beginning or end it inserts directly. The inserted clip stays selected, and the clipboard can be pasted repeatedly. Cut and paste are individually undoable.
- Ctrl+Z / Ctrl+Y undo or redo edits. Save/open `.dcut` projects (source paths and export settings, not media copies).
- Click **Crop video** to show eight handles on the video preview. Drag corners/edges to resize, or drag inside to move the retained area. Releasing the mouse updates export dimensions and presets using the cropped aspect ratio. Hide handles or reset the crop at any time. The crop is a project-wide normalized rectangle, applied to every clip at export before scaling; source files and timeline cuts are untouched. Cropped exports use the regular filter path with the selected encoder (including NVENC), rather than the no-readback CUDA path.
- Choose a resolution derived from the first timeline source: original, percentage reductions, and common short-edge resolutions where distinct. Width and height are always editable. The chain-link control maintains the aspect ratio when linked; unlink to set each dimension independently. Values round to even pixels for H.264. Mixed-ratio projects keep one output canvas; scrubbing never changes it. Choose frame rate, video bitrate in kb/s, AAC bitrate, and NVIDIA speed/quality preset. Click **Render MP4**. Rendering runs as a cancellable background process inside the running application.

## Export behavior

Default: 1280×720, 60 fps, 3500 kb/s H.264 CBR target, 128 kb/s stereo AAC. On startup the app runs small real encode tests for NVIDIA NVENC, AMD AMF, Intel Quick Sync, and CPU x264, and exposes only successful encoders. Device tests do not guarantee every resolution or driver configuration. P4 is balanced; P1 is fastest, P7 emphasizes quality. CPU H.264 is an explicit fallback, not silently selected on GPU failure. Source aspect ratios are preserved with black padding; resizing never stretches the picture. Different resolutions, frame rates and audio formats are normalized in a single FFmpeg filter graph, with silence inserted for video-only clips. One encoding pass covers the entire concatenated timeline; originals are never modified. Output is written to a temporary file beside the destination and renamed only after successful export.

The estimate uses `(video kb/s + audio kb/s) × seconds / 8000` decimal MB, excluding container overhead. CBR is a target, not a byte-exact file size guarantee; simple content may encode below target and mux overhead varies. Set a bitrate below the desired size budget. For example, 30 seconds at 3500+128 kb/s is about 13.6 MB. No Discord subscription or upload limit is assumed.

### Readback optimization (first pass)

Playback uses Qt's `QVideoWidget` native presentation path. Paused preview uses asynchronous FFmpeg PNG extraction capped at 960×540; on first load, a muted Qt single-frame preroll provides a fallback without starting timeline playback. `RUN_SAFE.bat` enables software preview for incompatible hardware surfaces. Dragging the playhead now uses a background 15 fps, 480×270 scrub-frame cache (48 MiB compressed-image budget). The cache prioritizes the latest position, preloads neighboring frames and short recordings, and reuses samples across splits. Cached images contain no extra letterbox padding, and scrub and still previews share the source display aspect ratio. The UI polls cached frames every 16 ms, never waits for FFmpeg, and requests the accurate 960×540 still only on release. A cold seek into an uncached region can still take time to decode; preview samples during dragging are approximate and never change export cuts. No new Python dependencies. Timeline repaints are restricted to the old/new playhead strips; file metadata is cached by path, size and modification time. Actual decoder/texture interoperability depends on Qt, driver and codec.

Eligible single-clip exports (8-bit 4:2:0 H.264/HEVC/AV1/VP9, square pixels, no rotation, matching output aspect ratio) attempt NVDEC → CUDA scale → NVENC without `hwdownload`. If this fails, the app retries with the original CPU filter path and **still uses NVENC**. Multi-clip and letterboxed projects retain the proven standard filter graph; CPU encoding is only used when explicitly selected. Set `DISCORD_CUT_GPU_DIRECT=0` to disable the direct path. Single-clip exports skip the unnecessary concat filter. No GPU benchmark has been run yet. Preview is codec-dependent (Qt Multimedia); FFmpeg export supports more inputs. Preview seek accuracy is player-dependent; export cuts use accurate FFmpeg seeking, rounded to output frames. Extremely short ranges or exotic media may need a slightly longer trim. This first version has one video/audio track, no transitions, effects, subtitles, or multi-track compositing. It is designed for fast edits, not professional editing.

## Local repository and tests

```powershell
.\INIT_REPO.bat
.\TEST.bat
```

The standalone tests cover timeline slicing, NVENC CBR flags, and a real CPU export using mixed dimensions, frame rates, a silent clip, and repeated source cuts. They verify output frame count, duration, audio stream and resolution. GUI playback and actual hardware encoding need a Windows/NVIDIA smoke test.

To clone the published repository, use:

```powershell
git clone https://github.com/spiritsoftheuniverse/discord-cut.git
cd discord-cut
.\SETUP.bat
.\RUN.bat
```

The app doesn't require a remote repository or GitHub authentication to run.
