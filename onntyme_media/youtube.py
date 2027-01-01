"""Publishing kit for a finished video: YouTube titles, description with chapters, tags.

Gemini writes the words. Everything YouTube would reject is enforced here in code, and chapter
times come from the real scene lengths, never from the model.

Title formulas and checks adapted from github.com/pedrambuilds/youtube-agent-skill (MIT).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

from .director import TRANSITIONS, Production
from .editor import TRANSITION_SECONDS

TITLE_MAX = 100        # YouTube refuses longer titles
TITLE_PHONE = 60       # about where a phone cuts a title off
DESCRIPTION_MAX = 5000
TAGS_MAX = 500         # all tags together, counted YouTube's way
CHAPTER_MIN = 10       # seconds
CHAPTERS_MIN = 3       # YouTube ignores chapters when there are fewer

FORMULAS = (
    "I Tried X for 30 Days",
    "X vs Y",
    "Stop Doing X",
    "How I X",
    "The Truth About X",
    "X in 24 Hours",
    "Why X Fails",
    "$1 vs $1,000 X",
    "I Quit X",
    "7 X Mistakes",
    "Watch This Before You X",
    "Is X Worth It?",
    "X, Explained Simply",
    "The Easiest Way to X",
    "I Built X",
    "Every X, Ranked",
    "I Was Wrong About X",
    "X for Complete Beginners",
    "Do This, Not That",
    "100 Days of X",
    "The Only X You Need",
    "Best X Under $Y",
    "I Tested X So You Don't Have To",
    "How X Actually Works",
    "X Just Got Y",
    "Inside X",
    "X Is Dead",
    "What Happens When X",
    "The X Nobody Uses",
    "Beginner vs Pro X",
)

PROMPT = """You write YouTube titles and descriptions for a finished video.

The video's title, style and script, as JSON:
{production}

Write:
- `titles`: ten titles, each using a different formula that fits this video, best first. Aim for under {phone}
  characters. At most two words in capitals. Formulas: {formulas}.
- `description`: two short paragraphs. The first sentence says what the video is, using the phrase someone would
  search for. Plain spoken English. No timestamps, hashtags, links or emojis.
- `tags`: 10 to 15 search phrases, most important first, without #.
- `hashtags`: three single-word hashtags, without #.
- `scene_names`: exactly {scenes} names, one per scene in order, 2 to 5 words each.

Only promise what the script shows. Never invent numbers, results, people or links.
"""


class Draft(BaseModel):
    """What Gemini returns, before checks."""
    titles: list[str]
    description: str
    tags: list[str]
    hashtags: list[str]
    scene_names: list[str] = Field(description="One short name per scene, in order.")


@dataclass
class Kit:
    titles: list[str]
    description: str       # ready to paste: text, chapters (if the video is long enough), hashtags
    tags: list[str]
    chapters: list[tuple[int, str]] = field(default_factory=list)


def _line(text: str) -> str:
    """One clean line; YouTube rejects < and > in titles and descriptions."""
    return " ".join(re.sub(r"[<>]", "", text).split())


def check_titles(titles: list[str]) -> list[str]:
    """Drop titles YouTube would refuse and repeats; put ones a phone would cut, or that shout, last."""
    good, weak, seen = [], [], set()
    for raw in titles:
        title = _line(raw)
        if not title or len(title) > TITLE_MAX or title.lower() in seen:
            continue
        seen.add(title.lower())
        shouting = sum(1 for w in re.findall(r"[^\W\d_]+", title) if len(w) > 2 and w.isupper()) > 2
        (weak if len(title) > TITLE_PHONE or shouting else good).append(title)
    return good + weak


def check_tags(tags: list[str]) -> list[str]:
    """Keep tags in order until YouTube's 500 characters are used (a tag with spaces costs 2 extra)."""
    kept, seen, used = [], set(), 0
    for raw in tags:
        tag = _line(raw.replace(",", " ").replace("#", " "))
        cost = len(tag) + (2 if " " in tag else 0) + (1 if kept else 0)
        if not tag or tag.lower() in seen or used + cost > TAGS_MAX:
            continue
        seen.add(tag.lower())
        kept.append(tag)
        used += cost
    return kept


def chapters(prod: Production, names: list[str]) -> list[tuple[int, str]]:
    """Chapter starts from the scene lengths. Short scenes are merged; [] if YouTube wouldn't show them."""
    if len(names) != len(prod.scenes):
        return []
    starts, at = [], 0.0
    for scene in prod.scenes:
        starts.append(int(at))
        at += scene.seconds - (TRANSITION_SECONDS if TRANSITIONS.get(scene.transition) else 0)
    # the last scene has nothing to overlap with
    end = int(at + (TRANSITION_SECONDS if prod.scenes and TRANSITIONS.get(prod.scenes[-1].transition) else 0))

    found: list[tuple[int, str]] = []
    for start, name in zip(starts, names):
        if (not found or start - found[-1][0] >= CHAPTER_MIN) and end - start >= CHAPTER_MIN:
            found.append((start, _line(name) or f"Part {len(found) + 1}"))
    return found if len(found) >= CHAPTERS_MIN else []


def build_kit(prod: Production, draft: Draft, timed: bool = True) -> Kit:
    """Apply every check to a draft. timed=False when the real scene lengths aren't known."""
    titles = check_titles(draft.titles)
    if not titles:
        raise RuntimeError("No usable titles came back. Please try again.")
    marks = chapters(prod, draft.scene_names) if timed else []
    hashtags = list(dict.fromkeys(t for t in (re.sub(r"\W", "", h) for h in draft.hashtags) if t))[:3]
    tail = ""
    if marks:
        tail += "\n\n" + "\n".join(f"{t // 60}:{t % 60:02d} {name}" for t, name in marks)
    if hashtags:
        tail += "\n\n" + " ".join("#" + h for h in hashtags)
    body = re.sub(r"[<>]", "", draft.description).strip()[:DESCRIPTION_MAX - len(tail)]
    return Kit(titles, (body + tail).strip(), check_tags(draft.tags), marks)


class Publisher:
    def __init__(self, api_key: str, model: str, client=None):
        if client is None:
            if not api_key:
                raise RuntimeError("Set GEMINI_API_KEY (free at https://aistudio.google.com/apikey) to write titles.")
            from google import genai
            client = genai.Client(api_key=api_key)
        self.client = client
        self.model = model

    async def write(self, prod: Production, timed: bool = True) -> Kit:
        from google.genai import types

        config = types.GenerateContentConfig(response_mime_type="application/json", response_schema=Draft)
        prompt = PROMPT.format(production=prod.model_dump_json(), phone=TITLE_PHONE, scenes=len(prod.scenes),
                               formulas="; ".join(FORMULAS))
        resp = await self.client.aio.models.generate_content(model=self.model, contents=prompt, config=config)
        draft = resp.parsed if isinstance(resp.parsed, Draft) else Draft.model_validate(json.loads(resp.text))
        return build_kit(prod, draft, timed)
