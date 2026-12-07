"""FFmpeg probing and deterministic timeline export. No GUI dependency."""
from __future__ import annotations
from dataclasses import dataclass, replace
from pathlib import Path
import json
import math
import os
import shutil
import subprocess
import sys
import re
from functools import lru_cache


@dataclass(frozen=True)
class Clip:
    path: str
    duration: float
    start: float
    end: float
    has_audio: bool
    width: int = 0
    height: int = 0
    codec: str = ""
    pixel_format: str = ""
    sar: str = ""
    rotation: int = 0

    @property
    def length(self) -> float:
        return self.end - self.start

    @property
    def name(self) -> str:
        return Path(self.path).name

    def trim(self, start: float, end: float) -> Clip:
        if not (0 <= start < end <= self.duration + 1e-6):
            raise ValueError('Invalid trim range')
        return replace(self, start=start, end=end)


def tool(name: str) -> str:
    override = os.environ.get(name.upper())
    root = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent
    local = root / 'bin' / (name + ('.exe' if os.name == 'nt' else ''))
    found = override or (str(local) if local.is_file() else shutil.which(name))
    if not found:
        raise RuntimeError(f'{name} not found. Install FFmpeg or place its executables in bin/.')
    return found


def probe(path: str) -> Clip:
    path = str(Path(path).resolve())
    stat = Path(path).stat()
    return _probe_cached(path, stat.st_size, stat.st_mtime_ns)


@lru_cache(maxsize=128)
def _probe_cached(path: str, size: int, mtime: int) -> Clip:
    result = subprocess.run([tool('ffprobe'), '-v', 'error', '-show_streams', '-show_format',
                             '-of', 'json', path], capture_output=True, text=True, encoding='utf-8', errors='replace',
                            timeout=20, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise ValueError(result.stderr.strip() or 'Unable to read media')
    data = json.loads(result.stdout)
    streams = data.get('streams', [])
    video = next((s for s in streams if s.get('codec_type') == 'video' and not s.get('disposition', {}).get('attached_pic')), None)
    if not video:
        raise ValueError('No video stream')
    def num(value):
        try:
            n = float(value)
            return n if math.isfinite(n) and n > 0 else 0
        except (TypeError, ValueError):
            return 0
    duration = num(video.get('duration')) or num(data.get('format', {}).get('duration'))
    if not duration:
        raise ValueError('No usable video duration')
    return Clip(path, duration, 0, duration, any(s.get('codec_type') == 'audio' for s in streams),
                int(video.get('width', 0)), int(video.get('height', 0)),
                video.get('codec_name', ''), video.get('pix_fmt', ''),
                video.get('sample_aspect_ratio', ''),
                next((int(x.get('rotation', 0)) for x in video.get('side_data_list', []) if 'rotation' in x),
                     int(video.get('tags', {}).get('rotate', 0))))


# Keep the MP4/H.264 contract across supported vendors. Presence in
# -encoders alone does not establish that a device/driver is usable.
ENCODERS = {
    'h264_nvenc': 'NVIDIA NVENC',
    'h264_amf': 'AMD AMF',
    'h264_qsv': 'Intel Quick Sync',
    'libx264': 'CPU (x264)',
}

def encoder_options(encoder, preset='p4'):
    if encoder == 'h264_nvenc':
        return ['-preset', preset, '-tune', 'hq', '-rc', 'cbr', '-multipass', 'disabled']
    if encoder == 'h264_amf':
        return ['-quality', 'balanced', '-rc', 'cbr']
    if encoder == 'h264_qsv':
        # Equal bitrate and maxrate select QSV CBR, not ICQ.
        return ['-preset', 'medium']
    if encoder == 'libx264':
        return ['-preset', 'veryfast', '-x264-params', 'nal-hrd=cbr:force-cfr=1']
    raise ValueError('Unsupported H.264 encoder')

def rate_options(bitrate):
    return ['-b:v', f'{bitrate}k', '-minrate', f'{bitrate}k',
            '-maxrate', f'{bitrate}k', '-bufsize', f'{bitrate*2}k']

def detect_encoders(exe=None):
    exe = exe or tool('ffmpeg')
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    listed = subprocess.run([exe, '-hide_banner', '-encoders'], capture_output=True,
                            text=True, encoding='utf-8', errors='replace', timeout=15, creationflags=flags)
    if listed.returncode:
        raise RuntimeError(listed.stderr.strip() or 'Cannot list FFmpeg encoders')
    names = set(re.findall(r'^\s*V[A-Z.]{5}\s+(\S+)', listed.stdout, re.M))
    available, failures = [], {}
    for name in ENCODERS:
        if name not in names:
            failures[name] = 'Not included in this FFmpeg build'
            continue
        try:
            result = subprocess.run([exe, '-hide_banner', '-nostdin', '-v', 'error',
                '-f', 'lavfi', '-i', 'color=size=320x240:rate=30', '-frames:v', '4',
                '-pix_fmt', 'yuv420p', '-c:v', name, *encoder_options(name),
                *rate_options(1000), '-an', '-f', 'null', '-'],
                capture_output=True, text=True, encoding='utf-8', errors='replace',
                timeout=10, creationflags=flags)
            if result.returncode == 0:
                available.append(name)
            else:
                failures[name] = result.stderr.strip()[-500:] or 'Device test failed'
        except (OSError, subprocess.TimeoutExpired) as error:
            failures[name] = str(error)
    return available, failures


def even_dimension(value):
    return max(16, min(8192, 2 * int(value / 2 + .5)))


def source_dimensions(clip):
    """Square-pixel display dimensions, respecting rotation and sample aspect."""
    if clip is None or clip.width <= 0 or clip.height <= 0:
        return 1920., 1080.
    sar = 1.
    try:
        a, b = map(int, clip.sar.split(':'))
        if a > 0 and b > 0:
            sar = a / b
    except (ValueError, TypeError):
        pass
    w, h = clip.width * sar, float(clip.height)
    return (h, w) if clip.rotation % 180 else (w, h)


def linked_dimensions(value, axis, ratio):
    """Round to H.264-compatible even dimensions, retaining the locked ratio."""
    if not math.isfinite(ratio) or ratio <= 0:
        raise ValueError('Invalid aspect ratio')
    if axis == 'width':
        w, h = float(value), value / ratio
    else:
        w, h = value * ratio, float(value)
    scale = min(1., 8192 / max(w, h))
    w, h = w * scale, h * scale
    if min(w, h) < 16:
        scale = min(16 / min(w, h), 8192 / max(w, h))
        w, h = w * scale, h * scale
    return even_dimension(w), even_dimension(h)


FULL_CROP = (0., 0., 1., 1.)


def validate_crop(crop):
    if len(crop) != 4 or not all(math.isfinite(v) for v in crop):
        raise ValueError('Invalid crop rectangle.')
    l,t,r,b = crop
    if not (0 <= l < r <= 1 and 0 <= t < b <= 1):
        raise ValueError('Crop must stay inside the video.')
    return tuple(crop)


def crop_pixels(clip, crop):
    """Normalized displayed-frame bounds -> even source pixel rectangle."""
    l,t,r,b = validate_crop(crop)
    w,h = (clip.height,clip.width) if clip.rotation % 180 else (clip.width,clip.height)
    if w < 2 or h < 2:
        raise ValueError('Cannot crop a source with unknown dimensions.')
    def bounds(a,z,size):
        end = size - size % 2
        minimum = min(16,end)
        lo = min(end-minimum, max(0, 2*round(a*size/2)))
        hi = max(lo+minimum, min(end, 2*round(z*size/2)))
        return lo,hi
    x,x2 = bounds(l,r,w);y,y2 = bounds(t,b,h)
    return x,y,x2-x,y2-y


def cropped_dimensions(clip, crop=FULL_CROP):
    w,h = source_dimensions(clip)
    if clip is None or tuple(crop)==FULL_CROP or clip.width < 2 or clip.height < 2:
        return w,h
    _,_,cw,ch = crop_pixels(clip,crop)
    rw,rh = (clip.height,clip.width) if clip.rotation % 180 else (clip.width,clip.height)
    return w*cw/rw,h*ch/rh


def resolution_presets(clip, crop=FULL_CROP):
    """Use the visible crop's display geometry, not fixed 16:9."""
    w, h = cropped_dimensions(clip,crop)
    ratio = w / h
    result = []
    seen = set()
    def add(label, scale):
        size = linked_dimensions(w * scale, 'width', ratio)
        if size not in seen:
            seen.add(size)
            result.append((label, size))
    add('Original' if tuple(crop)==FULL_CROP else 'Crop size', 1.)
    for fraction in (.75, .5, .25):
        add(f'{int(fraction*100)}%', fraction)
    for short_edge in (2160, 1440, 1080, 720, 480, 360):
        if short_edge < min(w, h):
            add(f'{short_edge}p short edge', short_edge / min(w, h))
    return result


@dataclass(frozen=True)
class ExportSettings:
    width: int = 1280
    height: int = 720
    fps: int = 60
    bitrate: int = 3500  # kb/s video, decimal
    audio: int = 128
    encoder: str = 'h264_nvenc'
    preset: str = 'p4'
    crop: tuple[float,float,float,float] = FULL_CROP

    def validate(self):
        validate_crop(self.crop)
        if not (16 <= self.width <= 8192 and 16 <= self.height <= 8192 and self.width % 2 == 0 and self.height % 2 == 0):
            raise ValueError('Resolution must use even dimensions from 16 to 8192.')
        if not (1 <= self.fps <= 120 and 100 <= self.bitrate <= 100000 and 32 <= self.audio <= 512):
            raise ValueError('Invalid frame rate or bitrate.')
        if self.encoder not in ENCODERS or self.preset not in ('p1','p2','p3','p4','p5','p6','p7'):
            raise ValueError('Invalid encoder/preset.')


def export_duration(clips: list[Clip], fps: int) -> float:
    return sum(max(1, round(c.length * fps)) for c in clips) / fps


def estimate_mb(clips: list[Clip], settings: ExportSettings) -> float:
    return export_duration(clips, settings.fps) * (settings.bitrate + settings.audio) / 8000


def split_at(clips: list[Clip], seconds: float, minimum: float = .025) -> tuple[list[Clip], int]:
    offset = 0.0
    for i, c in enumerate(clips):
        local = seconds - offset
        if minimum <= local <= c.length - minimum:
            at = c.start + local
            return clips[:i] + [c.trim(c.start, at), c.trim(at, c.end)] + clips[i+1:], i+1
        offset += c.length
    raise ValueError('Place the playhead inside a clip, away from its edges.')


def cut_clip(clips: list[Clip], index: int, head: float) -> tuple[list[Clip], Clip, int, float]:
    """Ripple-cut a selected clip and keep the playhead on the same material."""
    if not 0 <= index < len(clips):
        raise ValueError('Select a clip to cut.')
    item = clips[index]
    start = sum(c.length for c in clips[:index])
    end = start + item.length
    out = clips[:index] + clips[index+1:]
    if head >= end:
        head -= item.length
    elif head >= start:
        head = start
    head = max(0., min(head, sum(c.length for c in out)))
    return out, item, min(index, len(out)-1), head


def paste_clip(clips: list[Clip], item: Clip, seconds: float) -> tuple[list[Clip], int, float]:
    """Insert a clip at the timeline playhead; split only an interior target.

    The returned position is the actual insertion time. A tiny tolerance
    handles floating-point boundary arithmetic without creating empty clips.
    """
    if not math.isfinite(seconds) or not math.isfinite(item.length) or item.length <= 0:
        raise ValueError('Invalid paste position or clip.')
    total = sum(c.length for c in clips)
    at = max(0., min(seconds, total))
    offset = 0.
    epsilon = 1e-6
    for i, c in enumerate(clips):
        end = offset + c.length
        if at <= offset + epsilon:
            return clips[:i] + [item] + clips[i:], i, offset
        if at < end - epsilon:
            local = c.start + (at - offset)
            return clips[:i] + [c.trim(c.start, local), item, c.trim(local, c.end)] + clips[i+1:], i+1, at
        offset = end
    return clips + [item], len(clips), total


def direct_gpu_eligible(clips: list[Clip], s: ExportSettings) -> bool:
    # First conservative no-readback lane. 8-bit 4:2:0 NVDEC sources,
    # square pixels, no rotation/letterboxing, single input context.
    if s.encoder != 'h264_nvenc' or len(clips) != 1 or tuple(s.crop)!=FULL_CROP:
        return False
    c = clips[0]
    return (c.codec in ('h264', 'hevc', 'av1', 'vp9') and
            c.pixel_format in ('yuv420p', 'nv12') and c.sar in ('1:1',) and
            c.rotation == 0 and c.width > 0 and c.height > 0 and
            c.width * s.height == c.height * s.width)


def build_export(clips: list[Clip], s: ExportSettings, output: str, *, direct_gpu: bool = False) -> list[str]:
    s.validate()
    if not clips:
        raise ValueError('Add at least one clip.')
    target = Path(output).resolve()
    if any(target == Path(c.path).resolve() for c in clips):
        raise ValueError('Choose an output different from every source file.')
    args = ['-hide_banner', '-nostdin', '-y', '-loglevel', 'warning', '-progress', 'pipe:1', '-nostats']
    direct_gpu = direct_gpu and direct_gpu_eligible(clips, s)
    if direct_gpu:
        args += ['-init_hw_device', 'cuda=gpu:0', '-filter_hw_device', 'gpu']
    filters = []
    links = []
    for i, c in enumerate(clips):
        if not math.isfinite(c.length) or c.length <= 0 or c.start < 0 or c.end > c.duration + 1e-6:
            raise ValueError('Invalid clip range')
        # Accurate input-side seek while transcoding. Only decode the selected range.
        n = max(1, round(c.length * s.fps))
        d = n / s.fps
        if direct_gpu:
            args += ['-hwaccel', 'cuda', '-hwaccel_device', 'gpu', '-hwaccel_output_format', 'cuda']
        args += ['-ss', f'{c.start:.9f}', '-t', f'{c.length:.9f}', '-i', c.path]
        resize = (f'scale_cuda={s.width}:{s.height}:format=nv12:passthrough=0,setsar=1,fps={s.fps}' if direct_gpu else
                  f'scale={s.width}:{s.height}:force_original_aspect_ratio=decrease:force_divisible_by=2,'
                  f'pad={s.width}:{s.height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={s.fps},format=yuv420p')
        crop_filter = ''
        if tuple(s.crop)!=FULL_CROP:
            x,y,cw,ch = crop_pixels(c,s.crop)
            crop_filter=f'crop={cw}:{ch}:{x}:{y}:exact=1,'
        filters.append(f'[{i}:v:0]setpts=PTS-STARTPTS,{crop_filter}{resize},'
                       f'tpad=stop_mode=clone:stop_duration=1,trim=end_frame={n},setpts=N/({s.fps}*TB)[v{i}]')
        if c.has_audio:
            filters.append(f'[{i}:a:0]asetpts=PTS-STARTPTS,aresample=48000:async=1:first_pts=0,'
                           f'aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,apad,atrim=duration={d:.9f},asetpts=PTS-STARTPTS[a{i}]')
        else:
            filters.append(f'anullsrc=r=48000:cl=stereo,atrim=duration={d:.9f},asetpts=PTS-STARTPTS[a{i}]')
        links.append(f'[v{i}][a{i}]')
    if len(clips)>1:
        filters.append(''.join(links) + f'concat=n={len(clips)}:v=1:a=1[v][a]')
    args += ['-filter_complex_threads', '2', '-filter_complex', ';'.join(filters), '-map', '[v0]' if len(clips)==1 else '[v]', '-map', '[a0]' if len(clips)==1 else '[a]',
             '-c:v', s.encoder]
    args += encoder_options(s.encoder, s.preset)
    args += [*rate_options(s.bitrate),
             *([] if direct_gpu else ['-pix_fmt', 'yuv420p']), '-c:a', 'aac', '-b:a', f'{s.audio}k', '-ar', '48000', '-ac', '2',
             '-movflags', '+faststart', '-f', 'mp4', str(target)]
    return args
