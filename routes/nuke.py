"""NUKE (nuke.py): wipe chats, and optionally agents, keeping a compressed history."""
from fastapi import APIRouter, HTTPException

import nuke

router = APIRouter()


@router.get("/api/nuke")
def api_nuke_preview(scope: str = nuke.ALL):
    try:
        return nuke.preview(scope)
    except nuke.NukeError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/api/nuke")
def api_nuke_start(req: dict):
    try:
        return nuke.start(str(req.get("scope") or nuke.ALL), bool(req.get("keep_history", True)),
                          bool(req.get("purge_agents")), bool(req.get("purge_manager")), str(req.get("confirm") or ""))
    except nuke.NukeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.get("/api/nuke/status")
def api_nuke_status():
    return nuke.status()
