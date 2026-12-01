"""Chat endpoints: REST, SSE streaming, and WebSocket.

All three share ``app.services.chat`` for persistence and differ only in how
engine events are framed on the wire.
"""

from __future__ import annotations

import json
import logging
from typing import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import SessionLocal
from app.core.deps import get_current_user_record, get_db
from app.core.security import decode_jwt
from app.engine import ChatEngine, ChatResponse, FinalEvent, TokenEvent, get_engine
from app.models.user import User
from app.schemas.query import QueryRequest, QueryResponse
from app.services.chat import Turn, finish_turn, response_payload, start_turn

logger = logging.getLogger("app.chat")
router = APIRouter(tags=["chat"])

GENERIC_ERROR = "The answer could not be generated. Please try again."


# ---------------------------------------------------------------------------
# REST
# ---------------------------------------------------------------------------


@router.post("/query", response_model=QueryResponse, summary="Chat via REST")
async def query_chat(
    payload: QueryRequest,
    user: User = Depends(get_current_user_record),
    db: AsyncSession = Depends(get_db),
    engine: ChatEngine = Depends(get_engine),
):
    turn = await start_turn(db, user, payload.conversation_id, payload.question)
    response = await engine.answer(turn.question, turn.context)
    await finish_turn(db, turn, response)
    return QueryResponse(answer=response.content, **response_payload(turn, response))


# ---------------------------------------------------------------------------
# SSE streaming
# ---------------------------------------------------------------------------


def _sse(event: str, data: object) -> str:
    # JSON-encode every payload: raw text containing "\n" would break SSE framing.
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def _run_engine(
    engine: ChatEngine, turn: Turn
) -> AsyncIterator[TokenEvent | ChatResponse]:
    """Yield tokens, then the final response; raise if the engine never finishes."""
    final: ChatResponse | None = None
    async for event in engine.stream(turn.question, turn.context):
        if isinstance(event, TokenEvent):
            yield event
        elif isinstance(event, FinalEvent):
            final = event.response
    if final is None:
        raise RuntimeError("engine stream ended without a FinalEvent")
    yield final


@router.post("/stream", summary="Chat stream (SSE)")
async def stream_chat(
    payload: QueryRequest,
    user: User = Depends(get_current_user_record),
    db: AsyncSession = Depends(get_db),
    engine: ChatEngine = Depends(get_engine),
):
    """
    Events: ``token`` {text} … then ``sources`` [Source] and ``done`` {conversation_id,
    mode, confidence, sources}; or ``error`` {error}.
    """
    turn = await start_turn(db, user, payload.conversation_id, payload.question)

    async def event_stream() -> AsyncIterator[str]:
        try:
            async for item in _run_engine(engine, turn):
                if isinstance(item, TokenEvent):
                    yield _sse("token", {"text": item.text})
                    continue
                # The request-scoped session is closed once streaming starts,
                # so the final write gets its own short-lived session.
                async with SessionLocal() as stream_db:
                    await finish_turn(stream_db, turn, item)
                done = response_payload(turn, item)
                yield _sse("sources", done["sources"])
                yield _sse("done", done)
        except Exception:
            logger.exception("SSE turn failed (conversation=%s)", turn.conversation_id)
            yield _sse("error", {"error": GENERIC_ERROR})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# WebSocket
# ---------------------------------------------------------------------------


def _extract_ws_token(websocket: WebSocket) -> str | None:
    auth = websocket.headers.get("Authorization")
    if auth and auth.startswith("Bearer "):
        return auth.removeprefix("Bearer ").strip()
    return websocket.cookies.get("auth-token") or websocket.query_params.get("token")


async def _authenticate_ws_user(websocket: WebSocket) -> User | None:
    token = _extract_ws_token(websocket)
    if not token:
        return None
    try:
        user_id = decode_jwt(token).get("sub")
    except HTTPException:
        return None
    if not user_id:
        return None
    async with SessionLocal() as db:
        return await db.get(User, str(user_id))


def _parse_ws_message(raw: str) -> tuple[str | None, str | None]:
    """Return ``(question, conversation_id)``; question None means "ignore"."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return raw, None
    if isinstance(data, dict):
        if data.get("type") == "stop":
            return None, None
        return str(data.get("question", "")), data.get("conversation_id")
    return str(data), None


@router.websocket("/ws/chat")
async def chat_ws(websocket: WebSocket, engine: ChatEngine = Depends(get_engine)):
    """
    WebSocket chat. Messages out: ``token``, ``sources``, ``done``, ``error``.
    Authentication via Bearer header, auth-token cookie, or ?token=.
    """
    user = await _authenticate_ws_user(websocket)
    if user is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    await websocket.accept()
    try:
        while True:
            question, conversation_id = _parse_ws_message(await websocket.receive_text())
            if question is None:
                continue
            if not question.strip():
                await websocket.send_json({"type": "error", "content": "Question is required"})
                continue

            try:
                async with SessionLocal() as db:
                    turn = await start_turn(db, user, conversation_id, question)
                async for item in _run_engine(engine, turn):
                    if isinstance(item, TokenEvent):
                        await websocket.send_json({"type": "token", "content": item.text})
                        continue
                    async with SessionLocal() as db:
                        await finish_turn(db, turn, item)
                    done = response_payload(turn, item)
                    await websocket.send_json({"type": "sources", "sources": done["sources"], "mode": done["mode"]})
                    await websocket.send_json({"type": "done", **done})
            except HTTPException as exc:
                detail = exc.detail if isinstance(exc.detail, str) else "Request failed"
                await websocket.send_json({"type": "error", "content": detail})
            except WebSocketDisconnect:
                raise
            except Exception:
                logger.exception("WS turn failed")
                await websocket.send_json({"type": "error", "content": GENERIC_ERROR})
    except WebSocketDisconnect:
        pass
