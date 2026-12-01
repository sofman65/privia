"""Ingestion failures, classified so the worker knows whether to retry."""


class IngestionError(Exception):
    """
    ``stage`` is where it happened (parse | chunk | embed | store).
    ``permanent`` errors (corrupt PDF, no text) fail the document at once;
    anything else is retried with backoff.
    """

    def __init__(self, message: str, *, stage: str, permanent: bool) -> None:
        super().__init__(message)
        self.stage = stage
        self.permanent = permanent
