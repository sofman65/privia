"""Upload API + worker pipeline against the real database (fake embedder)."""

import pytest

from app.core.config import settings
from app.ingestion.chunking import CHUNKER_VERSION
from app.ingestion.pipeline import backoff_seconds
from tests.conftest import fixture_bytes, run_sql, run_worker, signup_and_login
from tests.fakes import FakeEmbedder, FlakyEmbedder

XHTML = "application/xhtml+xml"


@pytest.fixture(autouse=True)
def empty_queue(client):
    # Each test starts with no claimable documents from earlier tests.
    run_sql(client, "DELETE FROM documents")


def _upload(client, session, data: bytes, name="regulation.xhtml", **form):
    return client.post(
        "/api/documents",
        files={"file": (name, data, XHTML)},
        data=form,
        headers=session["headers"],
    )


def _doc(client, session, doc_id):
    return client.get(f"/api/documents/{doc_id}", headers=session["headers"]).json()


# A document the parser recognises but that has no articles: permanent failure.
NOT_AN_ACT = (
    b'<html xmlns="http://www.w3.org/1999/xhtml"><body>'
    b'<p class="oj-ti-art eli-subdivision">Looks like an act, has no articles</p></body></html>'
)


def test_upload_process_and_inspect_chunks(client):
    s = signup_and_login(client, "ingest")
    res = _upload(client, s, fixture_bytes("mini_regulation.xhtml"), title="Mini Regulation", company="EU", period="2099")
    assert res.status_code == 202
    doc = res.json()
    assert doc["status"] == "pending" and doc["source_format"] == "eurlex_xhtml" and doc["doc_type"] == "regulation"

    assert run_worker(client, FakeEmbedder()) == doc["id"]

    doc = _doc(client, s, doc["id"])
    assert doc["status"] == "ready"
    assert doc["chunk_count"] == 6 and doc["attempts"] == 1
    assert doc["parser_version"] == "eurlex_xhtml/1" and doc["chunker_version"] == CHUNKER_VERSION
    assert doc["embedding_model"] == "fake-hash-384"

    chunks = client.get(f"/api/documents/{doc['id']}/chunks", headers=s["headers"]).json()
    assert [c["locator"] for c in chunks] == [
        "Preamble", "Recitals (1)–(2)", "Article 1", "Article 2", "Article 3", "Annex I",
    ]
    rows = run_sql(
        client,
        "SELECT vector_dims(embedding), parser_version, chunker_version, tsv @@ plainto_tsquery('english', 'incident reporting') "
        "FROM chunks WHERE document_id = :d AND locator = 'Article 3'",
        {"d": doc["id"]},
    )
    assert rows == [(384, "eurlex_xhtml/1", CHUNKER_VERSION, True)]


def test_same_file_is_one_document_per_organization(client):
    a = signup_and_login(client, "dedupe-a")
    b = signup_and_login(client, "dedupe-b")
    data = fixture_bytes("mini_regulation.xhtml")
    first = _upload(client, a, data)
    again = _upload(client, a, data, name="renamed.xhtml")
    other_org = _upload(client, b, data)
    assert first.status_code == 202 and again.status_code == 200
    assert again.json()["id"] == first.json()["id"]
    assert other_org.status_code == 202 and other_org.json()["id"] != first.json()["id"]


def test_rejects_unsupported_empty_and_oversized_files(client, monkeypatch):
    s = signup_and_login(client, "reject")
    assert _upload(client, s, b"just some text", name="notes.txt").status_code == 415
    assert _upload(client, s, b"").status_code == 422
    assert _upload(client, s, fixture_bytes("mini_regulation.xhtml"), doc_type="novel").status_code == 422
    monkeypatch.setattr(settings, "max_upload_mb", 0)
    assert _upload(client, s, fixture_bytes("mini_regulation.xhtml")).status_code == 413


def test_documents_are_invisible_to_other_organizations(client):
    owner = signup_and_login(client, "owner-docs")
    other = signup_and_login(client, "other-docs")
    doc_id = _upload(client, owner, fixture_bytes("mini_regulation.xhtml")).json()["id"]
    h = other["headers"]
    assert client.get("/api/documents", headers=h).json() == []
    assert client.get(f"/api/documents/{doc_id}", headers=h).status_code == 404
    assert client.get(f"/api/documents/{doc_id}/chunks", headers=h).status_code == 404
    assert client.post(f"/api/documents/{doc_id}/retry", headers=h).status_code == 404
    assert client.delete(f"/api/documents/{doc_id}", headers=h).status_code == 404


def test_permanent_error_fails_immediately_with_stage(client):
    s = signup_and_login(client, "permanent")
    doc_id = _upload(client, s, NOT_AN_ACT).json()["id"]
    run_worker(client, FakeEmbedder())
    doc = _doc(client, s, doc_id)
    assert doc["status"] == "failed" and doc["attempts"] == 1
    assert doc["error_stage"] == "parse" and "No articles found" in doc["last_error"]


def test_transient_error_retries_with_backoff_and_reuses_parse(client):
    s = signup_and_login(client, "transient")
    doc_id = _upload(client, s, fixture_bytes("mini_regulation.xhtml")).json()["id"]

    run_worker(client, FlakyEmbedder(failures=1))
    doc = _doc(client, s, doc_id)
    assert doc["status"] == "pending" and doc["attempts"] == 1
    assert doc["error_stage"] == "embed" and "ConnectionError" in doc["last_error"]
    assert doc["next_attempt_at"] is not None

    # Not claimable before the backoff elapses.
    assert run_worker(client, FakeEmbedder()) is None
    run_sql(client, "UPDATE documents SET next_attempt_at = now() - interval '1 second' WHERE id = :d", {"d": doc_id})

    assert run_worker(client, FakeEmbedder()) == doc_id
    doc = _doc(client, s, doc_id)
    assert doc["status"] == "ready" and doc["attempts"] == 2 and doc["last_error"] is None
    # The parse from attempt 1 was stored and reused, not repeated.
    assert run_sql(client, "SELECT count(*) FROM document_parses WHERE document_id = :d", {"d": doc_id}) == [(1,)]


def test_gives_up_after_max_attempts_then_manual_retry_replays(client):
    s = signup_and_login(client, "exhausted")
    doc_id = _upload(client, s, fixture_bytes("mini_regulation.xhtml")).json()["id"]
    flaky = FlakyEmbedder(failures=settings.ingestion_max_attempts)
    for _ in range(settings.ingestion_max_attempts):
        run_sql(client, "UPDATE documents SET next_attempt_at = NULL WHERE id = :d", {"d": doc_id})
        run_worker(client, flaky)
    doc = _doc(client, s, doc_id)
    assert doc["status"] == "failed" and doc["attempts"] == settings.ingestion_max_attempts

    assert client.post(f"/api/documents/{doc_id}/retry", headers=s["headers"]).status_code == 202
    assert _doc(client, s, doc_id)["status"] == "pending"
    run_worker(client, FakeEmbedder())
    assert _doc(client, s, doc_id)["status"] == "ready"
    # Retrying something that is not failed is a conflict.
    assert client.post(f"/api/documents/{doc_id}/retry", headers=s["headers"]).status_code == 409


def test_expired_lease_is_reclaimed(client):
    s = signup_and_login(client, "lease")
    doc_id = _upload(client, s, fixture_bytes("mini_regulation.xhtml")).json()["id"]
    # A worker claimed it and died long ago.
    run_sql(
        client,
        "UPDATE documents SET status = 'processing', locked_by = 'dead-worker', attempts = 1, "
        "locked_at = now() - make_interval(secs => :lease + 60) WHERE id = :d",
        {"d": doc_id, "lease": settings.ingestion_lease_seconds},
    )
    assert run_worker(client, FakeEmbedder(), worker_id="new-worker") == doc_id
    doc = _doc(client, s, doc_id)
    assert doc["status"] == "ready" and doc["attempts"] == 2


def test_live_lease_is_not_stolen(client):
    s = signup_and_login(client, "live-lease")
    doc_id = _upload(client, s, fixture_bytes("mini_regulation.xhtml")).json()["id"]
    run_sql(client, "UPDATE documents SET status = 'processing', locked_by = 'busy', locked_at = now() WHERE id = :d", {"d": doc_id})
    assert run_worker(client, FakeEmbedder()) is None


def test_reprocessing_replaces_chunks_without_duplicates(client):
    s = signup_and_login(client, "reindex")
    doc_id = _upload(client, s, fixture_bytes("mini_regulation.xhtml")).json()["id"]
    run_worker(client, FakeEmbedder())
    run_sql(client, "UPDATE documents SET status = 'pending' WHERE id = :d", {"d": doc_id})
    run_worker(client, FakeEmbedder())
    assert run_sql(client, "SELECT count(*), count(DISTINCT ordinal) FROM chunks WHERE document_id = :d", {"d": doc_id}) == [(6, 6)]


def test_delete_removes_chunks_parses_and_file(client):
    s = signup_and_login(client, "delete-doc")
    doc_id = _upload(client, s, fixture_bytes("mini_regulation.xhtml")).json()["id"]
    run_worker(client, FakeEmbedder())
    assert client.delete(f"/api/documents/{doc_id}", headers=s["headers"]).status_code == 204
    counts = run_sql(
        client,
        "SELECT (SELECT count(*) FROM chunks WHERE document_id = :d), (SELECT count(*) FROM document_parses WHERE document_id = :d), "
        "(SELECT count(*) FROM document_files WHERE document_id = :d)",
        {"d": doc_id},
    )
    assert counts == [(0, 0, 0)]


def test_backoff_grows_and_is_capped():
    assert [backoff_seconds(n) for n in (1, 2, 3)] == [30, 120, 480]
    assert backoff_seconds(10) == 3600
