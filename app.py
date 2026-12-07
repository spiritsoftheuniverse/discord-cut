from __future__ import annotations
import json
import os
import sys
import threading
import time
from bisect import bisect_right
from dataclasses import asdict
from pathlib import Path
# Keep video playback independent of FFmpeg export's CUDA context.
# Qt documents this compatibility switch for broken hardware textures.
os.environ.setdefault('QT_DISABLE_HW_TEXTURES_CONVERSION','1')
from PySide6.QtCore import Qt, QUrl, QProcess, QRectF, Signal, QTimer, QPointF, QSettings, QStandardPaths
from PySide6.QtGui import QColor, QPainter, QPen, QFont, QKeySequence, QShortcut, QImage, QIcon, QPixmap, QPolygonF
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFileDialog, QMessageBox, QScrollArea, QComboBox, QSpinBox, QDoubleSpinBox, QSlider, QProgressBar,
    QFrame, QSizePolicy, QStackedWidget, QToolButton)
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput, QVideoSink
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6 import QtSvg  # ensure SVG icon support in frozen Windows builds
from engine import Clip, ExportSettings, build_export, direct_gpu_eligible, export_duration, estimate_mb, probe, split_at, cut_clip, paste_clip, tool, ENCODERS, detect_encoders, source_dimensions, resolution_presets, linked_dimensions, even_dimension, FULL_CROP, cropped_dimensions, validate_crop
from scrub_cache import ScrubCache


APP_NAME = 'Quick Clip Editor'

def video_icon():
    # Scalable film/play icon with no external asset dependency.
    icon=QIcon()
    for size in (16,24,32,48,64,128,256):
        pix=QPixmap(size,size);pix.fill(Qt.GlobalColor.transparent)
        p=QPainter(pix);p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(size/64,size/64)
        p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor('#16b9df'))
        p.drawRoundedRect(QRectF(3,3,58,58),13,13)
        p.setBrush(QColor('#102b42'));p.drawRoundedRect(QRectF(10,15,44,34),5,5)
        p.setBrush(QColor('#effcff'))
        p.drawPolygon(QPolygonF([QPointF(27,22),QPointF(27,42),QPointF(43,32)]))
        for x in (15,25,35,45):
            p.drawRoundedRect(QRectF(x,18,4,3),1,1)
            p.drawRoundedRect(QRectF(x,43,4,3),1,1)
        p.end();icon.addPixmap(pix)
    return icon

def timecode(t):
    t=max(0,t); return f'{int(t//60):02d}:{t%60:06.3f}'


class Timeline(QWidget):
    seek = Signal(float)
    seek_finished = Signal(float)
    selected = Signal(int)
    edit = Signal(object, int)
    files = Signal(list)
    def __init__(self):
        super().__init__(); self.clips=[]; self.playhead=0.; self.index=-1; self.scale=90.; self.drag=None
        self.setMinimumHeight(116); self.setAcceptDrops(True); self.setMouseTracking(True)
    def set_data(self, clips, index):
        self.clips=list(clips); self.index=index; self.resize_timeline(); self.update()
    def resize_timeline(self):
        self.setMinimumWidth(max(600, int(24+sum(c.length for c in self.clips)*self.scale)))
    def spans(self):
        x=12.
        for i,c in enumerate(self.clips):
            w=c.length*self.scale; yield i,c,x,w; x+=w
    def paintEvent(self, e):
        p=QPainter(self); p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(),QColor('#141821')); p.setFont(QFont('Segoe UI',9))
        step=next((s for s in [.25,.5,1,2,5,10,15,30,60,120,300,600] if s*self.scale>=65),600)
        start=max(0,int((e.rect().left()-12)/(step*self.scale)))
        for i in range(start,int((e.rect().right()-12)/(step*self.scale))+2):
            x=12+i*step*self.scale; p.setPen(QColor('#596576')); p.drawLine(int(x),20,int(x),29)
            p.drawText(int(x)+3,16,timecode(i*step)[:-4])
        if not self.clips:
            p.setPen(QColor('#91a0b3')); p.drawText(QRectF(12,32,self.width()-24,67),Qt.AlignmentFlag.AlignCenter,'Drop videos here  •  then scrub, slice and drag to rearrange')
        colors=['#244d66','#3b456f','#385d54','#69495d']
        for i,c,x,w in self.spans():
            if x+w<e.rect().left() or x>e.rect().right():continue
            rect=QRectF(x,32,max(1,w-2),69); p.setPen(QPen(QColor('#8be0ff' if i==self.index else '#566476'),2 if i==self.index else 1)); p.setBrush(QColor(colors[i%4])); p.drawRoundedRect(rect,4,4)
            if w>24:
                p.save(); p.setClipRect(rect.adjusted(7,0,-6,0)); p.setPen(QColor('#f2f6fa'))
                p.drawText(int(x+10),53,f'{i+1:02d}  {c.name}'); p.setPen(QColor('#c8d5e1')); p.drawText(int(x+10),75,f'{timecode(c.start)} – {timecode(c.end)}'); p.restore()
                p.setPen(QPen(QColor('#bac8d8'),2)); p.drawLine(int(x+4),79,int(x+4),92); p.drawLine(int(x+w-6),79,int(x+w-6),92)
        if self.drag and self.drag[0]=='move' and abs(self.drag[3]-self.drag[2])>5:
            x=self.drag[3]; p.setPen(QPen(QColor('#70e3b8'),2)); p.drawLine(int(x),30,int(x),105)
        x=12+self.playhead*self.scale; p.setPen(QPen(QColor('#ffce70'),2)); p.drawLine(int(x),24,int(x),110); p.setBrush(QColor('#ffce70')); p.drawEllipse(QRectF(x-4,21,8,8)); p.end()
    def position(self,x): return max(0.,min(sum(c.length for c in self.clips),(x-12)/self.scale))
    def mousePressEvent(self,e):
        if e.button()!=Qt.MouseButton.LeftButton:return
        x=e.position().x(); y=e.position().y()
        if y<30: self.drag=('seek',); self.seek.emit(self.position(x)); return
        for i,c,a,w in self.spans():
            if a<=x<=a+w:
                self.selected.emit(i)
                mode='left' if w>24 and x-a<7 else 'right' if w>24 and a+w-x<7 else 'move'
                self.drag=(mode,i,x,x,c); self.seek.emit(self.position(x)); return
        self.drag=('seek',); self.seek.emit(self.position(x))
    def mouseMoveEvent(self,e):
        x=e.position().x()
        if self.drag:
            if self.drag[0]=='seek':self.seek.emit(self.position(x));return
            mode,i,origin,_,c=self.drag; self.drag=(mode,i,origin,x,c); self.update(); return
        edge=any(w>24 and (abs(x-a)<7 or abs(x-a-w)<7) for _,_,a,w in self.spans())
        self.setCursor(Qt.CursorShape.SizeHorCursor if edge and e.position().y()>30 else Qt.CursorShape.ArrowCursor)
    def mouseReleaseEvent(self,e):
        if not self.drag:return
        d=self.drag;self.drag=None;self.update()
        if d[0]=='seek':self.seek_finished.emit(self.position(e.position().x()));return
        mode,i,origin,x,c=d
        if abs(x-origin)<5:self.seek_finished.emit(self.position(origin));return
        out=list(self.clips)
        if mode=='move':
            insert=sum(1 for j,_,a,w in self.spans() if j!=i and x>a+w/2)
            item=out.pop(i);out.insert(insert,item)
            if insert!=i:self.edit.emit(out,insert)
            else:self.seek_finished.emit(self.playhead)
        else:
            delta=(x-origin)/self.scale
            if mode=='left':out[i]=c.trim(max(0,min(c.end-.025,c.start+delta)),c.end)
            else:out[i]=c.trim(c.start,max(c.start+.025,min(c.duration,c.end+delta)))
            self.edit.emit(out,i)
    def dragEnterEvent(self,e):
        if e.mimeData().hasUrls():e.acceptProposedAction()
    def dropEvent(self,e):
        self.files.emit([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]); e.acceptProposedAction()


class PreviewFrame(QWidget):
    """Aspect-fit image with a non-destructive, normalized crop overlay."""
    crop_changed=Signal(object)
    crop_started=Signal()
    def __init__(self):
        super().__init__();self.image=QImage();self.aspect=None;self.message='Drop a video to preview'
        self.crop=FULL_CROP;self.crop_edit=False;self.crop_drag=None
        self.setMouseTracking(True)
    def image_rect(self):
        if self.image.isNull() or self.height()<=0 or self.width()<=0:return QRectF()
        aspect=self.aspect or self.image.width()/max(1,self.image.height())
        w=min(float(self.width()),self.height()*aspect);h=w/aspect
        return QRectF((self.width()-w)/2,(self.height()-h)/2,w,h)
    def crop_rect(self,target):
        l,t,r,b=self.crop
        return QRectF(target.x()+l*target.width(),target.y()+t*target.height(),
                      (r-l)*target.width(),(b-t)*target.height())
    def set_crop(self,crop,editing=None):
        self.crop=tuple(crop)
        if editing is not None:
            self.crop_edit=editing;self.crop_drag=None;self.unsetCursor()
        self.update()
    def handle_at(self,pos):
        target=self.image_rect()
        if target.isEmpty():return ''
        rect=self.crop_rect(target)
        x,y=pos.x(),pos.y();margin=12
        if not rect.adjusted(-margin,-margin,margin,margin).contains(pos):return ''
        h='l' if abs(x-rect.left())<=margin else 'r' if abs(x-rect.right())<=margin else ''
        v='t' if abs(y-rect.top())<=margin else 'b' if abs(y-rect.bottom())<=margin else ''
        return h+v or ('move' if rect.contains(pos) else '')
    def mousePressEvent(self,e):
        if self.crop_edit and e.button()==Qt.MouseButton.LeftButton:
            mode=self.handle_at(e.position())
            if mode:
                self.crop_started.emit();self.crop_drag=(mode,e.position(),self.crop);e.accept();return
        super().mousePressEvent(e)
    def mouseMoveEvent(self,e):
        if not self.crop_edit:return
        if self.crop_drag is None:
            mode=self.handle_at(e.position())
            cursor={'l':Qt.CursorShape.SizeHorCursor,'r':Qt.CursorShape.SizeHorCursor,
                    't':Qt.CursorShape.SizeVerCursor,'b':Qt.CursorShape.SizeVerCursor,
                    'lt':Qt.CursorShape.SizeFDiagCursor,'rb':Qt.CursorShape.SizeFDiagCursor,
                    'lb':Qt.CursorShape.SizeBDiagCursor,'rt':Qt.CursorShape.SizeBDiagCursor,
                    'move':Qt.CursorShape.SizeAllCursor}.get(mode,Qt.CursorShape.ArrowCursor)
            self.setCursor(cursor);return
        mode,origin,old=self.crop_drag
        target=self.image_rect()
        if target.isEmpty():return
        dx=(e.position().x()-origin.x())/target.width()
        dy=(e.position().y()-origin.y())/target.height()
        l,t,r,b=old
        if mode=='move':
            dx=max(-l,min(1-r,dx));dy=max(-t,min(1-b,dy))
            l+=dx;r+=dx;t+=dy;b+=dy
        else:
            min_w=min(.25,max(.02,20/target.width()))
            min_h=min(.25,max(.02,20/target.height()))
            if 'l' in mode:l=max(0,min(r-min_w,l+dx))
            if 'r' in mode:r=min(1,max(l+min_w,r+dx))
            if 't' in mode:t=max(0,min(b-min_h,t+dy))
            if 'b' in mode:b=min(1,max(t+min_h,b+dy))
        self.crop=(l,t,r,b);self.update();e.accept()
    def mouseReleaseEvent(self,e):
        if self.crop_drag is not None:
            self.crop_drag=None;self.crop_changed.emit(self.crop);e.accept();return
        super().mouseReleaseEvent(e)
    def paint_crop(self,p,target):
        if not self.crop_edit and self.crop==FULL_CROP:return
        rect=self.crop_rect(target)
        # Four translucent strips leave the retained pixels unmodified.
        shade=QColor(0,0,0,155)
        for area in (QRectF(target.left(),target.top(),target.width(),rect.top()-target.top()),
                     QRectF(target.left(),rect.bottom(),target.width(),target.bottom()-rect.bottom()),
                     QRectF(target.left(),rect.top(),rect.left()-target.left(),rect.height()),
                     QRectF(rect.right(),rect.top(),target.right()-rect.right(),rect.height())):
            if not area.isEmpty():p.fillRect(area,shade)
        p.setPen(QPen(QColor('#4de3b0'),2));p.setBrush(Qt.BrushStyle.NoBrush);p.drawRect(rect)
        if self.crop_edit:
            p.setPen(QPen(QColor('#102a25'),1));p.setBrush(QColor('#d7fff1'))
            for x,y in ((rect.left(),rect.top()),(rect.center().x(),rect.top()),(rect.right(),rect.top()),
                        (rect.left(),rect.center().y()),(rect.right(),rect.center().y()),
                        (rect.left(),rect.bottom()),(rect.center().x(),rect.bottom()),(rect.right(),rect.bottom())):
                p.drawRoundedRect(QRectF(x-5,y-5,10,10),2,2)
            p.setPen(QColor('#ffffff'))
            label='Drag edges or corners · drag inside to move'
            p.drawText(target.adjusted(8,8,-8,-8),Qt.AlignmentFlag.AlignTop|Qt.AlignmentFlag.AlignHCenter,label)
    def set_image(self,image,aspect=None):
        if not image.isNull():self.image=image;self.aspect=aspect;self.message='';self.update()
    def clear(self,message='Drop a video to preview'):
        self.image=QImage();self.aspect=None;self.message=message;self.update()
    def paintEvent(self,event):
        p=QPainter(self);p.fillRect(self.rect(),QColor('#10141a'))
        if not self.image.isNull():
            target=self.image_rect()
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawImage(target,self.image)
            self.paint_crop(p,target)
        elif self.message:
            p.setPen(QColor('#aab8ca'));p.drawText(self.rect(),Qt.AlignmentFlag.AlignCenter,self.message)
        p.end()


class PlaybackOverlay(QWidget):
    """Paint only the crop mask, never map or copy a decoded video frame."""
    def __init__(self,parent):
        super().__init__(parent);self.crop=FULL_CROP;self.aspect=16/9
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.hide()
    def configure(self,crop,aspect):
        self.crop=tuple(crop);self.aspect=aspect or 16/9
        self.setVisible(self.crop!=FULL_CROP);self.raise_();self.update()
    def paintEvent(self,event):
        if self.crop==FULL_CROP:return
        w=min(float(self.width()),self.height()*self.aspect);h=w/self.aspect
        target=QRectF((self.width()-w)/2,(self.height()-h)/2,w,h)
        l,t,r,b=self.crop
        rect=QRectF(target.left()+l*w,target.top()+t*h,(r-l)*w,(b-t)*h)
        p=QPainter(self);shade=QColor(0,0,0,155)
        for area in (QRectF(target.left(),target.top(),w,rect.top()-target.top()),
                     QRectF(target.left(),rect.bottom(),w,target.bottom()-rect.bottom()),
                     QRectF(target.left(),rect.top(),rect.left()-target.left(),rect.height()),
                     QRectF(rect.right(),rect.top(),target.right()-rect.right(),rect.height())):
            if not area.isEmpty():p.fillRect(area,shade)
        p.setPen(QPen(QColor('#4de3b0'),2));p.setBrush(Qt.BrushStyle.NoBrush);p.drawRect(rect);p.end()


class PlaybackSurface(QWidget):
    """Native Qt video output plus lightweight sibling crop overlay."""
    def __init__(self):
        super().__init__()
        self.video=QVideoWidget(self);self.overlay=PlaybackOverlay(self)
    def resizeEvent(self,event):
        self.video.setGeometry(self.rect());self.overlay.setGeometry(self.rect());self.overlay.raise_()
        super().resizeEvent(event)


class StillDecoder:
    """At most one FFmpeg process. Superseded seeks cannot publish old frames."""
    def __init__(self,owner,deliver,failed):
        self.owner=owner;self.deliver=deliver;self.failed=failed
        self.proc=None;self.wanted=None;self.running=None
    def request(self,path,ms,duration):
        job=(path,ms,duration)
        self.wanted=job
        if self.proc is None:self.start()
        # Do not kill and respawn on every mouse event. The newest job wins.
    def clear(self):
        self.wanted=None
        if self.proc:self.proc.kill()
    def start(self):
        if self.wanted is None or self.proc is not None:return
        self.running=self.wanted
        path,ms,duration=self.running
        # Seek slightly inside the source at EOF. Preserve aspect ratio and
        # cap the display frame before it ever crosses the process boundary.
        t=max(0.,min(ms/1000,max(0.,duration-.05)))
        try:exe=tool('ffmpeg')
        except Exception as e:self.wanted=None;self.failed(str(e));return
        p=QProcess(self.owner);self.proc=p
        p.finished.connect(lambda code,status:self.done(p,code))
        p.errorOccurred.connect(lambda error:self.done(p,-1) if error==QProcess.ProcessError.FailedToStart else None)
        p.start(exe,['-hide_banner','-nostdin','-loglevel','error','-ss',f'{t:.6f}','-i',path,
                     '-map','0:v:0','-an','-sn','-frames:v','1','-vf',
                     'scale=960:540:force_original_aspect_ratio=decrease:force_divisible_by=2',
                     '-threads','1','-c:v','png','-pix_fmt','rgb24','-f','image2pipe','pipe:1'])
    def done(self,p,code):
        if p is not self.proc:return
        data=bytes(p.readAllStandardOutput());error=bytes(p.readAllStandardError()).decode('utf-8','replace')
        job=self.running;self.proc=None;self.running=None;p.deleteLater()
        if job==self.wanted:
            self.wanted=None
            image=QImage.fromData(data)
            if code==0 and not image.isNull():self.deliver(image)
            else:self.failed(error.strip() or 'No preview frame returned.')
        if self.wanted is not None:self.start()


class Editor(QMainWindow):
    encoders_ready=Signal(object,object)
    def __init__(self):
        super().__init__(); self.setWindowTitle(APP_NAME);self.setWindowIcon(QApplication.windowIcon()); self.resize(1200,760); self.setAcceptDrops(True)
        self.clips=[]; self.timeline_offsets=[0.]; self.index=-1; self.head=0.; self.undo=[];self.redo=[];self.clipboard=None; self.crop=FULL_CROP; self.preferences=QSettings('QuickClipEditor','QuickClipEditor'); self.preview_index=-1; self.pending=None;self.playing=False;self.seeking=False;self.proc=None;self.log='';self.progress_buf='';self.output=None;self.temp_output=None;self.cancelled=False
        central=QWidget(); central.setObjectName('editorRoot');self.setCentralWidget(central);root=QVBoxLayout(central);root.setContentsMargins(18,14,18,14);root.setSpacing(12)
        bar=QHBoxLayout(); title=QLabel('QUICK CLIP EDITOR');title.setObjectName('title');bar.addWidget(title);bar.addStretch();
        for label,fn in [('Add videos',self.add_dialog),('Open project',self.open_project),('Save project',self.save_project)]:bar.addWidget(self.button(label,fn))
        root.addLayout(bar)
        middle=QHBoxLayout();root.addLayout(middle,1)
        self.preview=QStackedWidget();self.preview.setMinimumSize(400,220);self.preview.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Expanding);middle.addWidget(self.preview,1)
        self.still=PreviewFrame();self.still.crop_changed.connect(self.change_crop);self.still.crop_started.connect(self.pause);self.playback_surface=PlaybackSurface();self.video=self.playback_surface.video;self.preview.addWidget(self.still);self.preview.addWidget(self.playback_surface)
        self.player=QMediaPlayer(self);self.audio=QAudioOutput(self);self.audio.setVolume(.65);self.player.setAudioOutput(self.audio)
        self.safe_preview=os.environ.get('DISCORD_CUT_SAFE_PREVIEW','0')=='1'
        if self.safe_preview:
            self.sink=QVideoSink(self);self.player.setVideoSink(self.sink)
        else:
            self.player.setVideoOutput(self.video);self.sink=self.video.videoSink()
        self.priming=False;self.prime_timeout=QTimer(self)
        self.first_frame_timer=QTimer(self);self.first_frame_timer.setSingleShot(True);self.first_frame_timer.timeout.connect(self.prime_preview)
        self.prime_timeout.setSingleShot(True);self.prime_timeout.timeout.connect(self.finish_prime)
        self.sink.videoFrameChanged.connect(self.preview_frame)
        self.still_decoder=StillDecoder(self,self.show_still,self.still_error)
        self.preview.setCurrentWidget(self.still)
        # Still decoder only handles paused scrubbing. Playback continues
        # through Qt's video surface unless explicit safe mode is selected.
        self.scrub_cache=None;self.scrubbing=False;self.scrub_target=None;self.shown_sample=None
        self.scrub_timer=QTimer(self);self.scrub_timer.setInterval(16)
        self.scrub_timer.timeout.connect(self.paint_scrub)
        self.seek_timer=QTimer(self);self.seek_timer.setSingleShot(True);self.seek_timer.setInterval(16)
        self.seek_timer.timeout.connect(self.flush_seek);self.queued_seek=None
        self.player.positionChanged.connect(self.position_changed);self.player.mediaStatusChanged.connect(self.media_status);self.player.errorOccurred.connect(self.preview_error)
        self.playback_timer=QTimer(self);self.playback_timer.setTimerType(Qt.TimerType.PreciseTimer);self.playback_timer.setInterval(16);self.playback_timer.timeout.connect(self.playback_tick)
        self.clock_ms=0;self.clock_at=time.monotonic();self.clock_frame_at=0.;self.clock_frame_ms=None;self.eof_pending=False;self.seek_guard_until=0.;self.playback_goal=None
        sidebar=QFrame();sidebar.setObjectName('panel');sidebar.setFixedWidth(300); side=QVBoxLayout(sidebar);side.setContentsMargins(16,14,16,14);middle.addWidget(sidebar)
        lab=QLabel('EXPORT');lab.setObjectName('section');side.addWidget(lab)
        crop_row=QHBoxLayout()
        self.crop_button=self.button('Crop video',self.toggle_crop);self.crop_button.setCheckable(True)
        self.crop_button.setToolTip('Show draggable crop handles on the video. Original files are unchanged.')
        self.crop_reset=self.button('Reset crop',self.reset_crop)
        crop_row.addWidget(self.crop_button,1);crop_row.addWidget(self.crop_reset);side.addLayout(crop_row)
        self.crop_info=QLabel('Full video');side.addWidget(self.crop_info)
        self.res=QComboBox();side.addWidget(QLabel('Resolution'));side.addWidget(self.res)
        self.res_reference=None;self.res_initialized=False;self.lock_ratio=1280/720;self.changing_dims=False
        dims=QHBoxLayout();self.width_box=self.spin(16,8192,1280,2);self.height_box=self.spin(16,8192,720,2)
        for box in (self.width_box,self.height_box):
            box.setKeyboardTracking(False);box.setMinimumWidth(75)
        self.width_box.setToolTip('Output width in pixels');self.height_box.setToolTip('Output height in pixels')
        dims.addWidget(self.width_box,1);dims.addWidget(QLabel('×'));dims.addWidget(self.height_box,1)
        self.ratio_link=QToolButton();self.ratio_link.setCheckable(True);self.ratio_link.setChecked(True)
        self.ratio_link.setText('Linked');self.ratio_link.setIcon(QIcon(str(Path(__file__).resolve().parent/'ui'/'link.svg')));self.ratio_link.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon);self.ratio_link.setToolTip('Keep aspect ratio when editing either dimension')
        dims.addWidget(self.ratio_link);side.addLayout(dims)
        self.refresh_resolutions()
        self.res.currentIndexChanged.connect(self.resolution)
        self.ratio_link.toggled.connect(self.ratio_toggled)
        self.width_box.valueChanged.connect(lambda v:self.dimension_changed('width',v))
        self.height_box.valueChanged.connect(lambda v:self.dimension_changed('height',v))
        self.fps=QComboBox();self.fps.addItems(['24','30','60','120']);self.fps.setCurrentText('60');self.field(side,'Frame rate',self.fps)
        self.bitrate=self.spin(100,100000,3500,100);self.bitrate.setSuffix(' kb/s');self.field(side,'Video CBR',self.bitrate)
        self.audio_rate=self.spin(32,512,128,16);self.audio_rate.setSuffix(' kb/s');self.field(side,'AAC audio',self.audio_rate)
        self.encoder=QComboBox();self.encoder.addItem('Detecting encoders…',None);self.encoder.setEnabled(False)
        self.encoder_checked=False;self.requested_encoder=None
        self.field(side,'Encoder',self.encoder)
        self.preset=QComboBox();self.preset.addItems(['p1','p2','p3','p4','p5','p6','p7']);self.preset.setCurrentText('p4');self.field(side,'Speed / quality',self.preset)
        self.estimate=QLabel();self.estimate.setWordWrap(True);side.addWidget(self.estimate);side.addStretch()
        self.render=self.button('Render MP4',self.export);self.render.setObjectName('primary');side.addWidget(self.render)
        self.progress=QProgressBar();self.progress.setRange(0,1000);self.progress.setValue(0);self.progress.hide();side.addWidget(self.progress)
        self.cancel=self.button('Cancel render',self.cancel_export);self.cancel.hide();side.addWidget(self.cancel)
        for w in [self.bitrate,self.audio_rate]:w.valueChanged.connect(self.update_info)
        for w in [self.fps,self.encoder,self.preset]:w.currentTextChanged.connect(self.update_info)
        transport=QHBoxLayout();self.play=self.button('▶ Play',self.toggle);transport.addWidget(self.play);self.clock=QLabel('00:00.000 / 00:00.000');transport.addWidget(self.clock);transport.addStretch();transport.addWidget(QLabel('Zoom'));zoom=QSlider(Qt.Orientation.Horizontal);zoom.setRange(15,240);zoom.setValue(90);zoom.setFixedWidth(125);transport.addWidget(zoom);root.addLayout(transport)
        self.timeline=Timeline();self.timeline.seek.connect(self.queue_seek);self.timeline.seek_finished.connect(self.seek);self.timeline.selected.connect(self.select);self.timeline.edit.connect(self.apply_edit);self.timeline.files.connect(self.add_files);zoom.valueChanged.connect(self.zoom)
        scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setWidget(self.timeline);scroll.setFixedHeight(135);root.addWidget(scroll);self.scroll=scroll
        edit=QHBoxLayout();edit.addWidget(self.button('Slice [S]',self.slice));self.cut_button=self.button('Cut [Ctrl+X]',self.cut);self.cut_button.setToolTip('Remove the selected clip and save it for insertion elsewhere.');edit.addWidget(self.cut_button);self.paste_button=self.button('Paste [Ctrl+V]',self.paste);self.paste_button.setToolTip('Insert the cut clip at the playhead, splitting the destination if needed.');edit.addWidget(self.paste_button);edit.addWidget(self.button('Delete clip',self.delete));edit.addWidget(self.button('Undo',self.do_undo));edit.addWidget(self.button('Redo',self.do_redo));edit.addStretch();self.info=QLabel('Drag edges to trim • drag clip body to reorder');edit.addWidget(self.info);root.addLayout(edit)
        self.status=QLabel('Drop a video or click Add videos.');self.status.setWordWrap(True);root.addWidget(self.status)
        for key,fn in [('S',self.slice),('Ctrl+X',self.cut),('Ctrl+V',self.paste),('Delete',self.delete),('Space',self.toggle),('Ctrl+Z',self.do_undo),('Ctrl+Y',self.do_redo),('Ctrl+O',self.add_dialog)]:
            shortcut=QShortcut(QKeySequence(key),self);shortcut.activated.connect(fn)
        self.update_info()
        self.encoders_ready.connect(self.apply_encoders)
        threading.Thread(target=self.check_encoders,name='encoder-probe',daemon=True).start()
    def check_encoders(self):
        try:available,failed=detect_encoders()
        except Exception as e:available,failed=[],{'FFmpeg':str(e)}
        self.encoders_ready.emit(available,failed)
    def apply_encoders(self,available,failed):
        self.encoder.blockSignals(True);self.encoder.clear()
        for name in available:self.encoder.addItem(ENCODERS[name]+' (H.264)',name)
        if not available:self.encoder.addItem('No usable H.264 encoder',None)
        if self.requested_encoder in available:self.encoder.setCurrentIndex(available.index(self.requested_encoder))
        self.encoder.blockSignals(False);self.encoder_checked=True;self.encoder.setEnabled(bool(available))
        self.encoder.setToolTip('\n'.join(f'{ENCODERS.get(k,k)}: {v}' for k,v in failed.items()) or 'All supported encoders passed their device tests.')
        if not available:self.status.setText('No H.264 encoder could initialize. Check FFmpeg and GPU drivers.')
        elif self.requested_encoder and self.requested_encoder not in available:self.status.setText('Saved encoder unavailable; selected '+self.encoder.currentText()+'.')
        self.update_info()
    def button(self,text,fn):
        b=QPushButton(text);b.clicked.connect(fn);return b
    def spin(self,lo,hi,v,step):
        b=QSpinBox();b.setRange(lo,hi);b.setSingleStep(step);b.setValue(v);return b
    def field(self,layout,name,w):
        row=QHBoxLayout();row.addWidget(QLabel(name));row.addStretch();row.addWidget(w);layout.addLayout(row)
    def refresh_resolutions(self,initialize=False,adapt=False):
        # A single canvas for the project, referenced to the first timeline
        # source. Scrubbing never changes export settings.
        clip=self.clips[0] if self.clips else None
        geometry=cropped_dimensions(clip,self.crop)
        if self.res_reference==geometry and not initialize and not adapt:return
        previous=self.res_reference
        self.res_reference=geometry
        self.res.blockSignals(True);self.res.clear()
        for label,size in resolution_presets(clip,self.crop):
            self.res.addItem(f'{size[0]} × {size[1]}  ({label})',size)
        self.res.addItem('Custom',None)
        if initialize:
            self.res_initialized=True
            w,h=geometry;scale=min(1.,720/min(w,h))
            self.set_dimensions(*linked_dimensions(w*scale,'width',w/h),ratio=w/h)
        elif adapt:
            w,h=geometry
            scale=min(self.width_box.value(),self.height_box.value())/min(previous or geometry)
            self.set_dimensions(*linked_dimensions(w*scale,'width',w/h),ratio=w/h)
        self.sync_resolution_choice()
        self.res.blockSignals(False)
    def toggle_crop(self):
        editing=self.crop_button.isChecked()
        if editing:
            self.pause();self.seek(self.head)
            self.preview.setCurrentWidget(self.still)
        self.still.set_crop(self.crop,editing)
        self.crop_button.setText('Hide handles' if editing else 'Crop video')
    def change_crop(self,crop):
        self.crop=validate_crop(crop);self.still.set_crop(self.crop)
        self.playback_surface.overlay.configure(self.crop,self.preview_aspect())
        self.refresh_resolutions(adapt=True);self.update_info()
    def reset_crop(self):
        self.change_crop(FULL_CROP)
    def sync_resolution_choice(self):
        size=(self.width_box.value(),self.height_box.value())
        idx=next((i for i in range(self.res.count()-1) if tuple(self.res.itemData(i))==size),self.res.count()-1)
        blocked=self.res.blockSignals(True);self.res.setCurrentIndex(idx);self.res.blockSignals(blocked)
    def set_dimensions(self,w,h,ratio=None):
        self.changing_dims=True
        self.width_box.setValue(even_dimension(w));self.height_box.setValue(even_dimension(h))
        self.changing_dims=False
        if ratio is not None:self.lock_ratio=ratio
        self.sync_resolution_choice()
        if hasattr(self,'estimate'):self.update_info()
    def resolution(self,index):
        size=self.res.itemData(index)
        if size is not None:
            w,h=self.res_reference
            self.res_initialized=True
            self.set_dimensions(*size,ratio=w/h)
    def ratio_toggled(self,checked):
        self.ratio_link.setText('Linked' if checked else 'Unlinked')
        self.ratio_link.setIcon(QIcon(str(Path(__file__).resolve().parent/'ui'/('link.svg' if checked else 'unlink.svg'))))
        self.ratio_link.setToolTip('Keep aspect ratio' if checked else 'Edit width and height independently')
        if checked:self.lock_ratio=self.width_box.value()/self.height_box.value()
    def dimension_changed(self,axis,value):
        if self.changing_dims:return
        if self.ratio_link.isChecked():
            w,h=linked_dimensions(value,axis,self.lock_ratio)
        else:
            w,h=self.width_box.value(),self.height_box.value()
        self.res_initialized=True
        self.set_dimensions(w,h)
    def settings(self):
        return ExportSettings(self.width_box.value(),self.height_box.value(),int(self.fps.currentText()),self.bitrate.value(),self.audio_rate.value(),self.encoder.currentData() or 'libx264',self.preset.currentText(),self.crop)
    def duration(self):return self.timeline_offsets[-1]
    def update_info(self,*_):
        self.estimate.setText(f'Estimated output: {estimate_mb(self.clips,self.settings()):.1f} MB\nCBR target + audio; actual size may vary.'); self.render.setEnabled(bool(self.clips) and self.proc is None and self.encoder_checked and self.encoder.currentData() is not None);self.preset.setEnabled(self.encoder.currentData()=='h264_nvenc')
        self.clock.setText(f'{timecode(self.head)} / {timecode(self.duration())}') if hasattr(self,'clock') else None
        self.update_clipboard_buttons()
        if hasattr(self,'crop_button'):
            self.crop_button.setEnabled(bool(self.clips))
            self.crop_reset.setEnabled(self.crop!=FULL_CROP)
            if self.crop==FULL_CROP:self.crop_info.setText('Full video')
            else:
                w,h=cropped_dimensions(self.clips[0] if self.clips else None,self.crop)
                self.crop_info.setText(f'Crop: {round(w)} × {round(h)} · applied at export')
    def zoom(self,v):self.timeline.scale=v;self.timeline.resize_timeline();self.timeline.update()
    def dragEnterEvent(self,e):
        if e.mimeData().hasUrls():e.acceptProposedAction()
    def dropEvent(self,e):self.add_files([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]);e.acceptProposedAction()
    def add_dialog(self):
        files,_=QFileDialog.getOpenFileNames(self,'Add videos','','Videos (*.mp4 *.mkv *.mov *.avi *.webm *.m4v *.ts *.mts *.wmv);;All files (*)');self.add_files(files)
    def add_files(self,files):
        new=[];errors=[]
        for file in files:
            try:new.append(probe(file))
            except Exception as e:errors.append(f'{Path(file).name}: {e}')
        if new:self.apply_edit(self.clips+new,len(self.clips));self.status.setText(f'Added {len(new)} clip(s).')
        if errors:QMessageBox.warning(self,'Some files could not be opened','\n'.join(errors))
    def snapshot(self):return (list(self.clips),self.index,self.head)
    def apply_edit(self,clips,index,head=None):
        self.undo.append(self.snapshot());self.redo.clear();self.restore((list(clips),index,max(0.,min(self.head if head is None else head,sum(c.length for c in clips)))))
    def restore(self,state):
        self.pause(capture=False);self.clips,self.index,self.head=state;self.timeline_offsets=[0.]
        for clip in self.clips:self.timeline_offsets.append(self.timeline_offsets[-1]+clip.length)
        self.preview_index=-1;self.pending=None;self.refresh_resolutions(initialize=not self.res_initialized and bool(self.clips));self.timeline.set_data(self.clips,self.index);self.seek(self.head);self.update_info()
    def do_undo(self):
        if self.undo:self.redo.append(self.snapshot());self.restore(self.undo.pop())
    def do_redo(self):
        if self.redo:self.undo.append(self.snapshot());self.restore(self.redo.pop())
    def select(self,i):self.index=i;self.timeline.index=i;self.timeline.update();self.update_clipboard_buttons()
    def slice(self):
        try:clips,i=split_at(self.clips,self.head);self.apply_edit(clips,i);self.status.setText('Split at '+timecode(self.head))
        except ValueError as e:self.status.setText(str(e))
    def update_clipboard_buttons(self):
        if hasattr(self,'cut_button'):
            self.cut_button.setEnabled(0<=self.index<len(self.clips))
            self.paste_button.setEnabled(self.clipboard is not None)
    def cut(self):
        if not 0<=self.index<len(self.clips):
            self.status.setText('Select a clip to cut.');return
        try:
            clips,item,index,head=cut_clip(self.clips,self.index,self.head)
            self.clipboard=item
            self.apply_edit(clips,index,head)
            self.status.setText(f'Cut {item.name} ({timecode(item.length)}). Position the playhead and paste.')
        except ValueError as e:self.status.setText(str(e))
    def paste(self):
        if self.clipboard is None:
            self.status.setText('Cut a clip first.');return
        try:
            clips,index,head=paste_clip(self.clips,self.clipboard,self.head)
            self.apply_edit(clips,index,head)
            self.status.setText(f'Inserted {self.clipboard.name} at {timecode(head)}.')
        except ValueError as e:self.status.setText(str(e))
    def delete(self):
        if 0<=self.index<len(self.clips):
            out=list(self.clips);out.pop(self.index);self.apply_edit(out,min(self.index,len(out)-1))
    def offset(self,i):return self.timeline_offsets[i]
    def locate(self,t):
        if not self.clips:return -1,0
        i=max(0,min(len(self.clips)-1,bisect_right(self.timeline_offsets,t)-1))
        c=self.clips[i]
        return i,min(c.end,c.start+max(0,t-self.offset(i)))
    def draw_head(self,t):
        old=int(12+self.timeline.playhead*self.timeline.scale)
        self.head=max(0,min(t,self.duration()));self.timeline.playhead=self.head
        new=int(12+self.head*self.timeline.scale)
        if old!=new:
            self.timeline.update(old-6,20,13,93);self.timeline.update(new-6,20,13,93)
        label=f'{timecode(self.head)} / {timecode(self.duration())}'
        if self.clock.text()!=label:self.clock.setText(label)
    def preview_aspect(self):
        i,_=self.locate(self.head)
        if i<0:return None
        c=self.clips[i]
        if c.width<=0 or c.height<=0:return None
        sar=1.
        try:
            a,b=map(int,c.sar.split(':'))
            if a>0 and b>0:sar=a/b
        except (ValueError,TypeError):pass
        dar=c.width*sar/c.height
        return 1/dar if c.rotation%180 else dar
    def warm_scrub(self,i,pos):
        c=self.clips[i]
        if self.scrub_cache is None:
            try:self.scrub_cache=ScrubCache(tool('ffmpeg'))
            except Exception:return
        sample=self.scrub_cache.request(c.path,pos,c.duration)
        self.scrub_target=(c.path,sample)
    def paint_scrub(self):
        if self.playing or self.scrub_target is None or self.scrub_cache is None:return
        path,sample=self.scrub_target
        result=self.scrub_cache.get(path,sample,radius=3)
        if result is None:return
        index,data=result
        if self.shown_sample==(path,index):return
        image=QImage.fromData(data)
        if image.isNull():return
        self.shown_sample=(path,index)
        self.still.set_image(image,self.preview_aspect());self.preview.setCurrentWidget(self.still)
        # Continue polling for the exact cached sample if this was a nearby one.
    def queue_seek(self,t):
        if not self.scrubbing:
            if self.playing:self.pause(capture=False)
            self.first_frame_timer.stop();self.finish_prime();self.still_decoder.clear()
            self.scrubbing=True;self.shown_sample=None
            self.preview.setCurrentWidget(self.still);self.scrub_timer.start()
        self.draw_head(t);self.queued_seek=self.head
        if not self.seek_timer.isActive():self.seek_timer.start()
    def flush_seek(self):
        if self.queued_seek is None:return
        t=self.queued_seek;self.queued_seek=None
        i,pos=self.locate(t)
        if i>=0:self.warm_scrub(i,pos);self.paint_scrub()
    def end_scrub(self):
        self.scrubbing=False;self.scrub_timer.stop()
        self.scrub_target=None;self.shown_sample=None
    def show_still(self,image):
        if self.playing or self.scrubbing:return
        self.first_frame_timer.stop();self.still.set_image(image,self.preview_aspect())
        self.preview.setCurrentWidget(self.still)
        self.finish_prime()
    def still_error(self,message):
        if not self.playing and not self.scrubbing:
            print('Quick Clip Editor still preview:',message,file=sys.stderr)
            self.status.setText('Still preview: '+message[:250])
            self.prime_preview()
    def prime_preview(self):
        # On a failed still extraction, request one muted decoded frame
        # from Qt. Never advance the timeline playhead in this state.
        if self.playing or self.scrubbing or not self.clips or self.priming:return
        self.priming=True;self.audio.setMuted(True)
        self.prime_timeout.start(1500)
        if self.pending is None:self.player.play()
    def finish_prime(self):
        if not self.priming:return
        self.priming=False;self.prime_timeout.stop()
        if not self.playing:self.player.pause()
        self.audio.setMuted(False)
    def preview_frame(self,frame):
        if not frame.isValid():return
        if self.priming and not self.playing:
            image=frame.toImage()
            if not image.isNull():self.show_still(image)
        elif self.playing and self.pending is None and not self.seeking:
            # Native frames never become QImages. Keep their timestamp
            # only as a pacing hint, and never trust a stale post-seek PTS.
            pts=frame.startTime()
            pos=self.player.position()
            if pts>=0 and abs(pts/1000-pos)<=250:
                self.clock_frame_ms=pts/1000
                self.clock_frame_at=time.monotonic()
            if self.safe_preview:
                image=frame.toImage()
                if not image.isNull():self.still.set_image(image,self.preview_aspect())
    def request_still(self,i,pos):
        self.preview.setCurrentWidget(self.still)
        c=self.clips[i]
        self.still_decoder.request(c.path,round(pos*1000),c.duration)
    def seek(self,t):
        self.end_scrub();self.first_frame_timer.stop();self.finish_prime();self.seek_timer.stop();self.queued_seek=None
        self.draw_head(t);i,pos=self.locate(self.head)
        if i<0:
            if self.scrub_cache:self.scrub_cache.idle()
            self.still_decoder.clear();self.still.clear();self.preview.setCurrentWidget(self.still);self.player.stop();self.player.setSource(QUrl());return
        if not self.playing:
            self.warm_scrub(i,pos)
            self.paint_scrub()
            if self.still.image.isNull():
                self.still.clear('Loading preview…')
            self.request_still(i,pos)
        self.load_preview(i,pos)
        if not self.playing and self.still.image.isNull():self.first_frame_timer.start(500)
    def reset_playback_clock(self,ms):
        self.clock_ms=ms;self.clock_at=time.monotonic()
        self.clock_frame_at=0.;self.clock_frame_ms=None;self.eof_pending=False
        self.seek_guard_until=self.clock_at+.75
        self.playback_goal=ms
    def set_player_position(self,ms):
        self.seeking=True;self.reset_playback_clock(ms)
        try:
            # Resume an already parked decoder without another seek.
            if abs(self.player.position()-ms)>1 or self.player.mediaStatus()==QMediaPlayer.MediaStatus.EndOfMedia:
                self.player.setPosition(ms)
        finally:self.seeking=False
    def load_preview(self,i,pos):
        c=self.clips[i];url=QUrl.fromLocalFile(c.path)
        # Never request the exclusive end timestamp for a nonempty clip.
        ms=max(round(c.start*1000),min(round(pos*1000),max(0,round(c.end*1000)-1)))
        self.preview_index=i
        self.playback_surface.overlay.configure(self.crop,self.preview_aspect())
        self.reset_playback_clock(ms)
        if self.player.source()!=url:
            self.pending=(i,ms);self.player.pause();self.player.setSource(url)
        elif self.player.mediaStatus() in (QMediaPlayer.MediaStatus.LoadingMedia,QMediaPlayer.MediaStatus.NoMedia):
            self.pending=(i,ms)
        else:
            self.pending=None
            if self.playing and abs(self.player.position()-ms)>1:self.player.pause()
            self.set_player_position(ms)
        if self.playing and self.pending is None:self.player.play()
    def media_status(self,status):
        if self.pending and status in (QMediaPlayer.MediaStatus.LoadedMedia,QMediaPlayer.MediaStatus.BufferedMedia):
            i,ms=self.pending;self.pending=None
            if i==self.preview_index:
                self.set_player_position(ms)
                if self.playing or self.priming:self.player.play()
        elif status==QMediaPlayer.MediaStatus.EndOfMedia and self.playing and self.pending is None:
            # Only the timer advances the timeline. Avoid double transitions
            # caused by a terminal positionChanged followed by EndOfMedia.
            self.eof_pending=True
    def position_changed(self,ms):
        if self.pending or self.seeking or not self.playing:return
        self.clock_ms=ms;self.clock_at=time.monotonic()
    def playback_tick(self):
        if not self.playing or self.pending or self.seeking or not 0<=self.preview_index<len(self.clips):return
        now=time.monotonic();pos=self.player.position()
        if pos!=self.clock_ms:
            self.clock_ms=pos;self.clock_at=now
        if self.playback_goal is not None:
            # Old decoded frames can still arrive just after a seek.
            c=self.clips[self.preview_index]
            if abs(pos-self.playback_goal)>100:
                if now<self.seek_guard_until:return
                if not c.start-.05<=pos/1000<=c.end+.05:
                    self.pause();self.status.setText('Preview seek did not reach the selected clip. Try playing again.');return
            self.playback_goal=None
        state=self.player.playbackState()
        status=self.player.mediaStatus()
        ended=self.eof_pending and status==QMediaPlayer.MediaStatus.EndOfMedia
        if not ended and state!=QMediaPlayer.PlaybackState.PlayingState:return
        t=pos/1000
        c=self.clips[self.preview_index]
        # The video PTS may be newer than Qt's coarse position signal.
        # Use it only while frames are actively arriving and near the
        # current media clock. Never use interpolation to trigger a cut.
        if self.clock_frame_ms is not None and now-self.clock_frame_at<.12 and abs(self.clock_frame_ms-pos)<250:
            t=max(t,min(self.clock_frame_ms,pos+40)/1000)
        while ended or t>=c.end-.002:
            i=self.preview_index+1
            if i>=len(self.clips):
                self.eof_pending=False;self.draw_head(self.duration());self.pause();return
            nxt=self.clips[i]
            if not ended and nxt.path==c.path and abs(nxt.start-c.end)<=.001:
                # Adjacent slices of the same recording require no decoder
                # reset, seek, audio restart, or FFmpeg process.
                self.preview_index=i;c=nxt
                continue
            self.eof_pending=False
            self.draw_head(self.offset(i));self.load_preview(i,nxt.start);return
        if t>=c.start-.05:
            # Smooth only the ruler; audio/video remain Qt-clocked. Limit
            # prediction to one short position interval and stop on stalls.
            visual=t
            if status in (QMediaPlayer.MediaStatus.LoadedMedia,QMediaPlayer.MediaStatus.BufferedMedia) and now-self.clock_at<.1:
                visual=max(visual,(self.clock_ms+min(80,(now-self.clock_at)*1000))/1000)
            self.draw_head(max(self.head,self.offset(self.preview_index)+max(0,min(c.length,visual-c.start))))
    def preview_error(self,err,message):
        if err!=QMediaPlayer.Error.NoError:self.pause();self.status.setText('Playback error. Paused FFmpeg preview and export remain available: '+message)
    def toggle(self):
        if self.playing:self.pause();return
        if not self.clips:return
        start=0. if self.head>=self.duration()-.001 else self.head
        self.end_scrub();self.first_frame_timer.stop();self.finish_prime();self.still_decoder.clear();self.playing=True;self.play.setText('❚❚ Pause')
        if self.scrub_cache:self.scrub_cache.idle()
        self.preview.setCurrentWidget(self.still if self.safe_preview else self.playback_surface)
        self.seek(start);self.playback_timer.start()
    def pause(self,capture=True):
        was_playing=self.playing
        if was_playing and self.pending is None and 0<=self.preview_index<len(self.clips):
            c=self.clips[self.preview_index]
            pos=self.player.position()/1000
            if c.start-.05<=pos<=c.end+.05 and self.head<self.duration():
                self.draw_head(self.offset(self.preview_index)+max(0,min(c.length,pos-c.start)))
        self.playing=False;self.playback_timer.stop();self.eof_pending=False;self.player.pause();self.play.setText('▶ Play')
        if was_playing and capture:
            i,pos=self.locate(self.head)
            if i>=0:
                # Preserve the just-presented frame immediately. One
                # readback at pause is fine; never do it during native play.
                if not self.safe_preview and self.player.source()==QUrl.fromLocalFile(self.clips[i].path):
                    frame=self.sink.videoFrame()
                    if frame.isValid() and (frame.startTime()<0 or abs(frame.startTime()/1000000-pos)<.15):
                        image=frame.toImage()
                        if not image.isNull():self.still.set_image(image,self.preview_aspect())
                self.request_still(i,pos)
    def save_project(self):
        path,_=QFileDialog.getSaveFileName(self,'Save project','cut.dcut','Quick Clip Editor (*.dcut)')
        if path:
            try:Path(path).write_text(json.dumps({'clips':[asdict(c) for c in self.clips],'settings':asdict(self.settings())},indent=2),encoding='utf-8');self.status.setText('Project saved.')
            except Exception as e:QMessageBox.warning(self,'Save failed',str(e))
    def open_project(self):
        path,_=QFileDialog.getOpenFileName(self,'Open project','','Quick Clip Editor (*.dcut)')
        if not path:return
        try:
            data=json.loads(Path(path).read_text(encoding='utf-8'));clips=[]
            for item in data['clips']:
                c=probe(item['path']);clips.append(c.trim(float(item['start']),min(float(item['end']),c.duration)))
            settings=ExportSettings(**data['settings']);settings.validate();self.crop=tuple(settings.crop);self.still.set_crop(self.crop)
            self.fps.setCurrentText(str(settings.fps));self.bitrate.setValue(settings.bitrate);self.audio_rate.setValue(settings.audio);self.requested_encoder=settings.encoder;idx=self.encoder.findData(settings.encoder);self.encoder.setCurrentIndex(idx) if idx>=0 else None;self.preset.setCurrentText(settings.preset);self.apply_edit(clips,0 if clips else -1);self.refresh_resolutions();self.set_dimensions(settings.width,settings.height,ratio=settings.width/settings.height);self.seek(0)
        except Exception as e:QMessageBox.warning(self,'Open failed',str(e))
    def export_suggestion(self):
        # Persist per Windows user, across source updates and portable launches.
        remembered=self.preferences.value('export/lastDirectory','',type=str)
        if remembered and Path(remembered).is_dir():
            return str(Path(remembered)/'quick-clip.mp4')
        videos=QStandardPaths.writableLocation(QStandardPaths.StandardLocation.MoviesLocation)
        return str(Path(videos)/'quick-clip.mp4') if videos and Path(videos).is_dir() else 'quick-clip.mp4'
    def remember_export_directory(self):
        self.preferences.setValue('export/lastDirectory',str(self.output.parent))
        self.preferences.sync()
    def export(self):
        if self.proc or not self.encoder_checked or self.encoder.currentData() is None:return
        self.pause();path,_=QFileDialog.getSaveFileName(self,'Render MP4',self.export_suggestion(),'MP4 (*.mp4)')
        if not path:return
        if not path.lower().endswith('.mp4'):path+='.mp4'
        try:
            self.output=Path(path).resolve(); self.temp_output=self.output.with_name(self.output.stem+'.rendering.mp4')
            if any(self.output==Path(c.path).resolve() or self.temp_output==Path(c.path).resolve() for c in self.clips):raise ValueError('Output would overwrite a source clip.')
            if self.temp_output.exists():raise ValueError(f'Remove the existing incomplete file first: {self.temp_output.name}')
            self.export_clips=list(self.clips);self.export_settings=self.settings()
            self.gpu_direct=direct_gpu_eligible(self.export_clips,self.export_settings) and os.environ.get('DISCORD_CUT_GPU_DIRECT','1')!='0'
            args=build_export(self.export_clips,self.export_settings,str(self.temp_output),direct_gpu=self.gpu_direct);exe=tool('ffmpeg');self.total=export_duration(self.export_clips,self.export_settings.fps)
        except Exception as e:QMessageBox.warning(self,'Export setup failed',str(e));return
        if self.scrub_cache:self.scrub_cache.idle()
        self.start_render(exe,args)
    def start_render(self,exe,args):
        self.proc=QProcess(self);self.log='';self.progress_buf='';self.cancelled=False;self.progress.setValue(0);self.progress.show();self.cancel.show();self.render.setEnabled(False);self.status.setText('Rendering with '+self.export_settings.encoder+(' • NVDEC → CUDA → NVENC' if self.gpu_direct else ' • standard filters')+'…')
        self.proc.readyReadStandardOutput.connect(self.read_progress);self.proc.readyReadStandardError.connect(self.read_log);self.proc.finished.connect(self.finished);self.proc.errorOccurred.connect(self.process_error);self.proc.start(exe,args)
    def read_progress(self):
        if not self.proc:return
        self.progress_buf+=bytes(self.proc.readAllStandardOutput()).decode('utf-8','replace');lines=self.progress_buf.split('\n');self.progress_buf=lines.pop()
        for line in lines:
            if line.startswith('out_time_us='):
                try:self.progress.setValue(max(0,min(999,round(int(line.split('=',1)[1])/1e6/self.total*1000))))
                except ValueError:pass
    def read_log(self):
        if self.proc:self.log=(self.log+bytes(self.proc.readAllStandardError()).decode('utf-8','replace'))[-18000:]
    def process_error(self,error):
        if error==QProcess.ProcessError.FailedToStart:self.log+='\n'+self.proc.errorString();self.finished(-1,QProcess.ExitStatus.CrashExit)
    def cancel_export(self):
        if self.proc:self.cancelled=True;self.proc.kill()
    def finished(self,code,status):
        if not self.proc:return
        self.read_log();self.proc.deleteLater();self.proc=None;self.cancel.hide();self.update_info();success=code==0 and status==QProcess.ExitStatus.NormalExit and not self.cancelled
        if success:
            try:self.temp_output.replace(self.output);self.remember_export_directory();self.progress.setValue(1000);self.status.setText(f'Saved {self.output} ({self.output.stat().st_size/1e6:.1f} MB)');return
            except OSError as e:self.log+=f'\nCould not move completed export: {e}';self.status.setText(f'Completed render remains at {self.temp_output}');QMessageBox.warning(self,'Output move failed',self.log);return
        if self.temp_output and self.temp_output.exists():self.temp_output.unlink(missing_ok=True)
        if self.gpu_direct and not self.cancelled:
            # Keep NVENC: only fall back to standard decode/filters. Preserve
            # the original edit/settings snapshot if the user edited meanwhile.
            print('CUDA direct render failed; retrying standard NVENC path:',self.log,file=sys.stderr)
            self.gpu_direct=False
            try:
                args=build_export(self.export_clips,self.export_settings,str(self.temp_output));self.start_render(tool('ffmpeg'),args);return
            except Exception as e:self.log+=str(e)
        self.progress.hide();self.status.setText('Render cancelled.' if self.cancelled else 'Render failed. See FFmpeg details.')
        if not self.cancelled:QMessageBox.warning(self,'Render failed',self.log or 'FFmpeg returned an error.')
    def closeEvent(self,e):
        if self.proc:
            if QMessageBox.question(self,'Render running','Cancel the current render and exit?')!=QMessageBox.StandardButton.Yes:e.ignore();return
            self.cancel_export();self.proc.waitForFinished(3000) if self.proc else None
        self.playback_timer.stop();self.playing=False;self.player.stop();self.end_scrub()
        if self.scrub_cache:self.scrub_cache.close()
        self.still_decoder.clear()
        if self.still_decoder.proc:self.still_decoder.proc.waitForFinished(1000)
        e.accept()


STYLE='''QWidget{color:#e7edf5;font:10pt "Segoe UI"} QMainWindow,QWidget#editorRoot{background:#1d222c} QFrame#panel{background:#252d3a;border-radius:8px} QFrame#panel QLabel{background:transparent} QLabel#title{font-size:20pt;font-weight:700;color:#f0f5fc} QLabel#section{font-size:13pt;font-weight:700;color:#a9c2dc} QPushButton{background:#354253;border:1px solid #4b5a6d;border-radius:5px;padding:7px 12px} QPushButton:hover{background:#465b70} QPushButton:disabled{color:#6c7684} QFrame#panel QPushButton#primary{background-color:#4de3b0;color:#092a20;font-size:12pt;font-weight:700;border:1px solid #8bffdb;border-radius:6px;padding:13px} QFrame#panel QPushButton#primary:hover{background-color:#8bffdb;color:#092a20} QFrame#panel QPushButton#primary:pressed{background-color:#31bb90} QFrame#panel QPushButton#primary:disabled{background-color:#374b49;color:#9eafad;border-color:#536b66} QSpinBox,QComboBox{background:#161e29;border:1px solid #536177;border-radius:4px;padding:4px;padding-right:22px} QComboBox::drop-down{width:20px;border-left:1px solid #536177;subcontrol-origin:padding;subcontrol-position:top right} QComboBox::down-arrow{image:url("ARROW_DOWN");width:12px;height:12px} QSpinBox::up-button,QSpinBox::down-button{width:20px;border-left:1px solid #536177;subcontrol-origin:border} QSpinBox::up-button{subcontrol-position:top right} QSpinBox::down-button{subcontrol-position:bottom right} QSpinBox::up-arrow{image:url("ARROW_UP");width:10px;height:8px} QSpinBox::down-arrow{image:url("ARROW_DOWN");width:10px;height:8px} QToolButton{background:#354253;border:1px solid #536177;border-radius:4px;padding:5px;color:#e7edf5} QToolButton:checked{background:#1e6554;border-color:#68d5b2;color:#e9fff7} QComboBox QAbstractItemView{background:#252d3a} QScrollArea{border:1px solid #394759} QProgressBar{border:1px solid #536177;border-radius:4px;text-align:center} QProgressBar::chunk{background:#63d7ad}'''
if __name__=='__main__':
    if sys.platform=='win32':
        # Give the running Python GUI its own taskbar application identity.
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('QuickClipEditor.Desktop')
        except (AttributeError,OSError):pass
    app=QApplication(sys.argv);app.setApplicationName(APP_NAME);app.setApplicationDisplayName(APP_NAME);app.setWindowIcon(video_icon());app.setStyle('Fusion');app.setStyleSheet(STYLE.replace('ARROW_UP',(Path(__file__).resolve().parent/'ui'/'up.svg').as_posix()).replace('ARROW_DOWN',(Path(__file__).resolve().parent/'ui'/'down.svg').as_posix()));window=Editor();window.show();window.add_files(sys.argv[1:]) if len(sys.argv)>1 else None;sys.exit(app.exec())
