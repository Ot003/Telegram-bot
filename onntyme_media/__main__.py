"""Command line: python -m onntyme_media ...

  make   "brief"            write the script and render the video in one go
  plan   "brief" -o p.json  write the script only, so you can edit it
  render p.json             render an (edited) script
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from dataclasses import replace
from pathlib import Path

from .config import MediaSettings
from .director import Production
from .pipeline import plan_video, render_video, render_with_supercool
from .visuals import estimate_cost


async def _print(msg: str) -> None:
    print(msg, flush=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="onntyme_media", description="OnnTyme Media: brief in, video out.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("make", "plan", "render"):
        p = sub.add_parser(name)
        p.add_argument("source", help="the brief (make/plan) or a production.json (render)")
        p.add_argument("--aspect", choices=["9:16", "16:9", "1:1", "4:5"])
        p.add_argument("--quality", choices=["draft", "standard", "cinematic"])
        p.add_argument("--engine", choices=["onntyme", "supercool"], help="who makes the video")
        p.add_argument("--voice", help="edge-tts voice, e.g. en-US-AriaNeural")
        p.add_argument("--music", help="background music file")
        if name != "render":
            p.add_argument("--scenes", type=int)
        if name == "plan":
            p.add_argument("-o", "--out", default="production.json")
        if name != "plan":
            p.add_argument("--no-voice", action="store_true", help="skip narration")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)

    s = MediaSettings()
    over = {k: v for k, v in {"aspect": args.aspect, "quality": args.quality, "engine": args.engine, "narrator_voice": args.voice,
                              "music_path": getattr(args, "music", None),
                              "scenes": getattr(args, "scenes", None)}.items() if v}
    s = replace(s, **over)

    async def run() -> int:
        if args.cmd == "render":
            prod = Production.load(Path(args.source))
        else:
            prod = await plan_video(args.source, s)
            print(prod.script(), "\n", flush=True)
            if s.engine == "supercool":
                print("Engine: SuperCool (uses your SuperCool credits)\n", flush=True)
            else:
                print(f"Quality: {s.quality}. Estimated AI cost: ${estimate_cost(prod, s):.2f}\n", flush=True)
            if args.cmd == "plan":
                prod.save(Path(args.out))
                print(f"Saved {args.out}. Edit it, then: python -m onntyme_media render {args.out}")
                return 0
        if s.engine == "supercool":
            result = await render_with_supercool(prod, s, progress=_print)
            print(f"\nSuperCool credits used: {result.credits_used:g}")
        else:
            result = await render_video(prod, s, narrate=not args.no_voice, progress=_print)
        print(f"\nVideo: {result.video}\nScript: {result.plan}")
        return 0

    return asyncio.run(run())


if __name__ == "__main__":
    sys.exit(main())
