import io
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from engine import tool
from scrub_cache import ScrubCache, FPS, jpeg_frames


class ScrubCacheTests(unittest.TestCase):
    def test_parser(self):
        a=b'\xff\xd8'+b'a'*70000+b'\xff\xd9'
        b=b'\xff\xd8xyz\xff\xd9'
        self.assertEqual(list(jpeg_frames(io.BytesIO(a+b))),[a,b])

    def test_real_cache(self):
        with tempfile.TemporaryDirectory() as root:
            path=str(Path(root)/'clip.mp4')
            subprocess.run([tool('ffmpeg'),'-v','error','-y','-f','lavfi','-i',
                            'testsrc2=size=640x360:rate=60','-t','3','-c:v','libx264',
                            '-preset','ultrafast','-threads','2',path],check=True)
            cache=ScrubCache(tool('ffmpeg'))
            try:
                target=cache.request(path,1.4,3)
                deadline=time.monotonic()+8
                while cache.get(path,target,0) is None and time.monotonic()<deadline:
                    time.sleep(.01)
                self.assertIsNotNone(cache.get(path,target,0))
                other=cache.request(path,.2,3)
                deadline=time.monotonic()+8
                while cache.get(path,other,0) is None and time.monotonic()<deadline:
                    time.sleep(.01)
                self.assertIsNotNone(cache.get(path,other,0))
                self.assertIsNotNone(cache.get(path,target,0))
                self.assertLessEqual(cache.size,cache.budget)
            finally:
                cache.close()
            self.assertFalse(cache.thread.is_alive())


if __name__=='__main__':unittest.main()
