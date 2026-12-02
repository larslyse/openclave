"""Voice library: ready voices any agent can use in voice mode.

Two layers, like the avatar library (catalog.avatar_library):

- catalog/voices/<id>.json in the repo: shared voices anyone can contribute
  (catalog/README.md, "Contributing a voice");
- OPENCLAVE_HOME/library/voices/<id>.json: the owner's own voices, never in
  the repo. They are listed first, with ids "my-<id>".

A file holds {name, provider, voice_id, language, gender, description,
added_by}. Only Fish Audio voices for now (agent_voice.py speaks them), so
playing a sample or speaking needs FISH_AUDIO_API_KEY; the list shows anyway.
Picking one writes {"voice": {provider, voice_id, name}} into agent.json,
exactly what set_voice does.
"""
import json
import os
import re
import threading
from pathlib import Path

import agent_voice
import agents
from config import CONFIG
from state_io import save_json

CATALOG = Path(__file__).parent / "catalog" / "voices"
OWN_PREFIX = "my-"
PROVIDERS = {"fish_audio"}
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
_SAMPLES: dict[str, str | None] = {}
_SAMPLES_LOCK = threading.Lock()


def own_dir() -> Path:
    return CONFIG.home / "library" / "voices"


def available() -> bool:
    return bool(os.environ.get("FISH_AUDIO_API_KEY"))


def _read(folder: Path, own: bool) -> list[dict]:
    out = []
    for f in sorted(folder.glob("*.json")) if folder.is_dir() else ():
        if not _ID_RE.fullmatch(f.stem):
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("provider") not in PROVIDERS \
                or not agent_voice._VOICE_ID_RE.fullmatch(str(data.get("voice_id", ""))):
            continue
        out.append({
            "id": (OWN_PREFIX if own else "") + f.stem,
            "name": str(data.get("name") or f.stem)[:60],
            "provider": data["provider"],
            "voice_id": data["voice_id"],
            "language": str(data.get("language") or "")[:8],
            "gender": str(data.get("gender") or "")[:12],
            "description": str(data.get("description") or "")[:200],
            "added_by": str(data.get("added_by") or "")[:60],
            "own": own,
        })
    return out


def listing() -> list[dict]:
    """The owner's voices first, then the shared catalog."""
    return _read(own_dir(), True) + _read(CATALOG, False)


def get(voice: str) -> dict:
    for v in listing():
        if v["id"] == voice:
            return v
    raise KeyError(f"No voice called {voice!r} in the voice library.")


def apply(agent_id: str, voice: str) -> dict:
    """Give an agent a library voice ("" = back to the default voice)."""
    f = agents.AGENTS_ROOT / agents.AGENTS[agent_id].folder / agents.AGENT_FILE
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {"id": agent_id}
    if voice:
        v = get(voice)
        data["voice"] = {"provider": v["provider"], "voice_id": v["voice_id"], "name": v["name"]}
    else:
        data.pop("voice", None)
    save_json(f, data, ensure_ascii=False)
    return data.get("voice") or {}


def sample(voice: str) -> str | None:
    """A playable sample URL (looked up at Fish Audio once per run)."""
    v = get(voice)
    with _SAMPLES_LOCK:
        if v["voice_id"] in _SAMPLES:
            return _SAMPLES[v["voice_id"]]
    url = agent_voice.lookup(v["voice_id"]).get("sample")
    with _SAMPLES_LOCK:
        _SAMPLES[v["voice_id"]] = url
    return url


def for_tool(language: str | None) -> list[dict]:
    """Library voices for find_voice: the language asked for (all when none)."""
    lang = (language or "").lower()[:2]
    return [v for v in listing() if not lang or v["language"][:2] in (lang, "")]
