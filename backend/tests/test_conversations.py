from tests.conftest import signup_and_login


def test_user_can_have_many_conversations_but_one_empty(client):
    session = signup_and_login(client, "convs")
    h = session["headers"]

    # First conversation is created implicitly and becomes active.
    first = client.post("/api/query", json={"question": "hello"}, headers=h).json()["conversation_id"]

    # A second (empty) conversation is allowed — regression test for the partial
    # unique index, which without its WHERE clause allowed one conversation per user.
    second = client.post("/api/conversations", json={}, headers=h)
    assert second.status_code == 201
    assert second.json()["id"] != first

    # Asking again returns the same empty conversation (idempotent).
    again = client.post("/api/conversations", json={}, headers=h)
    assert again.json()["id"] == second.json()["id"]

    listed = client.get("/api/conversations", headers=h).json()
    counts = {c["id"]: c["message_count"] for c in listed}
    assert counts == {first: 2, second.json()["id"]: 0}


def test_title_set_from_first_prompt(client):
    session = signup_and_login(client, "title")
    conv_id = client.post(
        "/api/query", json={"question": "What does DORA require for incident reporting?"}, headers=session["headers"]
    ).json()["conversation_id"]
    conv = client.get(f"/api/conversations/{conv_id}", headers=session["headers"]).json()
    assert conv["title"].startswith("What does DORA require")
    assert conv["status"] == "active"


def test_delete_conversation(client):
    session = signup_and_login(client, "delete")
    conv_id = client.post("/api/query", json={"question": "x"}, headers=session["headers"]).json()["conversation_id"]
    assert client.delete(f"/api/conversations/{conv_id}", headers=session["headers"]).status_code == 204
    assert client.get(f"/api/conversations/{conv_id}", headers=session["headers"]).status_code == 404
