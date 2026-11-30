"""Assemble a finished episode: pictures + voices + subtitles + cards + music.

Outputs in episodes/<ep>/out/:
  <ep>.mp4            16:9 1080p full episode (YouTube)
  <ep>.srt            captions file to upload to YouTube
  <ep>_teaser.mp4     9:16 vertical teaser (TikTok / Reels / Shorts)
"""
from __future__ import annotations

import shutil
from pathlib import Path

from .common import ASSETS, duration, ffmpeg, location_of, show_config
from .shotlist import fit_16x9, placeholder

VCODEC = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]
ACODEC = ["-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2"]


def _ts(t: float, srt: bool = True) -> str:
    h, rem = divmod(max(t, 0), 3600)
    m, s = divmod(rem, 60)
    if srt:
        return f"{int(h):02d}:{int(m):02d}:{int(s):02d},{int(round((s % 1) * 1000)) % 1000:03d}"
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _ass_header(w: int, h: int) -> str:
    fs = int(h * 0.045)
    return (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {w}\nPlayResY: {h}\nWrapStyle: 0\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,DejaVu Sans,{fs},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,"
        f"{max(2, fs // 14)},1,2,{int(w * 0.1)},{int(w * 0.1)},{int(h * 0.06)},1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )


def _wav(src: Path, work: Path) -> Path:
    if src.suffix == ".wav" and ".cache" in src.parts:
        return src
    out = work / "norm" / (src.stem + ".wav")
    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg("-i", str(src), "-ar", "44100", "-ac", "1", str(out))
    return out


def _silence(sec: float, work: Path) -> Path:
    out = work / "norm" / f"silence_{int(sec * 1000)}.wav"
    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg("-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", f"{sec:.3f}", str(out))
    return out


def _motion(i: int, frames: int, w: int, h: int, fps: int) -> str:
    """Slow Ken Burns move; alternates zoom in / zoom out / drift so shots feel alive."""
    z = 0.12 / max(frames, 1)
    kind = i % 3
    if kind == 0:
        zoom = f"1+{z}*on"
    elif kind == 1:
        zoom = f"1.12-{z}*on"
    else:
        zoom = "1.08"
    x = "iw/2-(iw/zoom/2)" if kind != 2 else f"(iw-iw/zoom)*on/{max(frames, 1)}"
    return (
        f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,crop={w * 2}:{h * 2},"
        f"zoompan=z='{zoom}':x='{x}':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{h}:fps={fps},setsar=1"
    )


def _card(img: Path, seconds: float, out: Path, show: dict, audio: Path | None = None) -> Path:
    w, h = show["resolution"]
    fps = show["fps"]
    frames = int(seconds * fps)
    args = ["-loop", "1", "-framerate", str(fps), "-i", str(img)]
    if audio and audio.exists():
        args += ["-stream_loop", "-1", "-i", str(audio)]
        afilter = f"[1:a]atrim=0:{seconds},afade=t=out:st={max(seconds - 1.5, 0)}:d=1.5,aformat=channel_layouts=stereo[a]"
    else:
        args += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
        afilter = f"[1:a]atrim=0:{seconds}[a]"
    ffmpeg(
        *args, "-filter_complex",
        f"[0:v]{_motion(0, frames, w, h, fps)},fade=t=in:d=0.6,fade=t=out:st={seconds - 0.6}:d=0.6[v];{afilter}",
        "-map", "[v]", "-map", "[a]", "-t", f"{seconds}", *VCODEC, *ACODEC, str(out),
    )
    return out


def render_scene(si: int, scene: dict, lines: list[dict], shots: list[dict], work: Path, show: dict) -> tuple[Path, float, list]:
    w, h = show["resolution"]
    fps = show["fps"]
    gap, tail = show.get("gap_between_lines", 0.35), show.get("gap_after_scene", 0.8)

    # 1) Scene audio + subtitle timings.
    parts, cues, t = [], [], 0.4
    parts.append(_silence(0.4, work))
    for ln in lines:
        wav = _wav(Path(ln["audio"]), work)
        d = duration(wav)
        parts.append(wav)
        cues.append((t, t + d, ln["text"], ln["speaker"]))
        t += d
        parts.append(_silence(gap, work))
        t += gap
    parts.append(_silence(tail, work))
    total = max(t + tail, 3.0)
    lst = work / f"s{si:02d}_audio.txt"
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in parts))
    scene_wav = work / f"s{si:02d}.wav"
    ffmpeg("-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(scene_wav))
    total = max(duration(scene_wav), 3.0)

    # 2) Pictures for this scene (made / location library / placeholder card).
    images = []
    for sh in shots:
        if sh["have"]:
            images.append(fit_16x9(Path(sh["have"]), work / "frames" / f"s{si:02d}_{sh['shot']}.png", (w, h)))
    if not images:
        who = ", ".join(c.title().replace("'S", "'s") for c in dict.fromkeys(l["speaker"] for l in lines if l["speaker"] not in ("ACTION", "NARRATOR")))
        images = [placeholder(location_of(scene["heading"]).title().replace("'S", "'s"), who, work / "frames" / f"s{si:02d}_card.png", (w, h))]

    # Don't hold one still for too long: cycle shots every ~8-12 s.
    per = max(total / max(len(images), 1), 0.1)
    if per > 12 and len(images) > 1:
        reps = int(total // 10) or 1
        images = [images[i % len(images)] for i in range(reps)]
        per = total / len(images)

    # 3) Subtitles.
    ass = work / f"s{si:02d}.ass"
    events = "".join(
        f"Dialogue: 0,{_ts(a, False)},{_ts(b, False)},Default,,0,0,0,,{text.replace('{', '(').replace('}', ')')}\n"
        for a, b, text, _ in cues
    )
    ass.write_text(_ass_header(w, h) + events, encoding="utf-8")

    # 4) Video.
    inputs, chains = [], []
    for i, img in enumerate(images):
        frames = max(int(round(per * fps)), 1)
        inputs += ["-loop", "1", "-framerate", str(fps), "-t", f"{per:.3f}", "-i", str(img)]
        chains.append(f"[{i}:v]{_motion(si + i, frames, w, h, fps)},trim=duration={per:.3f},setpts=PTS-STARTPTS[v{i}]")
    vf = ";".join(chains) + ";" + "".join(f"[v{i}]" for i in range(len(images))) + f"concat=n={len(images)}:v=1:a=0[vc]"
    post = f"[vc]fade=t=in:d=0.4,fade=t=out:st={max(total - 0.4, 0):.3f}:d=0.4"
    if show.get("burn_subtitles", True) and cues:
        post += f",subtitles='{ass.resolve()}'"
    vf += f";{post}[v]"
    out = work / f"s{si:02d}.mp4"
    ffmpeg(
        *inputs, "-i", str(scene_wav), "-filter_complex", vf, "-map", "[v]", "-map", f"{len(images)}:a",
        "-t", f"{total:.3f}", "-r", str(fps), *VCODEC, *ACODEC, str(out),
    )
    return out, duration(out), cues


def render_episode(episode: dict, lines: list[dict], shots: list[dict], ep_dir: Path, ep_no: int) -> dict:
    show = show_config()
    w, h = show["resolution"]
    work = ep_dir / "work"
    out_dir = ep_dir / "out"
    shutil.rmtree(work / "frames", ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    music_dir = ASSETS / "music"
    theme = next(iter(sorted(music_dir.glob("theme.*"))), None)
    bed = next(iter(sorted(music_dir.glob("bed.*"))), None)

    pieces, srt, t = [], [], 0.0
    title = episode.get("title") or f"Episode {ep_no}"
    title_img = placeholder(show.get("title", ""), f"Season {show.get('season', 1)} · Episode {ep_no}: {title}", work / "title.png", (w, h))
    if (art := next(iter(sorted((ASSETS).glob("title_card.*"))), None)):
        title_img = fit_16x9(art, work / "title.png", (w, h))
    tc = show.get("title_card_seconds", 4)
    pieces.append(_card(title_img, tc, work / "title.mp4", show, theme))
    t += duration(pieces[-1])

    for si, scene in enumerate(episode["scenes"], 1):
        print(f"  scene {si}/{len(episode['scenes'])}: {scene['heading'][:50]}", flush=True)
        clip, d, cues = render_scene(
            si, scene, [l for l in lines if l["scene"] == si], [s for s in shots if s["scene"] == si], work, show
        )
        for a, b, text, _ in cues:
            srt.append((t + a, t + b, text))
        pieces.append(clip)
        t += d

    end_img = placeholder(show.get("title", ""), show.get("end_card_text", ""), work / "end.png", (w, h))
    pieces.append(_card(end_img, show.get("end_card_seconds", 6), work / "end.mp4", show, theme))

    lst = work / "episode.txt"
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in pieces))
    final = out_dir / f"{ep_dir.name}.mp4"
    joined = work / "joined.mp4"
    ffmpeg("-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", "-movflags", "+faststart", str(joined))
    if bed:
        vol = show.get("music_volume", 0.12)
        ffmpeg(
            "-i", str(joined), "-stream_loop", "-1", "-i", str(bed), "-filter_complex",
            f"[1:a]volume={vol},aformat=channel_layouts=stereo[m];[0:a][m]amix=inputs=2:duration=first:normalize=0[a]",
            "-map", "0:v", "-map", "[a]", "-c:v", "copy", *ACODEC, "-movflags", "+faststart", str(final),
        )
        joined.unlink()
    else:
        joined.replace(final)

    (out_dir / f"{ep_dir.name}.srt").write_text(
        "".join(f"{i}\n{_ts(a)} --> {_ts(b)}\n{text}\n\n" for i, (a, b, text) in enumerate(srt, 1)), encoding="utf-8"
    )
    return {"video": final, "seconds": duration(final)}


def teaser(episode_mp4: Path, out: Path, start: float, seconds: float = 59, title: str = "") -> Path:
    """9:16 vertical cut: blurred fill + the 16:9 picture in the middle + title on top."""
    font = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    safe = title.replace("'", "’").replace(":", "\\:")
    vf = (
        "[0:v]split[a][b];[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=25:2[bg];"
        "[b]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2"
    )
    if safe:
        vf += f",drawtext=fontfile={font}:text='{safe}':fontcolor=white:fontsize=72:borderw=5:x=(w-text_w)/2:y=260"
    vf += f",drawtext=fontfile={font}:text='Full episode on YouTube':fontcolor=white:fontsize=48:borderw=4:x=(w-text_w)/2:y=h-360[v]"
    ffmpeg(
        "-ss", f"{start:.2f}", "-t", f"{seconds:.2f}", "-i", str(episode_mp4), "-filter_complex", vf,
        "-map", "[v]", "-map", "0:a", *VCODEC, *ACODEC, "-movflags", "+faststart", str(out),
    )
    return out
