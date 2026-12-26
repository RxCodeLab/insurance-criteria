import http.client
import json
import sys
import time
from contextlib import closing
from io import BytesIO
from threading import Event, Lock

import pytest
from pypdf import PdfWriter

from drug_criteria.cli import fetch_law_benefit
from drug_criteria.infra import common
from drug_criteria.infra.http import FetchSession
from drug_criteria.sources.hira import cache
from drug_criteria.sources.law import benefit, drug


def law_item(number):
    return {"행정규칙일련번호": str(number), "발령번호": f"2018-{number}", "발령일자": "20180101",
            "시행일자": "20180101", "행정규칙명": benefit.RULE_NAME}


def configure_benefit(tmp_path, monkeypatch):
    items = [law_item(1), law_item(2)]
    listing = {"items": items}
    monkeypatch.setattr(sys, "argv", ["fetch_law_benefit"])
    monkeypatch.setattr(fetch_law_benefit, "list_versions", lambda: (listing["items"], []))
    monkeypatch.setattr(fetch_law_benefit, "collect_rules", lambda *_: ([], 0))
    monkeypatch.setattr(benefit, "board_versions", lambda *_: ([], []))
    monkeypatch.setattr(benefit, "unreviewed_stays", lambda _: [])
    monkeypatch.setattr(fetch_law_benefit, "BENEFIT_VERSIONS", tmp_path / "versions.json")
    monkeypatch.setattr(fetch_law_benefit, "BENEFIT_LINEAGE", tmp_path / "lineage.json")
    monkeypatch.setattr(fetch_law_benefit, "BENEFIT_BOARD", tmp_path / "board.json")
    monkeypatch.setattr(benefit, "BENEFIT_RAW", tmp_path / "raw")
    monkeypatch.setattr(benefit.AttachmentRefresh, "reason", lambda *args: None)
    output = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(output)
    monkeypatch.setattr(drug, "http_get", lambda *args, **kwargs: (output.getvalue(), {}))
    return listing


def pair(ordinal):
    return ordinal, f"https://law.go.kr/flDownload.do?flSeq={ordinal}", f"첨부 {ordinal}.pdf"


@pytest.mark.parametrize("change", ["new", "old-attachment"])
def test_parallel_benefit_detects_changes_without_waiting_on_first_detail(
        change, tmp_path, monkeypatch, capsys):
    listing = configure_benefit(tmp_path, monkeypatch)
    items = listing["items"]
    if change == "new":
        listing["items"] = items[:1]
    monkeypatch.setattr(benefit, "detail_attachments", lambda item: [pair(1)])
    fetch_law_benefit.main()
    first_meta = benefit.version_dir(items[0]) / "meta.json"
    first_bytes = first_meta.read_bytes()
    second_meta = benefit.version_dir(items[1]) / "meta.json"
    assert second_meta.exists() == (change == "old-attachment")
    listing["items"] = items
    capsys.readouterr()

    second_started = Event()

    def detail(item):
        if item == items[0]:
            assert second_started.wait(3), "the next notice did not start while the first was in flight"
            return [pair(1)]
        second_started.set()
        return [pair(1), pair(2)] if change == "old-attachment" else [pair(1)]

    monkeypatch.setattr(benefit, "detail_attachments", detail)
    fetch_law_benefit.main()
    assert first_meta.read_bytes() == first_bytes
    assert [entry["ordinal"] for entry in json.loads(second_meta.read_bytes())["attachments"]] == (
        [1, 2] if change == "old-attachment" else [1])
    completions = [line.split()[1] for line in capsys.readouterr().out.splitlines() if line.startswith("[완료]")]
    assert completions == ["1", "2"]


@pytest.mark.parametrize("failed", [1, 2])
def test_uncaught_benefit_failure_leaves_only_the_serial_prefix(failed, tmp_path, monkeypatch, capsys):
    listing = configure_benefit(tmp_path, monkeypatch)
    items = listing["items"] = [law_item(number) for number in range(1, 7)]
    later_downloaded = Event()
    download = benefit.download_attachment
    seen = []

    def detail(item):
        number = int(item["행정규칙일련번호"])
        seen.append(number)
        if number == failed:
            assert later_downloaded.wait(5), "the later job must have a body ready"
            raise KeyError("fixture programming error")
        return [pair(number)]

    def stage(directory, ordinal, *args, **kwargs):
        result = download(directory, ordinal, *args, **kwargs)
        if ordinal == 3:
            later_downloaded.set()
        return result

    monkeypatch.setattr(benefit, "detail_attachments", detail)
    monkeypatch.setattr(benefit, "download_attachment", stage)
    with pytest.raises(KeyError, match="fixture programming error"):
        fetch_law_benefit.main()

    assert 3 in seen
    # Once the failure becomes the first result, nothing beyond the first
    # window can start. With a preceding success one refill may race the failure.
    assert set(seen) <= set(range(1, failed + 4))
    assert set(tmp_path.iterdir()) == ({tmp_path / "raw"} if failed == 2 else set())
    assert set((tmp_path / "raw").glob("*")) == {
        benefit.version_dir(item) for item in items[:failed - 1]}
    assert [json.loads(path.read_bytes())["version"] for path in (tmp_path / "raw").glob("*/meta.json")] == (
        [drug.version_metadata(item) for item in items[:failed - 1]])
    completions = [line.split()[1] for line in capsys.readouterr().out.splitlines() if line.startswith("[완료]")]
    assert completions == [str(number) for number in range(1, failed)]


def test_hira_parallel_failure_preserves_verified_fallback_and_order(tmp_path, monkeypatch, capsys):
    reader = cache.Cache(tmp_path, publication=True)
    names = ["cached", "new", "unconsumed"]

    def load(detail, name):
        return detail.html(f"https://www.hira.or.kr/{name}", f"onc/{name}.html",
                           revision=name, refresh=True, notice_id=name)

    monkeypatch.setattr(cache, "http_get", lambda *args, **kwargs: (b"<html>sample</html>", "utf-8"))
    assert load(reader, names[0]) == "<html>sample</html>"
    initial = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    unconsumed_done = Event()

    def response(address, **options):
        if address.endswith("/unconsumed"):
            unconsumed_done.set()
            return b"<html>new</html>", "utf-8"
        assert unconsumed_done.wait(3), "the next detail was not prefetched"
        raise common.TransportError("request failed", "fixture timeout")

    monkeypatch.setattr(cache, "http_get", response)
    with cache.fetch_session(), closing(cache.notice_jobs(reader, load, names)) as results:
        name, finish = next(results)
        assert name == "cached"
        assert finish() == "<html>sample</html>"
        name, finish = next(results)
        assert name == "new"
        with pytest.raises(common.TransportError, match="fixture timeout"):
            finish()
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == initial
    assert reader.served == {"onc/cached.html": "cache", "onc/new.html": "cache"}
    assert (reader.attachments.details, reader.attachments.transport_failures, reader.attachments.fallbacks) == (1, 1, 1)
    assert "검증된 캐시 사용" in capsys.readouterr().err


def test_pool_overlaps_four_requests_and_paces_real_http_attempts(monkeypatch):
    starts = []
    connected = []
    lock = Lock()
    four_started = Event()
    interval = 0.035

    class Socket:
        def sendall(self, data):
            assert data.startswith(b"GET ")
            with lock:
                starts.append(time.monotonic())
                if len(starts) == 4:
                    four_started.set()

        def makefile(self, *args, **kwargs):
            assert four_started.wait(3)
            return BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")

        def close(self):
            pass

        def settimeout(self, timeout):
            assert timeout == common.HTTP_TIMEOUT_SECONDS

    def connect(connection):
        assert connection.host == "pool.example.test"
        connected.append(connection)
        connection.sock = Socket()

    monkeypatch.setattr(http.client.HTTPSConnection, "connect", connect)
    monkeypatch.setattr("urllib.request.getproxies", lambda: {})
    with FetchSession(lambda _parts: interval, hosts={"pool.example.test"}) as session:
        # A second request per worker exercises reuse deterministically.
        def download(index):
            first = common.http_get(f"https://pool.example.test/{index}/first", retries=1)
            second = common.http_get(f"https://pool.example.test/{index}/second", retries=1)
            return first, second

        assert [(index, future.result()) for index, future in session.jobs(download, range(4))] == [
            (index, (b"ok", b"ok")) for index in range(4)]
    assert len(connected) == 4
    assert len(starts) == 8
    assert all(b - a >= interval - 0.005 for a, b in zip(starts, starts[1:]))
    assert all(connection.sock is None for connection in connected)


@pytest.mark.parametrize("middle, expected_connections", [
    pytest.param(b"", 2, id="stale-socket"),
    pytest.param(b"HTTP/1.1 304 Not Modified\r\n\r\n", 1, id="not-modified"),
])
def test_connection_is_recovered_or_reused_with_one_fetch_attempt(monkeypatch, middle, expected_connections):
    ok = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"
    replies = iter([ok, middle, ok])
    connections = []

    class Socket:
        def sendall(self, data):
            pass

        def makefile(self, *args, **kwargs):
            return BytesIO(next(replies))

        def close(self):
            pass

        def settimeout(self, timeout):
            pass

    def connect(connection):
        connections.append(connection)
        connection.sock = Socket()

    monkeypatch.setattr(http.client.HTTPSConnection, "connect", connect)
    monkeypatch.setattr("urllib.request.getproxies", lambda: {})
    with FetchSession(lambda _parts: 0, hosts={"pool.example.test"}):
        assert common.http_get("https://pool.example.test/one", retries=1) == b"ok"
        if middle:
            assert common.http_get("https://pool.example.test/two", retries=1,
                                   conditional={"If-None-Match": '"old"'}) is None
            assert common.http_get("https://pool.example.test/three", retries=1) == b"ok"
        else:
            assert common.http_get("https://pool.example.test/two", retries=1) == b"ok"
    assert len(connections) == expected_connections


def test_handled_benefit_failure_is_recorded_with_its_class(tmp_path, monkeypatch):
    from drug_criteria.infra.collection_outcome import run_fetch

    listing = configure_benefit(tmp_path, monkeypatch)
    listing["items"] = [law_item(number) for number in range(1, 4)]
    failures = tmp_path / "failures.txt"
    monkeypatch.setenv("COLLECTION_FAILURES", str(failures))

    def detail(item):
        if item["행정규칙일련번호"] == "2":
            raise TimeoutError("fixture timeout")
        return [pair(int(item["행정규칙일련번호"]))]

    monkeypatch.setattr(benefit, "detail_attachments", detail)
    with pytest.raises(SystemExit):
        run_fetch(fetch_law_benefit.main)
    assert failures.read_text(encoding="utf-8") == "transient\n"
