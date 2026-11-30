"""One command per episode.

  python -m studio.make_episode studio/scripts/ep01.txt            # full render
  python -m studio.make_episode studio/scripts/ep01.txt --plan     # parse + shot list only
  python -m studio.make_episode --all                              # every script in studio/scripts

Re-running is cheap: voices are cached, so only changed lines are re-voiced.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from .common import EPISODES, SCRIPTS, save_json, show_config
from .parse_script import characters, parse, read_text, word_count
from .render import render_episode, teaser
from .images import generate as make_images
from .shotlist import plan
from .voices import ensure_cast, voice_episode

SCRIPT_EXT = {".txt", ".md", ".fountain", ".docx", ".pdf"}


def episode_number(path: Path, fallback: int) -> int:
    m = re.search(r"(?:ep|episode|e)[\s_\-]*0*(\d+)", path.stem, re.I) or re.search(r"(\d+)", path.stem)
    return int(m.group(1)) if m else fallback


def make(script: Path, ep_no: int, plan_only: bool = False, images: bool = True) -> dict:
    ep_id = f"ep{ep_no:02d}"
    ep_dir = EPISODES / ep_id
    ep_dir.mkdir(parents=True, exist_ok=True)
    print(f"\n== {ep_id}  ({script.name})")
    episode = parse(read_text(script), ep_id)
    save_json(ep_dir / "episode.json", episode)
    cast_names = characters(episode)
    ensure_cast(cast_names)
    est = word_count(episode, include_action=show_config().get("narrate_action", False)) / 150
    print(f"  {len(episode['scenes'])} scenes | cast: {', '.join(cast_names) or '-'} | ~{est:.1f} min spoken")
    shots = plan(episode, ep_dir)
    missing = sum(1 for s in shots if not s["have"])
    print(f"  pictures: {len(shots) - missing}/{len(shots)} ready (missing ones get title cards)")
    if plan_only:
        return {"episode": ep_id, "planned_minutes": round(est, 1)}
    if images and missing:
        make_images(ep_id)
        shots = plan(episode, ep_dir)
    lines = voice_episode(episode, ep_dir)
    result = render_episode(episode, lines, shots, ep_dir, ep_no)
    tz = ep_dir / "out" / f"{ep_id}_teaser.mp4"
    start = show_config().get("title_card_seconds", 4)
    teaser(result["video"], tz, start, min(59, max(result["seconds"] - start - 1, 5)), show_config().get("title", ""))
    print(f"  DONE  {result['video']}  ({result['seconds'] / 60:.1f} min)  + teaser + captions")
    return {"episode": ep_id, "minutes": round(result["seconds"] / 60, 1), "video": str(result["video"])}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("script", nargs="?", type=Path)
    ap.add_argument("--all", action="store_true", help="render every script in studio/scripts")
    ap.add_argument("--plan", action="store_true", help="parse + shot list only, no rendering")
    ap.add_argument("--no-images", action="store_true", help="skip free AI picture generation")
    ap.add_argument("--episode", type=int, help="episode number (default: taken from file name)")
    a = ap.parse_args(argv)
    if a.all:
        scripts = sorted(p for p in SCRIPTS.iterdir() if p.suffix.lower() in SCRIPT_EXT and not p.name.startswith("_"))
        jobs = [(p, episode_number(p, i)) for i, p in enumerate(scripts, 1)]
    elif a.script:
        jobs = [(a.script, a.episode or episode_number(a.script, 1))]
    else:
        ap.print_help()
        return 1
    results = [make(p, n, a.plan, not a.no_images) for p, n in jobs]
    for r in results:
        print(r)
    return 0


if __name__ == "__main__":
    sys.exit(main())
