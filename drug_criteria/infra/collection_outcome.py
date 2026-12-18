import os
from pathlib import Path
from urllib.error import HTTPError

from drug_criteria.infra.common import TransportError


class CollectionFailuresRecorded(ValueError):
    """The collector already classified the underlying failures."""


def failure_class(error: BaseException) -> str:
    while error is not None:
        if isinstance(error, HTTPError):
            return "transient" if error.code in (408, 429) or 500 <= error.code < 600 else "structural"
        if isinstance(error, (TransportError, TimeoutError, ConnectionError)):
            return "transient"
        if isinstance(error, (ValueError, TypeError, KeyError)):
            return "structural"
        error = error.__cause__ or error.__context__
    return "structural"


def note_failure(error: BaseException, *, classification: str | None = None) -> None:
    path = os.environ.get("COLLECTION_FAILURES")
    if path:
        with Path(path).open("a", encoding="utf-8") as output:
            output.write((classification or failure_class(error)) + "\n")


def run_fetch(main):
    try:
        return main()
    except (Exception, SystemExit) as exc:
        if not isinstance(exc, SystemExit) or exc.code not in (0, None):
            cause = (exc.__cause__ or exc.__context__) if isinstance(exc, SystemExit) else exc
            summarized = cause is None or isinstance(cause, CollectionFailuresRecorded)
            path = os.environ.get("COLLECTION_FAILURES")
            if path and (not summarized or not Path(path).exists()):
                note_failure(cause if cause is not None else exc)
        raise
