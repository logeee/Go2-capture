"""Offline MJPEG AVI packaging; optional Pillow grayscale-to-pseudocolor."""
from pathlib import Path
import struct

def jpeg_size(body):
    if not body.startswith(b'\xff\xd8'):raise ValueError('Not a JPEG')
    position=2
    while position+4<=len(body):
        if body[position]!=255:raise ValueError('Invalid JPEG marker')
        while body[position]==255:position+=1
        marker=body[position];position+=1
        if marker in (0xd8,0xd9) or 0xd0<=marker<=0xd7:continue
        size=int.from_bytes(body[position:position+2],'big')
        if size<2 or position+size>len(body):raise ValueError('Truncated JPEG')
        if marker in (0xc0,0xc1,0xc2,0xc3,0xc5,0xc6,0xc7,0xc9,0xca,0xcb,0xcd,0xce,0xcf):
            return int.from_bytes(body[position+5:position+7],'big'),int.from_bytes(body[position+3:position+5],'big')
        position+=size
    raise ValueError('JPEG dimensions unavailable')

def chunk(tag,body):return tag+struct.pack('<I',len(body))+body+(b'\0' if len(body)%2 else b'')
def listing(tag,body):return chunk(b'LIST',tag+body)

def write_avi(files,destination,fps):
    """Repackage exact JPEG bytes; AVI 1.0, one MJPG stream, no audio."""
    if not files or not 1<=fps<=60:raise ValueError('Video needs frames and 1..60 playback FPS')
    width,height=jpeg_size(Path(files[0]).read_bytes());lengths=[Path(p).stat().st_size for p in files]
    if max(width,height)>32767 or sum(lengths)>1500*1024**2:raise ValueError('Session too large for this simple AVI exporter; export shorter sessions')
    rate=round(fps*1000);maximum=max(lengths);count=len(files)
    avih=struct.pack('<14I',round(1e6*1000/rate),round(maximum*fps),0,0x10,count,0,1,maximum,width,height,0,0,0,0)
    strh=struct.pack('<4s4sIHH8I4h',b'vids',b'MJPG',0,0,0,0,1000,rate,0,count,maximum,0xffffffff,0,0,0,width,height)
    strf=struct.pack('<IiiHH4sIiiII',40,width,height,1,24,b'MJPG',width*height*3,0,0,0,0)
    header=listing(b'hdrl',chunk(b'avih',avih)+listing(b'strl',chunk(b'strh',strh)+chunk(b'strf',strf)))
    entries=[]
    with Path(destination).open('xb') as out:
        out.write(b'RIFF\0\0\0\0AVI '+header)
        movi=out.tell();out.write(b'LIST\0\0\0\0movi')
        for path in files:
            body=Path(path).read_bytes()
            if jpeg_size(body)!=(width,height):raise ValueError('Video frame dimensions changed')
            entries.append(struct.pack('<4sIII',b'00dc',0x10,out.tell()-(movi+8),len(body)))
            out.write(chunk(b'00dc',body))
        end=out.tell();out.write(chunk(b'idx1',b''.join(entries)));total=out.tell()
        out.seek(movi+4);out.write(struct.pack('<I',end-movi-8))
        out.seek(4);out.write(struct.pack('<I',total-8))
    return {'codec':'MJPEG','container':'AVI 1.0','width':width,'height':height,
        'frames':count,'playback_fps':rate/1000,'duration_seconds':count*1000/rate,
        'jpeg_payloads_reencoded':False,'audio_present':False,
        'time_semantics':'constant-rate playback only; source timestamps retained separately; no synchronization asserted'}

def make_pseudocolor(source,destination):
    try:from PIL import Image,ImageDraw,ImageFont,ImageOps
    except ImportError:raise ValueError('Optional pseudocolor needs Pillow; use an existing Pillow Python environment or omit --pseudocolor')
    with Image.open(source) as original:
        original.load();gray=ImageOps.grayscale(original)
        def lut(center):return [round(255*max(0,min(1,1.5-abs(4*i/255-center)))) for i in range(256)]
        result=Image.merge('RGB',(gray.point(lut(3)),gray.point(lut(2)),gray.point(lut(1))))
        draw=ImageDraw.Draw(result)
        try:font=ImageFont.truetype('arial.ttf',max(9,round(result.width/58)))
        except OSError:font=ImageFont.load_default()
        height=max(44,round(result.width/23));draw.rectangle((0,0,result.width,height),fill='black')
        draw.text((8,3),'SIMULATED PSEUDOCOLOR - NOT THERMAL' if result.width>=480 else 'SIMULATED | NOT THERMAL',font=font,fill='#ffdc70')
        draw.text((8,height//2),'NO TEMPERATURE MEASUREMENT' if result.width>=480 else 'NO TEMPERATURE',font=font,fill='white')
        result.save(destination,format='JPEG',quality=85)
