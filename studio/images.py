"""Free AI pictures for every missing shot, via AI Horde (community GPUs, no account).

  python -m studio.images ep01            # fill every missing shot of episode 1
  python -m studio.images ep01 --redo s03_2   # regenerate one shot (new seed)

Optional: a free AI Horde key (https://aihorde.net/register) in the env var
AI_HORDE_KEY gets you to the front of the queue. Without it, it still works.
"""
from __future__ import annotations

import io
import json
import os
import random
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

import shutil

from .common import ASSETS, EPISODES, load_json, show_config, slug

API = "https://aihorde.net/api/v2"
NEGATIVE = (
    "text, letters, caption, watermark, logo, signature, blurry, lowres, deformed, disfigured, "
    "extra fingers, extra limbs, bad hands, bad anatomy, cropped head, duplicate, ugly, nsfw"
)


def _headers():
    return {
        "apikey": os.environ.get("AI_HORDE_KEY", "0000000000"),
        "Content-Type": "application/json",
        "Client-Agent": "studio-pipeline:1.0:anon",
        "User-Agent": "studio-pipeline/1.0",
    }


def _call(path: str, data: dict | None = None) -> dict:
    r = urllib.request.Request(
        API + path, data=json.dumps(data).encode() if data else None, headers=_headers(), method="POST" if data else "GET"
    )
    with urllib.request.urlopen(r, timeout=90) as resp:
        return json.load(resp)


def horde_image(prompt: str, out: Path, seed: int, model: str, size=(1152, 640), timeout=900) -> Path:
    payload = {
        "prompt": f"{prompt} ### {NEGATIVE}",
        "params": {
            "width": size[0], "height": size[1], "steps": 28, "cfg_scale": 6,
            "sampler_name": "k_euler_a", "seed": str(seed), "n": 1, "karras": True,
        },
        "models": [model], "r2": True, "shared": False, "nsfw": False, "censor_nsfw": True,
    }
    job = _call("/generate/async", payload)["id"]
    start = time.time()
    while time.time() - start < timeout:
        time.sleep(6)
        state = _call(f"/generate/check/{job}")
        if state.get("done"):
            gen = _call(f"/generate/status/{job}")["generations"][0]
            if gen.get("censored"):
                raise RuntimeError("image was filtered; rewording the prompt helps")
            data = urllib.request.urlopen(urllib.request.Request(gen["img"], headers={"User-Agent": "studio-pipeline/1.0"}), timeout=120).read()
            out.parent.mkdir(parents=True, exist_ok=True)
            Image.open(io.BytesIO(data)).convert("RGB").save(out)
            return out
        if not state.get("is_possible", True):
            raise RuntimeError("no free worker can run this model right now")
    raise TimeoutError("AI Horde queue took too long")


def generate(ep_id: str, redo: list[str] | None = None, workers: int = 2) -> None:
    ep_dir = EPISODES / ep_id
    shots = load_json(ep_dir / "shotlist.json")
    if not shots:
        sys.exit(f"No shot list for {ep_id}; run make_episode with --plan first.")
    show = show_config()
    model = show.get("free_image_model", "AlbedoBase XL (SDXL)")
    todo = [s for s in shots if (redo and Path(s["file"]).stem in redo) or (not redo and not s["have"])]
    print(f"{ep_id}: generating {len(todo)} free pictures with {model} ({workers} at a time)...", flush=True)
    base_seed = int(show.get("seed", 1234))

    def one(s):
        out = ep_dir / s["file"]
        # Same scene -> related seeds so the look stays coherent; --redo picks a fresh seed.
        seed = random.randint(1, 2**31) if redo else base_seed + s["scene"] * 100 + s["shot"]
        for attempt in range(3):
            try:
                horde_image(s["prompt"], out, seed, model)
                lib = ASSETS / "locations" / f"{slug(s['location'])}.png"
                if not s["characters"] and not lib.exists():
                    shutil.copy(out, lib)  # reuse this place in later episodes for free
                print(f"  ok   {s['file']}", flush=True)
                return True
            except Exception as exc:
                print(f"  retry {s['file']} ({exc})", flush=True)
                time.sleep(30 * (attempt + 1))
        print(f"  FAIL {s['file']} (it'll use a title card; run again later)", flush=True)
        return False

    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(one, todo))
    print(f"done: {sum(results)}/{len(todo)} pictures")


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        sys.exit(__doc__)
    redo = args[args.index("--redo") + 1 :] if "--redo" in args else None
    generate(args[0], redo)
