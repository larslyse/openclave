"""Voice library and the owner's own pictures (voice_library.py, catalog.py).
Temp folders; Fish Audio is never called."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

import agent_voice
import agents
import catalog
import llm_tools
import main
import voice_library
from routes import library as library_routes

AGENT = "stash"


class VoiceLibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.own_voices, self.own_avatars = base / "lib" / "voices", base / "lib" / "avatars"
        self.own_voices.mkdir(parents=True)
        self.own_avatars.mkdir(parents=True)
        (base / "Agents" / agents.AGENTS[AGENT].folder).mkdir(parents=True)
        self.agent_file = base / "Agents" / agents.AGENTS[AGENT].folder / "agent.json"
        self.agent_file.write_text(json.dumps({"id": AGENT, "name": "Stash"}))
        for p in (patch.object(voice_library, "own_dir", lambda: self.own_voices),
                  patch.object(catalog, "own_avatars_dir", lambda: self.own_avatars),
                  patch.object(agents, "AGENTS_ROOT", base / "Agents"),
                  patch.object(library_routes, "AVATAR_DIR", base / "avatars")):
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(main.app)

    def test_catalog_voices_are_valid_and_unique(self):
        shared = voice_library._read(voice_library.CATALOG, False)
        files = list(voice_library.CATALOG.glob("*.json"))
        self.assertEqual(len(shared), len(files), "every catalog file loads")
        self.assertGreaterEqual(len(shared), 8)
        self.assertEqual(len({v["voice_id"] for v in shared}), len(shared), "no voice twice")
        for v in shared:
            self.assertTrue(v["name"] and v["language"] and v["description"], v["id"])

    def test_own_voices_first_and_apply(self):
        (self.own_voices / "old-rick.json").write_text(json.dumps(
            {"name": "Old Rick", "provider": "fish_audio", "voice_id": "a" * 32, "language": "en"}))
        (self.own_voices / "broken.json").write_text("{nope")
        data = self.client.get("/api/voice-library").json()
        first = data["voices"][0]
        self.assertEqual((first["id"], first["own"]), ("my-old-rick", True))
        self.assertNotIn("broken", [v["id"] for v in data["voices"]])
        r = self.client.post(f"/api/agents/{AGENT}/voice/library", json={"voice": "my-old-rick"})
        self.assertEqual(r.json()["voice"]["voice_id"], "a" * 32)
        self.assertEqual(agent_voice.get(AGENT)["name"], "Old Rick")
        self.assertEqual(json.loads(self.agent_file.read_text())["name"], "Stash", "the rest of agent.json stays")
        self.client.post(f"/api/agents/{AGENT}/voice/library", json={"voice": ""})
        self.assertIsNone(agent_voice.get(AGENT))
        self.assertEqual(self.client.post(f"/api/agents/{AGENT}/voice/library", json={"voice": "nope"}).status_code, 400)

    def test_find_voice_lists_the_library_even_when_search_fails(self):
        with patch.object(agent_voice, "search", side_effect=agent_voice.VoiceError("no key")), \
             patch("agent_tools.allowed", return_value={"find_voice"}):
            out = llm_tools._run_tool(AGENT, "find_voice", {"query": "calm", "language": "no"})
        self.assertIn("Ung norsk mann", out)
        self.assertNotIn("Warm and gentle", out, "only the language asked for")
        self.assertIn("refused: no key", out)

    def test_own_png_avatar(self):
        buf = io.BytesIO()
        Image.new("RGB", (80, 80), "red").save(buf, format="PNG")
        (self.own_avatars / "reba.png").write_bytes(buf.getvalue())
        (self.own_avatars / "notes.txt").write_text("ignored")
        lib = self.client.get("/api/avatar-library").json()["avatars"]
        self.assertEqual((lib[0]["id"], lib[0]["format"], lib[0]["own"]), ("my-reba", "png", True))
        self.assertEqual(self.client.get("/api/avatar-library/my-reba.png").status_code, 200)
        self.assertEqual(self.client.post(f"/api/agents/{AGENT}/avatar/library", json={"avatar": "my-reba"}).status_code, 200)
        self.assertTrue((library_routes.AVATAR_DIR / f"{AGENT}.png").exists())
        (self.own_avatars / "fake.png").write_bytes(b"not a picture")
        self.assertEqual(self.client.post(f"/api/agents/{AGENT}/avatar/library", json={"avatar": "my-fake"}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
