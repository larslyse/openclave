"""NUKE (nuke.py): backup, compressed history, purged agents, wipe.
Temp vault and state; the model is faked; nothing restarts."""
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import agents
import channels
import claves
import main
import nuke
import room
import service_settings
import vault


def fake_model(system, text, max_tokens, agent_id):
    return "- merged notes" if system == nuke.AGENT_PROMPT else "- a decision worth keeping"


class NukeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        (self.base / "Agents").mkdir()
        for p in (patch.object(vault, "AGENTS_ROOT", self.base / "Agents"),
                  patch.object(claves, "root", lambda: self.base / "Claves"),
                  patch.object(service_settings, "SETTINGS_FILE", self.base / "settings.json"),
                  patch.object(room, "ROOM_FILE", self.base / "state" / "room.jsonl"),
                  patch.object(room, "CONVERSATIONS_FILE", self.base / "state" / "room.json"),
                  patch.object(channels, "STATE_FILE", self.base / "state" / "channels.json"),
                  patch.object(nuke, "BACKUP_DIR", self.base / "backups"),
                  patch.dict(nuke._STATUS, {"state": "idle"}, clear=True)):
            p.start()
            self.addCleanup(p.stop)
        (self.base / "state").mkdir()
        (self.base / "state" / "room.jsonl").write_text('{"seq": 1}\n')
        self.manager = agents.manager_id()
        self.ids = list(agents.AGENTS)
        for a in self.ids:
            root = vault.agent_root(a)
            root.mkdir(parents=True)
            (root / "persona.md").write_text(f"# Persona\nCalm {a}.\n")
            (root / "mission.md").write_text(f"Mission of {a}.\n")
            cid = vault.new_conversation_id()
            vault.append_turn(a, cid, "user", "Where did I put the drill bits? " * 20, first_message="Drill bits")
            vault.append_turn(a, cid, "assistant", "Shelf B, blue box. " * 30)
        self.client = TestClient(main.app)

    def run_nuke(self, **kw):
        args = dict(scope=nuke.ALL, keep_history=True, purge_agents=False, purge_manager=False, confirm="NUKE")
        args.update(kw)
        return nuke.start(**args, run_async=False, generate=fake_model, restart=lambda: False)

    def test_preview_counts_and_changes_nothing(self):
        p = self.client.get("/api/nuke").json()
        self.assertEqual(p["chats"], len(self.ids))
        self.assertEqual(p["rooms"], 1)
        self.assertEqual(p["manager"], self.manager)
        self.assertTrue(all(vault.list_conversations(a) for a in self.ids))

    def test_needs_the_confirm_word(self):
        r = self.client.post("/api/nuke", json={"confirm": "nuke it"})
        self.assertEqual(r.status_code, 409)
        self.assertTrue(all(vault.list_conversations(a) for a in self.ids))

    def test_chats_only_keeps_agents_and_writes_history(self):
        s = self.run_nuke()
        self.assertEqual(s["state"], "done", s.get("error"))
        for a in self.ids:
            self.assertEqual(vault.list_conversations(a), [])
            self.assertTrue((vault.agent_root(a) / "persona.md").exists())
        self.assertFalse((self.base / "state" / "room.jsonl").exists())
        history = (self.base / s["files"][0]).read_text()
        self.assertIn("# Nuked chat history", history)
        self.assertIn("- a decision worth keeping", history)  # one chat each: no merge pass
        self.assertIn("Chats: Drill bits", history)
        self.assertEqual(s["removed_agents"], [])
        with tarfile.open(s["backup"]) as tar:
            names = tar.getnames()
        self.assertTrue(any(n.endswith(".md") and "/conversations/" in n for n in names), "backup holds the chats")
        self.assertIn("state/room.jsonl", names)

    def test_several_chats_are_merged_per_agent(self):
        a = self.ids[0]
        cid = vault.new_conversation_id()
        vault.append_turn(a, cid, "user", "Which glue for PLA? " * 30, first_message="Glue")
        vault.append_turn(a, cid, "assistant", "CA glue works. " * 30)
        s = self.run_nuke()
        history = (self.base / s["files"][0]).read_text()
        section = history.split(f"## {agents.AGENTS[a].name}\n", 1)[1].split("\n## ", 1)[0]
        self.assertIn("- merged notes", section)
        self.assertIn("2 chats", section)

    def test_purge_agents_keeps_manager_and_writes_personas(self):
        s = self.run_nuke(keep_history=False, purge_agents=True)
        self.assertEqual(s["state"], "done", s.get("error"))
        self.assertTrue(vault.agent_root(self.manager).exists())
        self.assertEqual(vault.list_conversations(self.manager), [])
        others = [a for a in self.ids if a != self.manager]
        self.assertTrue(all(not vault.agent_root(a).exists() for a in others))
        self.assertEqual(sorted(s["removed_agents"]), sorted(others))
        text = (self.base / s["files"][0]).read_text()
        self.assertNotIn(f"## {agents.AGENTS[self.manager].name}\n", text)
        self.assertIn(f"Mission of {others[0]}.", text)
        self.assertIn("### Persona\n\nCalm", text, "the file's own heading folds into the section")

    def test_purge_manager_too(self):
        s = self.run_nuke(keep_history=False, purge_agents=True, purge_manager=True)
        self.assertTrue(all(not vault.agent_root(a).exists() for a in self.ids))
        self.assertIn(self.manager, s["removed_agents"])

    def test_one_clave_leaves_the_rest(self):
        service_settings.update({"multiple_claves": True})
        others = [a for a in self.ids if a != self.manager]
        inside, outside = others[0], others[1]
        made = claves.create("Garage", members=[inside])
        (self.base / "state" / f"room-{made['id']}.jsonl").write_text('{"seq": 1}\n')
        p = nuke.preview(made["id"])
        self.assertEqual([a["id"] for a in p["agents"]], [inside], "the manager isn't part of one clave")
        s = self.run_nuke(scope=made["id"], keep_history=False, purge_agents=True)
        self.assertEqual(s["state"], "done", s.get("error"))
        self.assertFalse(vault.agent_root(inside).exists())
        self.assertTrue(vault.list_conversations(outside))
        self.assertTrue(vault.list_conversations(self.manager))
        self.assertTrue((self.base / "state" / "room.jsonl").exists())
        self.assertFalse((self.base / "state" / f"room-{made['id']}.jsonl").exists())
        self.assertEqual(claves.list_claves(), [])

    def test_refuses_while_an_agent_is_replying(self):
        a = self.ids[0]
        req = vault.conversations_dir(a) / "requests"
        req.mkdir()
        (req / "r1.json").write_text('{"status": "running"}')
        with self.assertRaises(nuke.NukeError):
            self.run_nuke()
        self.assertTrue(vault.list_conversations(a))


if __name__ == "__main__":
    unittest.main()
