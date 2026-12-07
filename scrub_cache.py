"""Bounded, background scrub-frame cache. No GUI or additional dependencies."""
from collections import OrderedDict
import math
import subprocess
import threading

FPS = 15
WIDTH, HEIGHT = 480, 270
BLOCK = FPS * 4
MAX_BYTES = 48 * 1024 * 1024


def command(exe, path, first, count):
    return [exe, '-hide_banner', '-nostdin', '-loglevel', 'error',
            '-ss', f'{first/FPS:.9f}', '-i', path, '-map', '0:v:0', '-an', '-sn',
            '-vf', f'fps={FPS}:round=near,scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1',
            '-frames:v', str(count), '-threads', '1', '-c:v', 'mjpeg', '-q:v', '5',
            '-f', 'image2pipe', 'pipe:1']


def jpeg_frames(pipe):
    """Parse FFmpeg-generated MJPEG (no embedded JPEG thumbnails)."""
    buf = bytearray()
    while True:
        data = pipe.read1(65536)
        if not data:
            return
        buf.extend(data)
        while True:
            start = buf.find(b'\xff\xd8')
            if start < 0:
                del buf[:-1]
                break
            end = buf.find(b'\xff\xd9', start+2)
            if end < 0:
                if start:
                    del buf[:start]
                break
            yield bytes(buf[start:end+2])
            del buf[:end+2]


class ScrubCache:
    """Newest target wins. Decode short runs, not one process per mouse event.

    The GUI never blocks on FFmpeg and never decodes frames that aren't shown.
    Cache keys are source identity + sample index; trims share cached frames.
    """
    def __init__(self, exe, budget=MAX_BYTES):
        self.exe = exe
        self.budget = budget
        self.cv = threading.Condition()
        self.cache = OrderedDict()
        self.size = 0
        self.target = None
        self.closed = False
        self.proc = None
        self.epoch = 0
        self.failed = set()
        self.evicted = False
        self.thread = threading.Thread(target=self._run, name='scrub-cache', daemon=True)
        self.thread.start()

    def request(self, path, seconds, duration):
        total = max(1, math.ceil(duration*FPS))
        index = min(total-1, max(0, round(seconds*FPS)))
        with self.cv:
            self.target = (path, index, total)
            self.cv.notify()
        return index

    def get(self, path, index, radius=3):
        with self.cv:
            for distance in range(radius+1):
                for i in ((index,) if distance == 0 else (index-distance,index+distance)):
                    key = (path, i)
                    if key in self.cache:
                        self.cache.move_to_end(key)
                        return i, self.cache[key]
        return None

    def _put(self, key, data):
        with self.cv:
            if key in self.cache:
                self.size -= len(self.cache.pop(key))
            self.cache[key] = data
            self.size += len(data)
            while self.size > self.budget and self.cache:
                self.size -= len(self.cache.popitem(last=False)[1])
                self.evicted = True

    def _job(self):
        # Called under the condition lock. Prioritize the exact target;
        # then warm its neighborhood and short recordings in the background.
        if self.target is None:
            return None
        path, index, total = self.target
        base = index // BLOCK * BLOCK
        candidates = [index, base, base+BLOCK, base-BLOCK, base+2*BLOCK, base-2*BLOCK]
        if total <= 90*FPS and not self.evicted:
            candidates.extend(range(0,total,BLOCK))
        for start in candidates:
            if not 0 <= start < total:
                continue
            end = min(total, (start//BLOCK+1)*BLOCK)
            for j in range(start,end):
                if (path,j) not in self.cache and (path,j) not in self.failed:
                    return path,j,end-j
        return None

    def _run(self):
        while True:
            with self.cv:
                if self.closed:
                    return
                job = self._job()
                if job is None:
                    self.cv.wait()
                    continue
                epoch = self.epoch
            path, first, count = job
            proc = None
            delivered = 0
            interrupted = False
            try:
                proc = subprocess.Popen(command(self.exe,path,first,count), stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                with self.cv:
                    self.proc = proc
                    if self.closed or self.epoch != epoch or self.target is None:
                        interrupted = True
                        proc.kill()
                for data in jpeg_frames(proc.stdout):
                    if delivered >= count:
                        break
                    with self.cv:
                        if self.closed or self.epoch != epoch:
                            interrupted = True
                            break
                    self._put((path,first+delivered),data)
                    delivered += 1
                    with self.cv:
                        target = self.target
                        if self.closed or target is None or target[0] != path or (
                            not first <= target[1] < first+count and (path,target[1]) not in self.cache
                            and (path,target[1]) not in self.failed):
                            interrupted = True
                            break
            except (OSError, ValueError):
                pass
            finally:
                if proc is not None:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait()
                    if proc.stdout:proc.stdout.close()
                with self.cv:
                    self.proc = None
                    if not interrupted and self.epoch == epoch and delivered < count:
                        self.failed.update((path,j) for j in range(first+delivered,first+count))

    def idle(self):
        with self.cv:
            self.target = None
            self.epoch += 1
            if self.proc is not None and self.proc.poll() is None:
                try:self.proc.kill()
                except OSError:pass
            self.cv.notify()

    def close(self):
        with self.cv:
            self.closed = True
            if self.proc is not None and self.proc.poll() is None:
                self.proc.kill()
            self.cv.notify_all()
        self.thread.join(timeout=2)
