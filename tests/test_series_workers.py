from concurrent.futures import ThreadPoolExecutor

import pytest

from drug_criteria.cli import build_site


@pytest.mark.parametrize("workers", [1, 3])
def test_series_preserve_order_and_all_book_guards(tmp_path, monkeypatch, workers):
    # Threads keep the synthetic source readers visible on spawn-based systems.
    monkeypatch.setattr(build_site, "ProcessPoolExecutor", ThreadPoolExecutor)
    series = tuple(build_site.SERIES_LABELS)
    books = [name for name in series if name != "mohw_benefit"]

    def pages(root, name):
        assert root == tmp_path and name in books
        yield ("page" + name) * 8

    def load(root, name, *, hira_book_mode, record_book_text=None):
        assert root == tmp_path and hira_book_mode == "links"
        if name in books:
            record_book_text(("record" + name) * 8)
        else:
            assert record_book_text is None
        return [name], {"name": name}

    monkeypatch.setattr(build_site, "load_series", load)
    monkeypatch.setattr(build_site, "book_page_texts", pages)
    docs, notes, guard = build_site.publication_series(tmp_path, series[::-1], "links", True, workers)
    assert docs == list(series)
    assert list(notes.values()) == [{"name": name} for name in series]
    expected = build_site.BookText()
    for name in books:
        expected.add(("page" + name) * 8)
        expected.add(("record" + name) * 8)
    assert guard.prefixes == expected.prefixes
    assert guard.fingerprints == expected.fingerprints


def test_parallel_series_propagates_missing_source(tmp_path):
    with pytest.raises((OSError, ValueError)):
        build_site.publication_series(tmp_path, ("hira_onc",), "links", True, 2)


def test_series_without_sources(tmp_path):
    assert build_site.publication_series(tmp_path, (), "body", False, 3) == ([], {}, None)
    with pytest.raises(ValueError, match="프로세스"):
        build_site.publication_series(tmp_path, (), "links", True, 0)
