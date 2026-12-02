"""Nuke: start fresh, keep a compressed history to reuse later.

The home page's NUKE button (under a flip-up cover) opens a dialog where the
owner picks a scope (everything, or one clave when there are several) and
what to keep. Then, in a background job:

1. backup  -> a .tgz of everything in scope goes to <state>/nuke-backups/
             first, so a nuke can always be undone by hand;
2. history -> (optional) every chat, live and archived, is squeezed by a fast
             model into a few bullets, then each agent's bullets are merged
             into one short section: Nuked/<stamp>/chat-history.md beside
             the Agents folder. Archived chats reuse their recap card;
3. agents  -> (optional) Nuked/<stamp>/purged-agents.md holds each agent's
             persona and mission in full, plus model, tools and clave;
4. wipe    -> chats only: each agent's conversations/ (and chat folders) and
             the group chats in scope go; the agents stay.
             With agents: the agent folders (and, for everything, the claves
             and channels) go too. The manager stays, chats wiped, unless the
             owner also ticks "purge the manager".

Removing agents restarts the service, since every agent has its own routes.
The model is off without an Anthropic key: the history then lists titles and
recap lines only.
"""
import json
import shutil
import tarfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path

import agents
import claves
import llm_client
import recaps
import vault
from config import CONFIG

ALL = "all"
CONFIRM_WORD = "NUKE"
MODEL_ID = recaps.MODEL_ID
SHORT_CHARS = 400      # a chat this small is kept as its title only
WORKERS = 4
CHAT_PROMPT = (
    "You compress a chat between a person and their AI assistant into what is worth keeping for later reuse: "
    "decisions, results, facts about the person or their things, concrete names and numbers, open items. "
    "Drop everything else. Reply with at most 3 terse bullets ('- '), at most 15 words each, in English. "
    "If nothing is worth keeping, reply with exactly NOTHING."
)
AGENT_PROMPT = (
    "Below are compressed notes from all chats one AI agent had with its owner. Merge them into the shortest "
    "useful record someone could reuse later: at most 12 terse bullets ('- '), in English, most important first, "
    "merging duplicates. Keep concrete names, numbers and decisions. Start unfinished things with 'Open: '. "
    "No intro, no headings."
)

BACKUP_DIR = Path(CONFIG.state_path("nuke-backups"))
_LOCK = threading.Lock()
_STATUS: dict = {"state": "idle"}


class NukeError(RuntimeError):
    pass


# ── what is in scope ────────────────────────────────────────────────────────

def _scope(scope: str) -> tuple[str, list[str]]:
    """(scope name, agent ids). One clave = its own members, not the manager
    (it belongs to every clave)."""
    if scope == ALL:
        return "Everything", list(agents.AGENTS)
    try:
        clave = claves.get(scope)
    except KeyError:
        raise NukeError("That clave doesn't exist any more.")
    manager = agents.manager_id()
    return clave.name, [a for a in clave.as_dict()["members"] if a != manager]


def _chats(agent_id: str) -> list[dict]:
    live = [{**c, "archived": False} for c in vault.list_conversations(agent_id)]
    old = [{**c, "archived": True} for c in vault.list_archived_conversations(agent_id)]
    return live + old


def _room_files(scope: str) -> list[Path]:
    import room
    base = Path(room.ROOM_FILE)
    if scope == ALL:
        return sorted(p for p in base.parent.glob("room*.jsonl*") if p.is_file())
    return [p for p in (base.with_name(f"room-{scope}.jsonl"),) if p.exists()]


def preview(scope: str = ALL) -> dict:
    """What a nuke of this scope would remove; changes nothing."""
    name, ids = _scope(scope)
    manager = agents.manager_id()
    rows = []
    for a in ids:
        try:
            n = len(_chats(a))
        except (OSError, KeyError):
            n = 0
        rows.append({"id": a, "name": agents.AGENTS[a].name, "chats": n, "manager": a == manager})
    clave_list = [{"id": c.id, "name": c.name} for c in claves.list_claves()] if claves.enabled() else []
    return {
        "scope": scope, "scope_name": name, "agents": rows,
        "chats": sum(r["chats"] for r in rows), "rooms": len(_room_files(scope)),
        "manager": manager if scope == ALL else None,
        "claves": clave_list, "llm": recaps.available(), "busy": _busy(ids),
        "status": status(),
    }


def _busy(ids: list[str]) -> list[str]:
    """Agents with a message queued or running."""
    out = []
    for a in ids:
        d = vault.conversations_dir(a) / "requests"
        for f in d.glob("*.json") if d.exists() else ():
            try:
                if json.loads(f.read_text(encoding="utf-8")).get("status") in {"queued", "running"}:
                    out.append(agents.AGENTS[a].name)
                    break
            except (OSError, ValueError):
                continue
    return out


def status() -> dict:
    with _LOCK:
        return dict(_STATUS)


def _set(**fields) -> None:
    with _LOCK:
        _STATUS.update(fields)


# ── the job ─────────────────────────────────────────────────────────────────

def start(scope: str, keep_history: bool, purge_agents: bool, purge_manager: bool, confirm: str,
          *, run_async: bool = True, generate=None, restart=None) -> dict:
    if (confirm or "").strip() != CONFIRM_WORD:
        raise NukeError(f"Type {CONFIRM_WORD} to confirm.")
    name, ids = _scope(scope)
    if not ids:
        raise NukeError("Nothing to nuke in that scope.")
    busy = _busy(ids)
    if busy:
        raise NukeError(f"Wait until {', '.join(busy)} has finished replying.")
    with _LOCK:
        if _STATUS.get("state") == "running":
            raise NukeError("A nuke is already running.")
        _STATUS.clear()
        _STATUS.update(state="running", phase="Backing up", done=0, total=0, scope_name=name)
    opts = {"scope": scope, "ids": ids, "keep_history": keep_history, "purge_agents": purge_agents,
            "purge_manager": purge_manager and purge_agents and scope == ALL,
            "generate": generate, "restart": restart}
    if run_async:
        threading.Thread(target=_run, args=(opts,), name="openclave-nuke", daemon=True).start()
    else:
        _run(opts)
    return status()


def _run(o: dict) -> None:
    try:
        stamp = datetime.now().strftime("%Y-%m-%d %H%M")
        backup = _backup(o["scope"], o["ids"], stamp)
        out_dir = vault.AGENTS_ROOT.parent / "Nuked" / stamp
        written = []
        if o["keep_history"]:
            written.append(_write_history(o["ids"], o["scope"], out_dir, backup, o["generate"]))
        if o["purge_agents"]:
            gone = [a for a in o["ids"] if a != agents.manager_id() or o["purge_manager"]]
            if gone:
                written.append(_write_agents(gone, out_dir, backup))
        _set(phase="Wiping")
        removed = _wipe(o)
        restarting = False
        if removed:
            restart = o["restart"] or _restart
            restarting = bool(restart())
        rel = [str(p.relative_to(vault.AGENTS_ROOT.parent)) for p in written]
        _set(state="done", phase="Done", files=rel, backup=str(backup),
             removed_agents=removed, restarting=restarting)
    except Exception as exc:  # noqa: BLE001 -- reported in the dialog
        _set(state="error", error=str(exc) or exc.__class__.__name__)


def _restart() -> bool:
    import updater
    mode = updater.restart_mode()
    if mode:
        updater.restart_self(mode, delay=3)
    return bool(mode)


def _backup(scope: str, ids: list[str], stamp: str) -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    target = BACKUP_DIR / f"nuke-{stamp.replace(' ', '-')}.tgz"
    with tarfile.open(target, "w:gz") as tar:
        for a in ids:
            if vault.agent_root(a).exists():
                tar.add(vault.agent_root(a), arcname=f"Agents/{agents.AGENTS[a].folder}")
        croot = claves.root()
        if croot.exists():
            tar.add(croot, arcname="Claves")
        import channels
        import room
        for p in _room_files(scope) + [Path(room.CONVERSATIONS_FILE), Path(channels.STATE_FILE)]:
            if p.exists():
                tar.add(p, arcname=f"state/{p.name}")
    return target


# ── history ─────────────────────────────────────────────────────────────────

def _ask(system: str, text: str, max_tokens: int, agent_id: str) -> str:
    import anthropic
    r = anthropic.Anthropic().messages.create(
        model=MODEL_ID, max_tokens=max_tokens, thinking={"type": "disabled"}, system=system,
        messages=[{"role": "user", "content": text}])
    llm_client.log_usage(agent_id, "anthropic", MODEL_ID,
                         {"input_tokens": r.usage.input_tokens or 0, "output_tokens": r.usage.output_tokens or 0}, None)
    return "".join(b.text for b in r.content if b.type == "text").strip()


def _transcript(agent_id: str, chat: dict) -> str:
    convo = vault.get_conversation(agent_id, chat["id"], archived=chat["archived"])
    if not convo:
        return ""
    parts = [f"(Earlier, summarised: {convo['summary']})"] if convo.get("summary") else []
    parts += [f"{'Person' if t['role'] == 'user' else 'Assistant'}: {t['content'].strip()}" for t in convo["turns"]]
    text = "\n\n".join(parts)
    if len(text) > recaps.MAX_INPUT:
        half = recaps.MAX_INPUT // 2
        text = text[:half] + "\n\n[…]\n\n" + text[-half:]
    return text


def _chat_notes(agent_id: str, chat: dict, llm: bool, generate) -> str:
    """A few bullets for one chat ("" when nothing is worth keeping)."""
    if chat["archived"]:
        card = recaps.card(agent_id, chat["id"]) or {}
        if card.get("about"):
            line = f"- {card['about']}"
            return line + (f"\n- Open: {card['open_ends']}" if card.get("open_ends") else "")
    if not llm:
        return ""
    text = _transcript(agent_id, chat)
    if len(text) < SHORT_CHARS:
        return ""
    try:
        reply = (generate or _ask)(CHAT_PROMPT, f"Chat title: {chat['title']}\n\n{text}", 200, agent_id)
    except Exception:  # noqa: BLE001 -- one failed chat keeps its title only
        return ""
    return "" if reply.upper().startswith("NOTHING") else reply


def _write_history(ids: list[str], scope: str, out_dir: Path, backup: Path, generate) -> Path:
    llm = bool(generate) or recaps.available()
    per_agent = {a: _chats(a) for a in ids}
    jobs = [(a, c) for a in ids for c in per_agent[a]]
    _set(phase="Summarising chats", done=0, total=len(jobs) + len(ids))
    notes: dict[tuple[str, str], str] = {}

    def one(job):
        a, c = job
        notes[(a, c["id"])] = _chat_notes(a, c, llm, generate)
        with _LOCK:
            _STATUS["done"] = _STATUS.get("done", 0) + 1

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(one, jobs))

    _set(phase="Merging per agent")
    name, _ = _scope(scope)
    total = sum(len(v) for v in per_agent.values())
    lines = [
        "# Nuked chat history", "",
        f"Nuked {datetime.now():%Y-%m-%d %H:%M} · scope: {name} · {len(ids)} agents · {total} chats  ",
        f"Full backup: `{backup}`", "",
    ]
    for a in ids:
        cfg = agents.AGENTS[a]
        chats = per_agent[a]
        if not chats:
            continue
        bits = [f"[{c['title']}]\n{notes[(a, c['id'])]}" for c in chats if notes.get((a, c["id"]))]
        body = ""
        if bits and llm and len(bits) > 1:
            try:
                body = (generate or _ask)(AGENT_PROMPT, f"Agent: {cfg.name} ({cfg.tagline})\n\n" + "\n\n".join(bits),
                                          700, a)
            except Exception:  # noqa: BLE001 -- fall back to the raw chat bullets
                body = ""
        if not body:
            body = "\n".join(notes[(a, c["id"])] for c in chats if notes.get((a, c["id"]))) or "- (nothing worth keeping)"
        with _LOCK:
            _STATUS["done"] = _STATUS.get("done", 0) + 1
        titles = " · ".join(f"{c['title']}{' (' + str(c['date'])[:10] + ')' if c.get('date') else ''}" for c in chats)
        lines += [f"## {cfg.name}", f"*{cfg.tagline}* · {len(chats)} chats", "", body.strip(), ""]
        if titles:
            lines += [f"Chats: {titles}", ""]
    out_dir.mkdir(parents=True, exist_ok=True)
    f = out_dir / "chat-history.md"
    f.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return f


def _body(path: Path) -> str:
    if not path.is_file():
        return ""
    _, body = vault.split_frontmatter(path.read_text(encoding="utf-8"))
    return body.strip()


def _demote(markdown: str, title: str) -> str:
    """Nest the file under "### <title>": drop its own matching top heading."""
    lines = markdown.splitlines()
    if lines and lines[0].lstrip("#").strip().lower() == title.lower():
        lines = lines[1:]
    return "\n".join(("###" + line) if line.startswith("#") else line for line in lines).strip()


def _write_agents(ids: list[str], out_dir: Path, backup: Path) -> Path:
    import agent_tools
    import llm_models
    _set(phase="Saving personas and missions")
    lines = ["# Purged agents", "",
             f"Purged {datetime.now():%Y-%m-%d %H:%M} · {len(ids)} agents. Persona and mission are copied in full "
             "so you can paste them into a new agent.  ", f"Full backup: `{backup}`", ""]
    for a in ids:
        cfg = agents.AGENTS[a]
        root = vault.agent_root(a)
        try:
            model = llm_models.display_name(llm_models.selected_model_id(a)) or llm_models.selected_model_id(a)
        except Exception:  # noqa: BLE001
            model = ""
        try:
            tools = ", ".join(sorted(agent_tools.selected_optional(a) or []))  # the extras picked for it
        except Exception:  # noqa: BLE001
            tools = ""
        clave = claves.clave_of(a)
        meta = [f"- **Tagline:** {cfg.tagline}", f"- **Colour:** {cfg.color}"]
        if cfg.roles:
            meta.append(f"- **Roles:** {', '.join(r for r in cfg.roles if r != agents.LEGACY_MANAGER)}")
        if model:
            meta.append(f"- **Model:** {model}")
        if tools:
            meta.append(f"- **Tools:** {tools}")
        if clave:
            meta.append(f"- **Clave:** {claves.name_of(clave)}")
        lines += [f"## {cfg.name}", "", *meta, "",
                  "### Persona", "", _demote(_body(root / "persona.md"), "Persona") or "(empty)", "",
                  "### Mission", "", _demote(_body(root / "mission.md"), "Mission") or "(empty)", ""]
    out_dir.mkdir(parents=True, exist_ok=True)
    f = out_dir / "purged-agents.md"
    f.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return f


# ── wipe ────────────────────────────────────────────────────────────────────

def _wipe(o: dict) -> list[str]:
    """Remove what's in scope. Returns the ids of agents removed."""
    import chat_jobs
    import chat_service
    import folders
    import room
    from state_io import load_json, save_json
    scope, ids = o["scope"], o["ids"]
    manager = agents.manager_id()
    gone = [a for a in ids if o["purge_agents"] and (a != manager or o["purge_manager"])]
    with ExitStack() as stack:
        stack.enter_context(chat_jobs._SUBMIT_LOCK)
        try:
            for a in ids:
                stack.enter_context(chat_service.agent_execution(a))
        except chat_service.AgentBusyError:
            raise NukeError("An agent got a new message during the nuke; nothing was wiped. "
                            "The backup and the history files are kept; try again.")
        busy = _busy(ids)
        if busy:
            raise NukeError(f"{', '.join(busy)} got a new message during the nuke; nothing was wiped. "
                            "The backup and the history files are kept; try again.")
        for a in ids:
            root = vault.agent_root(a)
            if a in gone:
                shutil.rmtree(root, ignore_errors=True)
                continue
            shutil.rmtree(root / "conversations", ignore_errors=True)
            (root / folders.FOLDERS_FILE).unlink(missing_ok=True)
        for p in _room_files(scope):
            p.unlink(missing_ok=True)
        known = load_json(room.CONVERSATIONS_FILE, {})
        if isinstance(known, dict):
            if scope == ALL:
                known = {}
            else:
                known = {k: v for k, v in known.items() if not k.startswith(f"{scope}:") and k not in ids}
            save_json(room.CONVERSATIONS_FILE, known)
        if gone:
            _drop_claves(scope, gone)
    return gone


def _drop_claves(scope: str, gone: list[str]) -> None:
    """Agents gone: their clave(s) go too (they're in the backup)."""
    import channels
    croot = claves.root()
    if scope == ALL:
        for c in claves.list_claves():
            shutil.rmtree(croot / c.folder, ignore_errors=True)
        Path(channels.STATE_FILE).unlink(missing_ok=True)
        return
    shutil.rmtree(croot / claves.get(scope).folder, ignore_errors=True)  # active() falls back by itself
