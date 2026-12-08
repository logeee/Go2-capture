"""Apply the bounded JPEG space-saving profile to the known GO2 viewer.

This installer patches only the reviewed video_reader block, keeps a backup,
and does not restart services.  It is idempotent and refuses unknown source.
"""
import datetime
import os
from pathlib import Path
import shutil


VIEWER = Path('/home/unitree/go2-sensor-viewer/app.py')
BACKUPS = Path('/var/backups/go2-capture-viewer')
MARKER = 'GO2_CAPTURE_VIDEO_FPS'

CONSTANT_ANCHOR = 'MAX_POINTS = int(os.environ.get("GO2_MAX_POINTS", "14000"))\n'
CONSTANTS = '''MAX_POINTS = int(os.environ.get("GO2_MAX_POINTS", "14000"))
CAPTURE_VIDEO_WIDTH = int(os.environ.get("GO2_CAPTURE_VIDEO_WIDTH", "640"))
CAPTURE_VIDEO_HEIGHT = int(os.environ.get("GO2_CAPTURE_VIDEO_HEIGHT", "360"))
CAPTURE_VIDEO_FPS = float(os.environ.get("GO2_CAPTURE_VIDEO_FPS", "2"))
CAPTURE_JPEG_QUALITY = int(os.environ.get("GO2_CAPTURE_JPEG_QUALITY", "65"))
if not 160 <= CAPTURE_VIDEO_WIDTH <= 1280 or not 90 <= CAPTURE_VIDEO_HEIGHT <= 720:
    raise ValueError("Invalid capture video dimensions")
if not 0.5 <= CAPTURE_VIDEO_FPS <= 10 or not 40 <= CAPTURE_JPEG_QUALITY <= 90:
    raise ValueError("Invalid capture video profile")
'''

OLD_READER = '''async def video_reader(track):
    while True:
        frame = await track.recv()
        _ingress_ticket = _ingress_safe("video_ticket", frame, track)
        image = frame.to_image()
        output = io.BytesIO()
        image.save(output, format="JPEG", quality=75, optimize=False)
        jpeg = output.getvalue()
        now = time.time()
        with frame_ready:
            state["latest_jpeg"] = jpeg
            state["frame_sequence"] += 1
            _ingress_sequence = state["frame_sequence"]
            state["video_times"].append(now)
            state["video_width"] = frame.width
            state["video_height"] = frame.height
            frame_ready.notify_all()
        _ingress_safe("observe_video", jpeg, _ingress_sequence, _ingress_ticket)
'''

NEW_READER = '''async def video_reader(track):
    next_jpeg_at = 0.0
    while True:
        frame = await track.recv()
        received = time.monotonic()
        if received < next_jpeg_at:
            continue
        next_jpeg_at = received + 1.0 / CAPTURE_VIDEO_FPS
        _ingress_ticket = _ingress_safe("video_ticket", frame, track)
        image = frame.to_image()
        if image.width != CAPTURE_VIDEO_WIDTH or image.height != CAPTURE_VIDEO_HEIGHT:
            image = image.resize((CAPTURE_VIDEO_WIDTH, CAPTURE_VIDEO_HEIGHT), resample=2)
        output = io.BytesIO()
        image.save(output, format="JPEG", quality=CAPTURE_JPEG_QUALITY, optimize=False)
        jpeg = output.getvalue()
        now = time.time()
        if isinstance(_ingress_ticket, dict):
            _ingress_ticket = dict(_ingress_ticket,
                width=image.width, height=image.height,
                capture_profile="jpeg_space_saver_v1",
                capture_fps=CAPTURE_VIDEO_FPS,
                jpeg_quality=CAPTURE_JPEG_QUALITY)
        with frame_ready:
            state["latest_jpeg"] = jpeg
            state["frame_sequence"] += 1
            _ingress_sequence = state["frame_sequence"]
            state["video_times"].append(now)
            state["video_width"] = image.width
            state["video_height"] = image.height
            state["video_profile"] = {
                "name": "jpeg_space_saver_v1",
                "fps": CAPTURE_VIDEO_FPS,
                "jpeg_quality": CAPTURE_JPEG_QUALITY,
            }
            frame_ready.notify_all()
        _ingress_safe("observe_video", jpeg, _ingress_sequence, _ingress_ticket)
'''

STATUS_ANCHOR = '''                "height": state["video_height"],
                "frames": state["frame_sequence"],
'''
STATUS_PROFILE = '''                "height": state["video_height"],
                "frames": state["frame_sequence"],
                "profile": state.get("video_profile"),
'''


def patched(source):
    if MARKER in source:
        if 'jpeg_space_saver_v1' not in source:
            raise RuntimeError('Viewer contains an unknown capture profile')
        return source, False
    if (source.count(CONSTANT_ANCHOR) != 1 or source.count(OLD_READER) != 1 or
            source.count(STATUS_ANCHOR) != 1):
        raise RuntimeError('Viewer source does not match the reviewed version')
    value = source.replace(CONSTANT_ANCHOR, CONSTANTS, 1)
    value = value.replace(OLD_READER, NEW_READER, 1)
    value = value.replace(STATUS_ANCHOR, STATUS_PROFILE, 1)
    compile(value, str(VIEWER), 'exec')
    return value, True


def main():
    if os.geteuid() != 0:
        raise RuntimeError('root required')
    source = VIEWER.read_text(encoding='utf-8')
    value, changed = patched(source)
    if not changed:
        print('ALREADY_INSTALLED')
        return
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup = BACKUPS / stamp / 'app.py'
    backup.parent.mkdir(mode=0o700, parents=True)
    shutil.copy2(VIEWER, backup)
    temporary = VIEWER.with_suffix('.space-saver-tmp')
    temporary.write_text(value, encoding='utf-8')
    temporary.chmod(VIEWER.stat().st_mode & 0o777)
    os.replace(str(temporary), str(VIEWER))
    print('INSTALLED jpeg_space_saver_v1')
    print('BACKUP', backup)


if __name__ == '__main__':
    main()
