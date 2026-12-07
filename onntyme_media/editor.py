"""The editor: turns scene stills/clips plus narration into one finished MP4 with ffmpeg."""

from __future__ import annotations

from pathlib import Path

from .director import TRANSITIONS
from .visuals import run_ffmpeg

FPS = 30
TRANSITION_SECONDS = 0.6
VIDEO_OUT = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-r", str(FPS)]
AUDIO_OUT = ["-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2"]


async def make_segment(visual: Path, narration: Path | None, seconds: float, size: tuple[int, int],
                       out: Path, zoom_in: bool = True) -> Path:
    """One scene as a normalised clip: still images get a slow Ken Burns move, clips are fitted and looped."""
    w, h = size
    fit = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1"
    if visual.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
        frames = int(seconds * FPS) + 1
        z = "min(zoom+0.0007,1.12)" if zoom_in else "if(eq(on,0),1.12,max(zoom-0.0007,1))"
        vin = ["-i", str(visual)]
        vf = (f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,crop={w * 2}:{h * 2},"
              f"zoompan=z='{z}':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={w}x{h}:fps={FPS},setsar=1")
    else:
        vin = ["-i", str(visual)]
        vf = f"{fit},fps={FPS},tpad=stop_mode=clone:stop_duration={seconds:.3f}"  # hold the last frame if short
    ain = ["-i", str(narration)] if narration else ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
    await run_ffmpeg(*vin, *ain, "-filter_complex", f"[0:v]{vf}[v];[1:a]apad,aresample=44100[a]",
                     "-map", "[v]", "-map", "[a]", "-t", f"{seconds:.3f}", *VIDEO_OUT, *AUDIO_OUT, str(out))
    return out


def join_filter(durations: list[float], transitions: list[str], td: float = TRANSITION_SECONDS) -> tuple[str, str, str]:
    """filter_complex that chains segments with xfade/acrossfade (or hard cuts). Returns (graph, vlabel, alabel)."""
    # Same timebase on every video input, or xfade refuses to follow a hard cut (concat changes the timebase).
    parts = [f"[{i}:v]settb=AVTB[s{i}]" for i in range(len(durations))]
    v, a, t = "[s0]", "[0:a]", durations[0]
    for i in range(1, len(durations)):
        effect = TRANSITIONS.get(transitions[i - 1], "fade")
        nv, na = f"[v{i}]", f"[a{i}]"
        if effect is None:  # hard cut
            parts.append(f"{v}[s{i}]concat=n=2:v=1:a=0,settb=AVTB{nv}")
            parts.append(f"{a}[{i}:a]concat=n=2:v=0:a=1{na}")
            t += durations[i]
        else:
            parts.append(f"{v}[s{i}]xfade=transition={effect}:duration={td}:offset={t - td:.3f}{nv}")
            parts.append(f"{a}[{i}:a]acrossfade=d={td}{na}")
            t += durations[i] - td
        v, a = nv, na
    return ";".join(parts), v, a


async def assemble(segments: list[Path], durations: list[float], transitions: list[str], out: Path,
                   music: Path | None = None) -> Path:
    inputs = [arg for s in segments for arg in ("-i", str(s))]
    if len(segments) == 1:
        graph, v, a = "[0:v]null[vv];[0:a]anull[aa]", "[vv]", "[aa]"
    else:
        graph, v, a = join_filter(durations, transitions)
    if music:
        inputs += ["-stream_loop", "-1", "-i", str(music)]
        graph += f";[{len(segments)}:a]volume=0.12[m];{a}[m]amix=inputs=2:duration=first:normalize=0[mix]"
        a = "[mix]"
    await run_ffmpeg(*inputs, "-filter_complex", graph, "-map", v, "-map", a,
                     *VIDEO_OUT, *AUDIO_OUT, "-movflags", "+faststart", str(out))
    return out
