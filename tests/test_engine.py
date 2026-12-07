import json
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from engine import Clip, ExportSettings, build_export, direct_gpu_eligible, estimate_mb, export_duration, probe, split_at, cut_clip, paste_clip, tool, source_dimensions, linked_dimensions, resolution_presets, crop_pixels, cropped_dimensions, FULL_CROP

class EngineTests(unittest.TestCase):
    def test_crop_geometry_and_export(self):
        c=Clip('wide.mp4',10,0,10,True,3440,1440,'h264','yuv420p','1:1')
        crop=(.25,.125,.75,.875)
        self.assertEqual(crop_pixels(c,crop),(860,180,1720,1080))
        self.assertEqual(cropped_dimensions(c,crop),(1720,1080))
        self.assertEqual(dict(resolution_presets(c,crop))['Crop size'],(1720,1080))
        self.assertEqual(dict(resolution_presets(c,crop))['50%'],(860,540))
        self.assertEqual(cropped_dimensions(c,FULL_CROP),(3440,1440))
        self.assertEqual(crop_pixels(replace(c,width=1080,height=1920,rotation=90),crop),(480,136,960,808))
        settings=replace(ExportSettings(),width=860,height=540,crop=crop)
        self.assertFalse(direct_gpu_eligible([c],settings))
        args=build_export([c],settings,'output.mp4',direct_gpu=True)
        self.assertIn('crop=1720:1080:860:180:exact=1,scale=860:540',args[args.index('-filter_complex')+1])
        self.assertNotIn('-hwaccel',args)
        with self.assertRaises(ValueError):replace(settings,crop=(.8,0,.2,1)).validate()
    def test_real_crop_export(self):
        with tempfile.TemporaryDirectory() as root:
            source=Path(root)/'source.mp4';out=Path(root)/'out.mp4'
            ff=tool('ffmpeg')
            subprocess.run([ff,'-v','error','-y','-f','lavfi','-i',
                'color=red:size=320x180:rate=30:duration=1',
                '-vf','drawbox=x=160:y=0:w=160:h=180:color=blue:t=fill',
                '-c:v','libx264',str(source)],check=True)
            clip=probe(str(source))
            settings=ExportSettings(160,180,30,500,96,'libx264',crop=(.5,0,1,1))
            p=subprocess.run([ff,*build_export([clip],settings,str(out))],capture_output=True,text=True)
            self.assertEqual(p.returncode,0,p.stderr)
            self.assertEqual((probe(str(out)).width,probe(str(out)).height),(160,180))
            pixel=subprocess.check_output([ff,'-v','error','-i',str(out),'-frames:v','1','-vf','scale=2:2','-pix_fmt','rgb24','-f','rawvideo','-'])
            self.assertGreater(pixel[2],200);self.assertLess(pixel[0],40)
    def test_source_resolutions(self):
        c=Clip('wide.mp4',10,0,10,True,3440,1440)
        self.assertEqual(source_dimensions(c),(3440,1440))
        sizes=dict(resolution_presets(c))
        self.assertEqual(sizes['Original'],(3440,1440))
        self.assertEqual(sizes['50%'],(1720,720))
        self.assertEqual(sizes['75%'],(2580,1080))
        self.assertEqual(sizes['480p short edge'],(1146,480))
        self.assertIn((1720,720),sizes.values())
        self.assertEqual(linked_dimensions(1920,'width',16/9),(1920,1080))
        self.assertEqual(linked_dimensions(720,'height',16/9),(1280,720))
        self.assertEqual(linked_dimensions(8192,'height',16/9),(8192,4608))
        p=replace(c,width=1080,height=1920)
        self.assertEqual(dict(resolution_presets(p))['50%'],(540,960))
        self.assertEqual(source_dimensions(replace(p,rotation=90)),(1920,1080))
        self.assertEqual(source_dimensions(replace(c,width=720,height=480,sar='8:9')),(640,480))
        for _,(w,h) in resolution_presets(c):
            self.assertEqual(w%2,0);self.assertEqual(h%2,0)
            self.assertLessEqual(abs(w/h-3440/1440),.01)
    def test_cut(self):
        clip=Clip('a.mp4',10,0,10,True)
        clips,i=split_at([clip],3)
        self.assertEqual(i,1);self.assertEqual([(c.start,c.end) for c in clips],[(0,3),(3,10)])
        self.assertAlmostEqual(estimate_mb(clips,ExportSettings()),4.535)
    def test_clipboard_insert(self):
        a=Clip('a.mp4',20,3,13,True)
        b=Clip('b.mp4',9,2,5,False)
        c=Clip('c.mp4',10,0,4,True)
        out,item,i,head=cut_clip([a,b,c],1,12)
        self.assertEqual((out,item,i,head),([a,c],b,1,10))
        out,i,head=paste_clip(out,item,4)
        self.assertEqual((i,head),(1,4))
        self.assertEqual(out,[a.trim(3,7),b,a.trim(7,13),c])
        self.assertEqual(sum(x.length for x in out),17)
        for pos,expected in [(0,[b,a,c]),(10,[a,b,c]),(14,[a,c,b]),(100,[a,c,b])]:
            self.assertEqual(paste_clip([a,c],b,pos)[0],expected)
        self.assertEqual(paste_clip([],b,0),([b],0,0))
        self.assertEqual(cut_clip([b],0,1),([],b,-1,0))
        self.assertEqual(cut_clip([a,b,c],1,15)[3],12)
        self.assertEqual(cut_clip([a,b,c],1,4)[3],4)
        self.assertEqual(len(paste_clip([a,c],b,10-1e-9)[0]),3)
    def test_nvenc_args(self):
        a=build_export([Clip('source.mp4',10,2,4,True)],ExportSettings(), 'output.mp4')
        for k,v in [('-c:v','h264_nvenc'),('-rc','cbr'),('-b:v','3500k'),('-maxrate','3500k'),('-minrate','3500k'),('-bufsize','7000k')]:self.assertEqual(a[a.index(k)+1],v)
        self.assertIn('scale=1280:720',a[a.index('-filter_complex')+1])
    def test_vendor_encoder_args(self):
        for encoder in ('h264_amf','h264_qsv','h264_nvenc','libx264'):
            a=build_export([Clip('source.mp4',5,0,2,True)],replace(ExportSettings(),encoder=encoder),'out.mp4')
            self.assertEqual(a[a.index('-c:v')+1],encoder)
            self.assertEqual(a[a.index('-b:v')+1],'3500k')
            self.assertEqual(a[a.index('-maxrate')+1],'3500k')
            if encoder in ('h264_nvenc','h264_amf'):self.assertEqual(a[a.index('-rc')+1],'cbr')
    def test_gpu_direct(self):
        c=Clip('capture.mp4',10,2,4,True,1920,1080,'h264','yuv420p','1:1')
        s=ExportSettings()
        self.assertTrue(direct_gpu_eligible([c],s))
        a=build_export([c],s,'output.mp4',direct_gpu=True)
        graph=a[a.index('-filter_complex')+1]
        self.assertEqual(a[a.index('-hwaccel_output_format')+1],'cuda')
        self.assertIn('scale_cuda=1280:720:format=nv12',graph)
        self.assertNotIn('hwdownload',graph);self.assertNotIn('concat=',graph)
        self.assertNotIn('-pix_fmt',a)
        for clips in ([c,c],[Clip('portrait.mp4',10,2,4,True,1080,1920,'h264','yuv420p','1:1')]):
            self.assertFalse(direct_gpu_eligible(clips,s))
            self.assertNotIn('-hwaccel',build_export(clips,s,'output.mp4',direct_gpu=True))
    def test_concat_mixed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);first=root/'first.mp4';second=root/'second.mp4';out=root/'out.mp4'
            ff=tool('ffmpeg')
            def run(args):
                r=subprocess.run([ff,'-hide_banner','-loglevel','error','-y',*args],capture_output=True,text=True)
                self.assertEqual(r.returncode,0,r.stderr)
            run(['-f','lavfi','-i','testsrc2=size=320x180:rate=30:duration=2','-f','lavfi','-i','sine=frequency=440:duration=2','-c:v','libx264','-c:a','aac',str(first)])
            run(['-f','lavfi','-i','color=blue:size=160x240:rate=24:duration=2','-c:v','libx264',str(second)])
            a,b=probe(str(first)),probe(str(second));self.assertTrue(a.has_audio);self.assertFalse(b.has_audio)
            clips=[a.trim(.25,1.25),b.trim(.5,1.5),a.trim(1.5,1.75)]
            s=ExportSettings(320,180,30,500,96,'libx264');args=build_export(clips,s,str(out))
            r=subprocess.run([ff,*args],capture_output=True,text=True);self.assertEqual(r.returncode,0,r.stderr)
            meta=json.loads(subprocess.check_output([tool('ffprobe'),'-v','error','-show_streams','-show_format','-of','json',str(out)]));v=next(x for x in meta['streams'] if x['codec_type']=='video');self.assertEqual((v['width'],v['height']),(320,180));self.assertEqual(v['r_frame_rate'],'30/1');self.assertTrue(any(x['codec_type']=='audio' for x in meta['streams']));self.assertAlmostEqual(float(meta['format']['duration']),export_duration(clips,30),delta=.08)
            self.assertEqual(int(v['nb_frames']),round(export_duration(clips,30)*30))
            # Single input bypasses concat without changing duration or A/V.
            single=root/'single.mp4'
            run(build_export([a.trim(.25,1.25)],s,str(single)))
            self.assertAlmostEqual(probe(str(single)).duration,1,delta=.04)
if __name__=='__main__':unittest.main()
