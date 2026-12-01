import pytest
from fastapi import status
from starlette.websockets import WebSocketDisconnect

from tests.conftest import signup_and_login


def test_ws_requires_auth(client):
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect("/api/ws/chat"):
            pass
    assert exc_info.value.code == status.WS_1008_POLICY_VIOLATION


def test_ws_persists_messages(client):
    session = signup_and_login(client, "ws")
    create_res = client.post("/api/conversations", json={}, headers=session["headers"])
    assert create_res.status_code == status.HTTP_201_CREATED
    conversation_id = create_res.json()["id"]

    with client.websocket_connect(f"/api/ws/chat?token={session['token']}") as websocket:
        websocket.send_json({"question": "hello over websocket", "conversation_id": conversation_id})
        events = []
        for _ in range(200):
            payload = websocket.receive_json()
            events.append(payload["type"])
            if payload["type"] in ("done", "error"):
                break

    assert events[-1] == "done"
    assert "sources" in events

    body = client.get(f"/api/conversations/{conversation_id}", headers=session["headers"]).json()
    assert [m["role"] for m in body["messages"]] == ["user", "assistant"]
