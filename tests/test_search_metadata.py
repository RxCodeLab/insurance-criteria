from hashlib import sha256

import pytest

from drug_criteria.storage.search_records import _pinned_bytes, published_request_day


@pytest.mark.parametrize("offset", [0, 8189, 8200])
def test_first_pin_survives_split_tag_and_replacement(tmp_path, offset):
    asset = tmp_path / "asset.json"
    asset.write_bytes(b"{}")
    digest = sha256(asset.read_bytes()).hexdigest()
    tag = f'<meta content="asset.json" name="sample" data-sha256="{digest}">'
    invalid = tag.replace(digest, "0" * 64)
    home = tmp_path / "index.html"
    home.write_text(" " * offset + tag + " " * 9000 + invalid)
    assert _pinned_bytes(tmp_path, "sample", asset.name) == b"{}"
    home.write_text(" " * offset + invalid + " " * 9000 + tag)
    assert _pinned_bytes(tmp_path, "sample", asset.name) is None


def test_published_date_after_large_head(tmp_path):
    (tmp_path / "index.html").write_text(" " * 9000 + '<div id="care-date-control" data-collected="20260101"></div>')
    assert published_request_day(tmp_path, "20260102") == "20260101"
