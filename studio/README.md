# Studio: Season 1 episode pipeline

This folder turns a written script into a finished episode, with no editing by hand:

```
script (.txt/.docx/.pdf)  ->  scenes + characters  ->  free AI voices for every line
   ->  pictures for every scene (AI images, slow camera moves)  ->  burned-in subtitles
   ->  title card + end card + optional music  ->  ep01.mp4 (16:9, YouTube)
                                               ->  ep01_teaser.mp4 (9:16, TikTok / Reels / Shorts)
                                               ->  ep01.srt (captions for YouTube)
```

## Season plan
* 10 episodes, one per week, each 10-15 minutes long.
* 10-15 minutes is about **1,500-2,200 spoken words** (roughly 150 words per minute).
  `--plan` prints each script's estimated length before anything renders.

## Per episode

1. Put the script in `studio/scripts/`, named `ep01.txt`, `ep02.docx`, and so on.
2. Check it: `python -m studio.make_episode studio/scripts/ep01.txt --plan`
   This lists the scenes, the characters, the estimated minutes and the pictures needed (`episodes/ep01/shotlist.json`).
3. Pictures are made automatically and for free by AI Horde (community GPUs, no account needed), about 30-60 seconds each.
   To regenerate a shot you don't like: `python -m studio.images ep01 --redo s03_2`
   Your own pictures can replace any shot: save them as `episodes/ep01/images/s01_1.png`, `s01_2.png`, ... (scene number, then shot number).
   A picture saved as `assets/locations/<location-name>.png` is reused in every episode set there,
   for example `assets/locations/nic-s-kitchen.png`. Any picture that's still missing becomes a title card, so the episode always renders.
4. Render: `python -m studio.make_episode studio/scripts/ep01.txt`
   The output goes to `episodes/ep01/out/`.

To render the whole season at once: `python -m studio.make_episode --all`

## Script formats it understands (mixing them is fine)
```
TITLE: The Burnt Batch
INT. NIC'S KITCHEN - MORNING          <- scene heading (INT./EXT./SCENE ...)
Smoke pours out of the toaster.       <- action (narrated only if "narrate_action": true)
NIC                                   <- screenplay style: name in CAPS, then the line
(coughing)
Okay, okay! I get it!
MAYA: You know there's a dial, right? <- chat style also works
```
See `scripts/_example_ep00.txt`. Files whose names start with `_` are skipped by `--all`.

## Settings
* `show.json`: show title, art style (it goes into every image prompt), timing, subtitles and music volume.
* `cast.json`: one entry per character. Characters are added automatically the first time they appear.
  Set each one's **voice** and **look**. The look text keeps the character consistent across all 10 episodes.
* Music (optional): `assets/music/theme.mp3` plays on the title and end cards. `assets/music/bed.mp3` plays quietly under the whole episode.
* Custom title art (optional): `assets/title_card.png`.
* To replace a single line's audio with your own recording or a paid AI voice, save it as
  `episodes/ep01/audio_override/s03_l012.mp3`. The line IDs are listed in `episodes/ep01/lines.json`.

## Costs
* Voices: **free** (Microsoft neural voices through edge-tts).
* Rendering: free (ffmpeg).
* Pictures: **free** (AI Horde, SDXL model "AlbedoBase XL"). A free key from https://aihorde.net/register
  saved as the `AI_HORDE_KEY` environment variable gets you through the queue faster. It's optional.
* **Total cost: $0.**
* Tip: the image model draws one character much more reliably than two. Give every main character a distinctive,
  specific `look` (hair, clothes, colors) in cast.json so they stay recognizable from episode to episode.

## Setup on any computer
```
pip install -r studio/requirements.txt     # plus ffmpeg installed on the system
```
