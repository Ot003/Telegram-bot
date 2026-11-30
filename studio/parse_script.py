"""Turn an episode script into structured JSON (scenes -> lines).

Understands the common ways people write scripts, mixed freely:

  Scene headings   INT. KITCHEN - MORNING  /  EXT. PARK - NIGHT  /  SCENE 3: The diner
  Chat style       NIC: I burned the toast again.
  Screenplay       NIC                      (name alone in CAPS on its own line)
                   (sighing)                (optional parenthetical)
                   I burned the toast again.
  Narration        NARRATOR: ...   or any plain paragraph (treated as action /
                   narration and read by the narrator if `read_action` is on)
  Title            TITLE: The Pilot   (or a first line starting with "Episode")

Input can be .txt, .md, .fountain, .docx or .pdf.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

SCENE_RE = re.compile(
    r"^\s*(?:\d+\.?\s*)?(INT\.?|EXT\.?|INT\./EXT\.?|I/E\.?|SCENE\b|COLD OPEN\b|TAG\b)(.*)$",
    re.IGNORECASE,
)
CHAT_RE = re.compile(r"^\s*([A-Z][A-Za-z0-9 .'\-&]{0,30}?)\s*(\([^)]*\))?\s*:\s*(.+)$")
CUE_RE = re.compile(r"^\s*([A-Z][A-Z0-9 .'\-&]{0,30}?)\s*(\(.*\))?\s*$")
PAREN_RE = re.compile(r"^\s*\((.*)\)\s*$")
TRANSITION_RE = re.compile(r"^\s*(FADE (IN|OUT)|CUT TO|DISSOLVE TO|SMASH CUT|END OF EPISODE|THE END)\b.*$", re.I)
TITLE_RE = re.compile(r"^\s*(?:TITLE|EPISODE(?:\s+\d+)?)\s*[:\-–]\s*(.+)$", re.I)
NOT_NAMES = {"INT", "EXT", "FADE IN", "FADE OUT", "CUT TO", "THE END", "CONTINUED", "MORE", "CONT'D"}


def read_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".docx":
        import docx  # python-docx

        return "\n".join(p.text for p in docx.Document(str(path)).paragraphs)
    if suffix == ".pdf":
        try:
            return subprocess.run(
                ["pdftotext", "-layout", str(path), "-"], check=True, capture_output=True, text=True
            ).stdout
        except (FileNotFoundError, subprocess.CalledProcessError):
            from pypdf import PdfReader

            return "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)
    return path.read_text(encoding="utf-8", errors="replace")


def _clean_name(name: str) -> str:
    name = re.sub(r"\s*\((V\.?O\.?|O\.?S\.?|O\.?C\.?|CONT'?D)\)\s*", "", name, flags=re.I)
    return " ".join(name.split()).upper()


def parse(text: str, episode_id: str = "ep01") -> dict:
    lines = [ln.rstrip() for ln in text.replace("\r", "").split("\n")]
    episode = {"id": episode_id, "title": "", "scenes": []}
    scene = None
    speaker = None  # active screenplay-style speaker waiting for dialogue
    note = None

    def current_scene():
        nonlocal scene
        if scene is None:
            scene = {"heading": "OPENING", "action": [], "lines": []}
            episode["scenes"].append(scene)
        return scene

    def add_line(who, words, direction=None):
        words = " ".join(words.split())
        if not words:
            return
        current_scene()["lines"].append(
            {"speaker": _clean_name(who), "text": words, **({"direction": direction} if direction else {})}
        )

    for raw in lines:
        line = raw.strip().lstrip("*#> ").rstrip("*").strip()
        if not line:
            speaker = None if speaker and not note else speaker
            continue
        if not episode["title"] and (m := TITLE_RE.match(line)):
            episode["title"] = m.group(1).strip()
            continue
        if TRANSITION_RE.match(line):
            speaker = None
            continue
        if SCENE_RE.match(line) and (line.isupper() or line.upper().startswith(("SCENE", "INT", "EXT"))):
            scene = {"heading": line.upper(), "action": [], "lines": []}
            episode["scenes"].append(scene)
            speaker = note = None
            continue
        if speaker:
            if m := PAREN_RE.match(line):
                note = m.group(1)
                continue
            add_line(speaker, line, note)
            speaker, note = None, None
            continue
        if (
            (m := CHAT_RE.match(line))
            and m.group(1).strip().upper() not in NOT_NAMES
            and len(m.group(1).split()) <= 3
            and all(w[0].isupper() or not w[0].isalpha() for w in m.group(1).split())
        ):
            add_line(m.group(1), m.group(3), (m.group(2) or "").strip("()") or None)
            continue
        if (m := CUE_RE.match(line)) and line.upper() == line and any(c.isalpha() for c in line):
            name = _clean_name(m.group(1))
            if name not in NOT_NAMES and len(name.split()) <= 4:
                speaker, note = name, None
                continue
        # Anything else is action / narration.
        current_scene()["action"].append(line)
        current_scene()["lines"].append({"speaker": "ACTION", "text": line})

    episode["scenes"] = [s for s in episode["scenes"] if s["lines"] or s["action"]]
    return episode


def characters(episode: dict) -> list[str]:
    seen: dict[str, int] = {}
    for s in episode["scenes"]:
        for ln in s["lines"]:
            if ln["speaker"] != "ACTION":
                seen[ln["speaker"]] = seen.get(ln["speaker"], 0) + 1
    return sorted(seen, key=lambda k: -seen[k])


def word_count(episode: dict, include_action: bool = False) -> int:
    return sum(
        len(ln["text"].split())
        for s in episode["scenes"]
        for ln in s["lines"]
        if include_action or ln["speaker"] != "ACTION"
    )


if __name__ == "__main__":
    src = Path(sys.argv[1])
    ep = parse(read_text(src), src.stem)
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    data = json.dumps(ep, indent=2, ensure_ascii=False)
    if out:
        out.write_text(data, encoding="utf-8")
    else:
        print(data)
    print(
        f"{len(ep['scenes'])} scenes, characters: {', '.join(characters(ep))}, "
        f"~{word_count(ep) / 150:.1f} min of dialogue",
        file=sys.stderr,
    )
