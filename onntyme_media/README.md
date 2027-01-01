# OnnTyme Media

Brief in, finished video out. You describe a video; OnnTyme Media writes the script and shot list, draws each scene, records a voiceover, and edits it all into one MP4 with transitions. It works like OpenArt's Director Mode, but you own the code and can swap the AI models underneath.

```
brief ─► director.py ─► production.json ─► visuals.py ─┐
         (Gemini: script,   (edit it if you   (one image or  ├─► editor.py ─► final.mp4
          shot list,         like)             clip/scene)    │    (ffmpeg: Ken Burns,
          characters)                          voiceover.py ──┘     transitions, music)
                                               (edge-tts)
```

## Use it

**From Telegram:**
1. `/direct a 30-second trailer about a street racer chasing one last win`. The bot sends the script and what it will cost.
2. `/go` makes it. Or `/direct` again to rewrite, or `/quality` to change the look first.
3. `/youtube` writes up to ten titles, a description and tags for the last video, ready to copy. Chapters are added when the video is long enough for YouTube to show them (three or more of 10 seconds each). Nothing is uploaded.

| `/quality` | Looks like | Cost for a ~30 s video |
|---|---|---|
| `draft` | Title cards with the narration. For checking the story. | Free |
| `standard` | AI pictures with slow camera moves | Well under $1 |
| `cinematic` | A real AI video clip per scene (Seedance 2.0 Fast) | Roughly $8–10 |

The bot shows its own estimate before every `/go`.

**From the command line:**

```bash
python -m onntyme_media make "a 30-second ad for a barbershop in Atlanta" --aspect 9:16 --quality cinematic
python -m onntyme_media plan "music video for a lo-fi track about late nights" -o night.json
#   ...edit night.json (narration, visuals, camera, transitions, lengths)...
python -m onntyme_media render night.json --music beat.mp3
```

Output goes to `media_output/<date>-<title>/`: `final.mp4`, `production.json`, and the scene images, clips and narration it was built from.

## Pieces

| File | Job |
|---|---|
| `director.py` | Gemini writes the plan: title, one visual style, characters with a fixed look, and scenes (narration, visual, camera, length, transition) |
| `visuals.py` | Draws scenes: title cards (draft), AI pictures (standard), or AI pictures turned into clips (cinematic). If a clip fails, that scene falls back to its picture so the video still finishes. |
| `voiceover.py` | Narration and the assistant's spoken replies (edge-tts, free) |
| `editor.py` | ffmpeg: slow zoom on stills, fits clips, crossfades scenes, mixes optional music |
| `youtube.py` | Gemini writes titles, description and tags; code enforces YouTube's limits and times the chapters from the real scenes |
| `pipeline.py` | Runs the steps; scenes render in parallel |

**Consistent characters.** Each character is described once and that description goes into every shot. With `FAL_EDIT_MODEL` set, each character also gets one reference portrait, and every scene they appear in is drawn from those portraits, so faces stay the same.

**Transitions.** These are the same seven OpenArt offers, plus a hard cut: `cut`, `dissolve`, `black fade`, `slide`, `clock wipe`, `wipe`, `iris`, `zoom`.

## What it costs

| Part | Cost |
|---|---|
| Script (Gemini) | Free tier key from aistudio.google.com |
| Voiceover (edge-tts) | Free |
| Editing (ffmpeg) | Free |
| Pictures and clips | See the `/quality` table above. You pay fal.ai directly, per generation: [fal.ai/pricing](https://fal.ai/pricing) |

Model ids change often. Pick current ones at [fal.ai/models](https://fal.ai/models) and set `FAL_IMAGE_MODEL`, `FAL_EDIT_MODEL` and `FAL_VIDEO_MODEL` in `.env` (see `.env.example`).

## Next steps

- Add more providers in `visuals.py` (anything with `prepare()` and `render()`), such as Higgsfield, Runway or a local ComfyUI.
- Per-character voices for dialogue (edge-tts has many voices).
- Burned-in captions from the narration text.
