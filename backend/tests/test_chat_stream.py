import json

import pytest

from app.engine import get_engine
from app.main import app
from tests.conftest import signup_and_login
from tests.fakes import CitingEngine


@pytest.fixture(autouse=True)
def citing_engine():
    app.dependency_overrides[get_engine] = CitingEngine
    yield
    app.dependency_overrides.pop(get_engine, None)


def _parse_sse(text: str) -> list[tuple[str, object]]:
    events = []
    for block in text.strip().split("\n\n"):
        event, data = "message", None
        for line in block.split("\n"):
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        events.append((event, data))
    return events


def test_sse_frames_multiline_tokens_and_emits_structured_sources(client):
    session = signup_and_login(client, "sse")
    res = client.post("/api/stream", json={"question": "q1"}, headers=session["headers"])
    assert res.status_code == 200
    events = _parse_sse(res.text)

    tokens = "".join(d["text"] for e, d in events if e == "token")
    assert tokens.startswith("Answer to: q1\n\n- history=0")  # newlines survive framing

    names = [e for e, _ in events]
    assert names[-2:] == ["sources", "done"]
    sources = events[-2][1]
    assert sources[0]["document_id"] == "doc-q1"
    assert sources[0]["page"] == 12
    assert sources[0]["section"] == "Article 19(1)"

    done = events[-1][1]
    assert done["mode"] == "rag"
    assert done["confidence"] == pytest.approx(0.82)

    # Citations are persisted and come back on reload.
    conv = client.get(f"/api/conversations/{done['conversation_id']}", headers=session["headers"]).json()
    assistant = conv["messages"][-1]
    assert assistant["role"] == "assistant"
    assert assistant["sources"][0]["snippet"].startswith("Financial entities")
    assert assistant["mode"] == "rag"


def test_rest_query_returns_sources_and_passes_history_and_org(client):
    session = signup_and_login(client, "rest")
    first = client.post("/api/query", json={"question": "q1"}, headers=session["headers"]).json()
    second = client.post(
        "/api/query",
        json={"question": "q2", "conversation_id": first["conversation_id"]},
        headers=session["headers"],
    ).json()

    assert first["sources"][0]["document_id"] == "doc-q1"
    # History holds prior turns only (q1 + its answer), not the current question.
    assert "history=0" in first["answer"]
    assert "history=2" in second["answer"]
    assert f"org={session['user']['organization_id']}" in second["answer"]


def test_cannot_post_into_another_users_conversation(client):
    owner = signup_and_login(client, "owner")
    intruder = signup_and_login(client, "intruder")
    conv_id = client.post("/api/query", json={"question": "mine"}, headers=owner["headers"]).json()[
        "conversation_id"
    ]
    res = client.post(
        "/api/query", json={"question": "x", "conversation_id": conv_id}, headers=intruder["headers"]
    )
    assert res.status_code == 404
