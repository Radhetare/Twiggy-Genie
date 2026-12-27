"""Streaming SSE chat agent routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.rate_limit import check_rate_limit
from app.db.models import User
from app.services.agent import clear_session_history, run_agent_stream

router = APIRouter(prefix="/chat", tags=["chat"])


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    session_id: str | None = Field(default=None, max_length=64)


@router.post("")
async def chat_stream(
    request: Request,
    payload: ChatRequest,
    current_user: User = Depends(get_current_user),
) -> StreamingResponse:
    if current_user.is_eval_user and not settings.allow_eval_chat:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Eval tokens are not permitted to call /api/chat.",
        )
    check_rate_limit(request, scope="chat", limit=20, window_seconds=60.0, subject=current_user.id)
    return StreamingResponse(
        run_agent_stream(current_user.id, payload.message, payload.session_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.delete("/{session_id}")
def reset_chat(
    session_id: str,
    current_user: User = Depends(get_current_user),
) -> dict[str, bool | str]:
    cleared = clear_session_history(current_user.id, session_id)
    return {"session_id": session_id, "cleared": cleared}
