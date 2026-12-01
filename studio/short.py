"""Vertical shorts (TikTok / Reels / YouTube Shorts) built from an edit list.

  python -m studio.short studio/shorts/swerve_hop/edit.json

Each segment uses YOUR media as-is (an image, or a time range of a video),
plus voiced dialogue lines, burned-in captions and optional sound effects.
Segment keys:
  src     path to an image or video (relative to the edit file's folder or repo)
  start/end  seconds, for videos
  crop    "top" fraction to keep from the top (e.g. 0.77 cuts a bottom caption)
  lines   [["NICK", "text"], ...]   voiced with the voices in cast.json
  sfx     "crash" | "whoosh" | "pop"   (played at the start of the segment)
  min     minimum seconds on screen
  shake   true = camera shake on impact
  title   big text across the top for this segment
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from pathlib import Path

from PIL import Image, ImageFilter

from .common import ROOT, cast_config, duration, ffmpeg
from .render import ACODEC, VCODEC, _motion, _silence, _ts
from .voices import _speak, voice_for

W, H, FPS = 1080, 1920, 30
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
COLORS = {  # ASS colours are &HBBGGRR
    "NICK": "&H00C0FF&", "PINK TWIN": "&HB469FF&", "PURPLE TWIN": "&HFF70B0&",
    "JACOB": "&H3C3CFF&", "NARRATOR": "&HFFFFFF&",
}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}


def sfx(kind: str, work: Path) -> Path:
    out = work / f"sfx_{kind}.wav"
    if out.exists():
        return out
    if kind == "crash":
        expr = ("anoisesrc=d=0.9:c=brown:a=0.9[n];sine=f=55:d=0.9[s];sine=f=880:d=0.9[m];"
                "[n]afade=t=out:st=0.05:d=0.8[n2];[s]volume=2,afade=t=out:st=0:d=0.5[s2];"
                "[m]volume=0.25,afade=t=out:st=0:d=0.35[m2];[n2][s2][m2]amix=inputs=3:normalize=0,volume=1.6")
    elif kind == "whoosh":
        expr = ("anoisesrc=d=1.0:c=pink:a=0.6,highpass=f=400,lowpass=f=3000,"
                "afade=t=in:d=0.45,afade=t=out:st=0.5:d=0.5")
    else:  # pop / landing
        expr = "sine=f=180:d=0.35,volume=2.5,afade=t=out:st=0.02:d=0.3"
    ffmpeg("-f", "lavfi", "-i", expr, "-ar", "44100", "-ac", "1", str(out))
    return out


def voice_lines(lines, work: Path) -> list[tuple[str, str, Path]]:
    cast, jobs, out = cast_config(), [], []
    for who, text in lines:
        v = voice_for(who, cast, {})
        p = ROOT / ".cache" / "tts" / (hashlib.sha1(f"{v}|{text}".encode()).hexdigest()[:16] + ".wav")
        p.parent.mkdir(parents=True, exist_ok=True)
        if not p.exists():
            jobs.append((text, v, p))
        out.append((who, text, p))

    async def go():
        sem = asyncio.Semaphore(3)
        await asyncio.gather(*(_speak(t, v, p, sem) for t, v, p in jobs))

    if jobs:
        asyncio.run(go())
    return out


def fit_vertical(src: Path, out: Path, keep_top: float = 1.0, fill: bool = False) -> Path:
    im = Image.open(src).convert("RGB")
    if keep_top < 1:
        im = im.crop((0, 0, im.width, int(im.height * keep_top)))
    target = W / H
    if fill or abs(im.width / im.height - target) < 0.12 or im.width / im.height < target:
        # close to 9:16 (or taller): crop to fill
        scale = max(W / im.width, H / im.height)
        im = im.resize((int(im.width * scale) + 1, int(im.height * scale) + 1), Image.LANCZOS)
        left, top = (im.width - W) // 2, (im.height - H) // 2
        im = im.crop((left, top, left + W, top + H))
    else:
        bg = im.resize((int(H * im.width / im.height), H)).crop((0, 0, W, H)).filter(ImageFilter.GaussianBlur(40))
        fg = im.resize((W, int(W * im.height / im.width)), Image.LANCZOS)
        bg.paste(fg, (0, (H - fg.height) // 2))
        im = bg
    out.parent.mkdir(parents=True, exist_ok=True)
    im.save(out)
    return out


def ass_file(cues, out: Path, title: str | None, dur: float, low: bool = False, show: bool = True) -> Path:
    fs = 66
    head = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\n\n[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding\n"
        f"Style: Cap,DejaVu Sans,{fs},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,2,70,70,520,1\n"
        f"Style: CapLow,DejaVu Sans,{fs},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,2,70,70,280,1\n"
        "Style: Title,DejaVu Sans,84,&H0000D7FF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,8,3,8,60,60,200,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    ev = ""
    if title:
        ev += f"Dialogue: 0,{_ts(0, False)},{_ts(dur, False)},Title,,0,0,0,,{{\\fad(300,300)}}{title}\n"
    for a, b, who, text in (cues if show else []):
        name = "" if who == "NARRATOR" else f"{{\\c{COLORS.get(who, '&HFFFFFF&')}}}{who.title()}:{{\\c&HFFFFFF&}} "
        ev += f"Dialogue: 0,{_ts(a, False)},{_ts(b, False)},{'CapLow' if low else 'Cap'},,0,0,0,,{name}{text}\n"
    out.write_text(head + ev, encoding="utf-8")
    return out


def render_segment(i: int, seg: dict, base: Path, work: Path) -> Path:
    src = Path(seg["src"])
    src = src if src.is_absolute() else (base / src if (base / src).exists() else ROOT.parent / src)
    # 1) dialogue audio
    voiced = voice_lines(seg.get("lines", []), work)
    parts, cues, t = [_silence(0.25, work)], [], 0.25
    for who, text, wav in voiced:
        d = duration(wav)
        parts += [wav, _silence(0.3, work)]
        cues.append((t, t + d, who, text))
        t += d + 0.3
    dur = max(seg.get("min", 2.0), t + 0.2)
    lst = work / f"seg{i:02d}_a.txt"
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in parts))
    voice = work / f"seg{i:02d}_voice.wav"
    ffmpeg("-f", "concat", "-safe", "0", "-i", str(lst), "-af", f"apad=whole_dur={dur}", "-t", f"{dur}", str(voice))

    # 2) picture
    frames = int(dur * FPS)
    shake = ""
    if seg.get("shake"):
        shake = (",crop=iw-60:ih-60:x='30+25*sin(t*70)*between(t,0,0.7)':y='30+25*cos(t*63)*between(t,0,0.7)',"
                 f"scale={W}:{H}")
    if src.suffix.lower() in VIDEO_EXT:
        s, e = float(seg.get("start", 0)), float(seg.get("end", duration(src)))
        length = e - s
        slow = min(max(dur / length, 1.0), 1.6)
        keep = float(seg.get("crop", 1.0))
        crop = f"crop=iw:ih*{keep}:0:0," if keep < 1 else ""
        cover = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}"
        if seg.get("square"):
            cover = (f"split[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=30:2[bg];"
                     f"[b]scale={W}:-2[fg];[bg][fg]overlay=0:(H-h)/2")
        vchain = (f"[0:v]trim={s}:{e},setpts=(PTS-STARTPTS)*{slow:.3f},{crop}{cover},fps={FPS},"
                  f"tpad=stop_mode=clone:stop_duration={dur}{shake},trim=duration={dur}")
        vin = ["-i", str(src)]
    else:
        img = fit_vertical(src, work / f"seg{i:02d}.png", float(seg.get("crop", 1.0)), bool(seg.get("fill")))
        vchain = f"[0:v]{_motion(i, frames, W, H, FPS)}{shake},trim=duration={dur}"
        vin = ["-loop", "1", "-framerate", str(FPS), "-t", f"{dur}", "-i", str(img)]
    ass = ass_file(cues, work / f"seg{i:02d}.ass", seg.get("title"), dur, seg.get("cap") == "low", not seg.get("nocap"))
    vchain += f",setpts=PTS-STARTPTS,subtitles='{ass.resolve()}'[v]"

    # 3) audio = voice + optional sound effect
    ain = ["-i", str(voice)]
    if seg.get("sfx"):
        ain += ["-i", str(sfx(seg["sfx"], work))]
        achain = "[1:a][2:a]amix=inputs=2:duration=first:normalize=0,aformat=channel_layouts=stereo[a]"
    else:
        achain = "[1:a]aformat=channel_layouts=stereo[a]"
    out = work / f"seg{i:02d}.mp4"
    ffmpeg(*vin, *ain, "-filter_complex", f"{vchain};{achain}", "-map", "[v]", "-map", "[a]",
           "-t", f"{dur}", "-r", str(FPS), *VCODEC, *ACODEC, str(out))
    return out


def build(edit_path: Path) -> Path:
    edit = json.loads(edit_path.read_text())
    base = edit_path.parent
    work = base / "work"
    work.mkdir(parents=True, exist_ok=True)
    clips = []
    for i, seg in enumerate(edit["segments"], 1):
        print(f"  segment {i}/{len(edit['segments'])}", flush=True)
        clips.append(render_segment(i, seg, base, work))
    lst = work / "all.txt"
    lst.write_text("".join(f"file '{c.resolve()}'\n" for c in clips))
    joined = work / "joined.mp4"
    ffmpeg("-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(joined))
    out = base / edit.get("output", "short.mp4")
    music = edit.get("music")
    if music:
        m = Path(music)
        m = m if m.is_absolute() else base / m
        vol = edit.get("music_volume", 0.15)
        ffmpeg("-i", str(joined), "-stream_loop", "-1", "-i", str(m), "-filter_complex",
               f"[1:a]volume={vol},aformat=channel_layouts=stereo[m];[0:a][m]amix=inputs=2:duration=first:normalize=0[a]",
               "-map", "0:v", "-map", "[a]", "-c:v", "copy", *ACODEC, "-movflags", "+faststart", str(out))
    else:
        joined.replace(out)
    print(f"DONE {out} ({duration(out):.1f}s)")
    return out


if __name__ == "__main__":
    build(Path(sys.argv[1]))
