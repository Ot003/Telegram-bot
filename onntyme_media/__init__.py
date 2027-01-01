"""OnnTyme Media: brief in, finished video out.

A Director-style pipeline: Gemini writes the script and shot list, a visual provider
draws each scene (or animates it), edge-tts reads the narration, and ffmpeg cuts it
together with transitions. See onntyme_media/README.md.
"""

from .director import Character, Production, Scene, TRANSITIONS
from .pipeline import make_video, plan_video, render_video, render_with_supercool, youtube_kit

__all__ = ["Character", "Production", "Scene", "TRANSITIONS", "make_video", "plan_video", "render_video", "render_with_supercool",
           "youtube_kit"]
