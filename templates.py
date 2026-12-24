"""Video templates for common short-video niches.

Each template sets the hook style, scene count, script shape, Kokoro voice and
Pexels search words used by the AI script writer and the video maker.
"""
from __future__ import annotations

TEMPLATES = {
    "repair": {
        "name": "repair",
        "label": "Phone / computer repair",
        "hook_style": "bold",
        "scene_count": 4,
        "script_shape": "hook -> problem -> fix steps -> result -> call to action",
        "voice": "am_adam",
        "search_words": ["phone repair", "computer repair", "technician working"],
    },
    "salon": {
        "name": "salon",
        "label": "Salon / beauty",
        "hook_style": "warm",
        "scene_count": 5,
        "script_shape": "hook -> before -> process -> after -> call to action",
        "voice": "af_bella",
        "search_words": ["hair salon", "beauty treatment", "makeup"],
    },
    "food": {
        "name": "food",
        "label": "Food / restaurant",
        "hook_style": "playful",
        "scene_count": 4,
        "script_shape": "hook -> dish reveal -> making -> taste -> call to action",
        "voice": "af_nicole",
        "search_words": ["food cooking", "restaurant", "chef"],
    },
    "faceless": {
        "name": "faceless",
        "label": "Faceless explainer",
        "hook_style": "expert",
        "scene_count": 6,
        "script_shape": "hook -> fact -> explanation -> example -> takeaway -> call to action",
        "voice": "am_michael",
        "search_words": ["abstract background", "technology", "office"],
    },
}

ORDER = ["repair", "salon", "food", "faceless"]

HOOKS = {
    "bold": "Stop scrolling. This one matters:",
    "warm": "Here is a small tip that helps:",
    "playful": "Okay, this is worth 20 seconds:",
    "expert": "Here is what most people miss:",
    "fun": "Okay, this is worth 20 seconds:",
    "calm": "Here is a small tip that helps:",
}


def list_templates() -> list[dict]:
    return [TEMPLATES[k] for k in ORDER]


def get_template(name: str | None) -> dict:
    if name and name in TEMPLATES:
        return TEMPLATES[name]
    return TEMPLATES["faceless"]


def pick_template(client: dict | None = None, name: str | None = None) -> dict:
    if name and name in TEMPLATES:
        return TEMPLATES[name]
    niche = ((client or {}).get("niche") or "").lower()
    if any(w in niche for w in ("repair", "phone", "computer", "tech")):
        return TEMPLATES["repair"]
    if any(w in niche for w in ("salon", "hair", "beauty", "nail", "barber")):
        return TEMPLATES["salon"]
    if any(w in niche for w in ("food", "restaurant", "cafe", "cook", "bakery")):
        return TEMPLATES["food"]
    return TEMPLATES["faceless"]


def hook_for(style: str) -> str:
    s = (style or "").lower()
    for key, val in HOOKS.items():
        if key in s:
            return val
    return HOOKS["expert"]