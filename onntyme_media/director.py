"""The director: turns a brief into a script and shot list with Gemini.

The plan is plain JSON (see Production), so it can be saved, edited by hand and then
rendered: the same "edit the script before anything is generated" step Director tools offer.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

# Transition name -> ffmpeg xfade effect.
TRANSITIONS = {
    "cut": None,
    "dissolve": "fade",
    "black fade": "fadeblack",
    "slide": "slideleft",
    "clock wipe": "radial",
    "wipe": "wipeleft",
    "iris": "circleopen",
    "zoom": "zoomin",
}


class Character(BaseModel):
    name: str
    look: str = Field(description="Fixed visual description (age, face, hair, build, clothing) reused in every shot "
                                  "so the character looks the same throughout.")


class Scene(BaseModel):
    narration: str = Field(description="Voiceover for this scene, spoken aloud. One to three sentences.")
    visual: str = Field(description="What is on screen: subject, action, setting, lighting. No camera words.")
    camera: str = Field(description="Shot type and camera movement, e.g. 'slow push-in, close-up'.")
    characters: list[str] = Field(description="Names of characters visible in this scene.")
    seconds: float = Field(description="Planned length in seconds, 3 to 10.")
    transition: str = Field(description="Transition into the NEXT scene: " + ", ".join(TRANSITIONS))


class Production(BaseModel):
    title: str
    style: str = Field(description="One visual style applied to every shot, e.g. 'cinematic 35mm film, warm grade'.")
    characters: list[Character]
    scenes: list[Scene]

    def save(self, path: Path) -> Path:
        path.write_text(self.model_dump_json(indent=2))
        return path

    @classmethod
    def load(cls, path: Path) -> "Production":
        return cls.model_validate_json(Path(path).read_text())

    def script(self) -> str:
        """Readable script for showing to a person before rendering."""
        lines = [self.title, f"Style: {self.style}", ""]
        for c in self.characters:
            lines.append(f"{c.name}: {c.look}")
        for i, s in enumerate(self.scenes, 1):
            lines += ["", f"Scene {i} ({s.seconds:g}s, {s.camera}) -> {s.transition}",
                      f"  Shows: {s.visual}", f"  Says: {s.narration}"]
        return "\n".join(lines)


def shot_prompt(prod: Production, scene: Scene) -> str:
    """The image/video prompt for one scene, with every character's fixed look spelled out."""
    looks = [f"{c.name}: {c.look}" for c in prod.characters if c.name in scene.characters]
    parts = [scene.visual, f"Camera: {scene.camera}.", f"Style: {prod.style}."]
    if looks:
        parts.append("Characters: " + "; ".join(looks) + ".")
    return " ".join(parts)


DIRECTOR_PROMPT = """You are a film director and screenwriter making a short narrated video.

Brief: {brief}

Write a production plan with exactly {scenes} scenes for a {aspect} video.
- Hook the viewer in the first scene; end with a clear payoff or call to action if the brief is promotional.
- Narration is spoken aloud: natural sentences, no emojis, no hashtags, about 2.5 words per second of scene length.
- Describe each recurring character ONCE in `characters` with a precise, fixed look; refer to them by name in scenes.
- `visual` must be drawable as a single frame. Keep the style identical across scenes.
- Pick transitions that suit the mood; use "cut" for fast energy and "dissolve" or "black fade" for calm or time jumps.
"""


class Director:
    def __init__(self, api_key: str, model: str, client=None):
        if client is None:
            if not api_key:
                raise RuntimeError("Set GEMINI_API_KEY (free at https://aistudio.google.com/apikey) to write scripts.")
            from google import genai
            client = genai.Client(api_key=api_key)
        self.client = client
        self.model = model

    async def plan(self, brief: str, scenes: int = 5, aspect: str = "9:16") -> Production:
        from google.genai import types

        config = types.GenerateContentConfig(response_mime_type="application/json", response_schema=Production)
        prompt = DIRECTOR_PROMPT.format(brief=brief.strip(), scenes=scenes, aspect=aspect)
        resp = await self.client.aio.models.generate_content(model=self.model, contents=prompt, config=config)
        prod = resp.parsed if isinstance(resp.parsed, Production) else Production.model_validate(json.loads(resp.text))
        return normalise(prod)


def normalise(prod: Production) -> Production:
    for s in prod.scenes:
        s.seconds = min(max(float(s.seconds or 5), 3.0), 10.0)
        s.transition = s.transition.lower().strip() if s.transition.lower().strip() in TRANSITIONS else "dissolve"
    return prod

