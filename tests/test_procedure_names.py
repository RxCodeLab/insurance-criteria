import json
from pathlib import Path

import pytest

from drug_criteria.contracts.procedure_names import matches_current, query_name, split_cell
from drug_criteria.parsing.fee_list import name_cells
from drug_criteria.search.local import checked_lookup
from drug_criteria.search.query_shape import criteria_phrase, product_query


def test_notice_cells():
    cell = "치근활택술 [1/3악당] Root Planing"
    assert split_cell(cell) == ("치근활택술 [1/3악당]", "Root Planing")
    assert query_name(split_cell(cell)[0]) == "치근활택술"
    assert split_cell("척수신경총, 신경근 및 신경절차단술 \nSpinal Nerve Plexus, Root or Ganglion Block")[1] == (
        "Spinal Nerve Plexus, Root or Ganglion Block")
    assert split_cell("일반검사 (CBC) Blood Test") == ("일반검사 (CBC)", "Blood Test")
    assert not matches_current("비절제술", ["비부분절제술", "비전절제술", "비봉합술"])
    assert not matches_current("치근활택술", ["[1/3악당]"])
    assert matches_current("치근활택술 [1/3악당]", ["치근활택술"])
    rows = {0: ["분류번호", "코 드", "분 류", "점 수"], 20: ["차-24", "U2240", cell],
            21: ["", "U2221", "After Scaling or Root palnning or Subgingival Curettage"]}
    cells = [dict(row=row, col=i, text=text) for row, values in rows.items() for i, text in enumerate(values)]
    assert list(name_cells([dict(index=39, cells=cells)])) == [
        dict(table=39, row=20, column=2, classification="차-24", code="U2240", cell=cell)]


def test_procedure_lookup():
    raw = json.loads((Path(__file__).parent / "fixtures/lookup_tiers.json").read_text())["lookup"]
    pair = ["Root Planing", "치근활택술"]
    assert criteria_phrase("root planing", {}, checked_lookup(raw)) == "root planing"
    lookup = checked_lookup(dict(raw, procedure_names=[pair]))
    for term in ["ROOT  Planing", "root-planing", "Root–Planing", "Ｒｏｏｔ Ｐｌａｎｉｎｇ", "Root Planing"]:
        assert criteria_phrase(term, {}, lookup) == "치근활택술"
    for term in ["ct", "test", "mri", "planing", "root planning", "root planing scaling"]:
        assert criteria_phrase(term, {}, lookup) == term
    assert criteria_phrase("root planing", {product_query("root planing")[0]: "제품"}, lookup) == "제품"
    for invalid in [None, {}, [pair, ["root-planing", "다른이름"]], [["Root Planing", ""]], [["Ｒoot", "치근"]]]:
        with pytest.raises(ValueError):
            checked_lookup(dict(raw, procedure_names=invalid))


def test_review_holds_contextual_labels_and_lost_hits():
    from drug_criteria.cli.procedure_names import current_names, review, source_candidates

    stats = [["", "", "차24가", "", "치근활택술", 1], ["", "", "다156", "", "하지1매", 2],
             ["", "", "자209", "", "비전절제술", 3]]
    current = current_names(stats)
    assert "다15" not in current
    cells = [dict(classification="차-24", cell="치근활택술 [1/3악당] Root Planing"),
             dict(classification="다-156", cell="하지 Long Bone"),
             dict(classification="자-209", cell="비절제술 Splenectomy")]
    groups, excluded = source_candidates(cells, current)
    assert excluded == {"renamed": 1}
    record = dict(key="a", title="치근활택술", body="하지", notice_number="", effective_date="")
    result = review(groups, [record], None)
    assert result["contextual"] == [["Long Bone", "하지"]]
    assert [r["pair"] for r in result["candidates"]] == [["Root Planing", "치근활택술"]]
    spaced = review(groups, [dict(record, title="치석 제거", body="치근 활택술은 따로 산정하지 아니함")], None)
    assert [r["pair"] for r in spaced["candidates"]] == [["Root Planing", "치근활택술"]], "the notice spaces the name another way"
    result = review(groups, [record, dict(record, key="b", title="Root Planing")], None)
    assert not result["lost"] and [r["pair"] for r in result["candidates"]] == [["Root Planing", "치근활택술"]]
    result = review(groups, [record, dict(record, key="b", title="재Root Planing")], None)
    assert result["lost"] == {"Root Planing": ["b"]}
    assert not result["candidates"]
    groups["root planing"].append(dict(key="차25", korean="다른행위", english="Root-Planing"))
    assert review(groups, [record], None)["ambiguous"] == ["root planing"]


def test_exact_route_keeps_original_query_and_care_date(monkeypatch, tmp_path):
    from drug_criteria.search import stage4b

    pair = ["Removal of Pressure Corn", "티눈제거술"]
    raw = json.loads((Path(__file__).parent / "fixtures/lookup_tiers.json").read_text())["lookup"]
    lookup = checked_lookup(dict(raw, procedure_names=[pair]))
    monkeypatch.setattr(stage4b, "read_published_stage4b", lambda *_: ({"collected": "20261220"}, None))

    def resolve(site, manifest, text, day, parsed):
        assert parsed["query"] == text and parsed["day"] == day
        return ["criterion"] if text == pair[1] else []

    monkeypatch.setattr(stage4b, "resolve_query", resolve)
    phrase = "Removal of Pressure Corn 20261219"
    assert stage4b.resolve_published(tmp_path, phrase, lookup=lookup) == (pair[0].lower(), "20261219", ["criterion"])
    assert stage4b.resolve_published(tmp_path, phrase) == (pair[0].lower(), "20261219", [])


def test_current_witnesses_are_sorted_and_keep_prefix_matches_separate():
    from drug_criteria.contracts.procedure_names import current_evidence

    assert current_evidence("하지", {"하지2매", "하지1매", "하지[일반]", "[하지]", "상지"}) == {
        "exact": ["하지[일반]"], "prefix": ["하지1매", "하지2매"],
    }


def test_review_cannot_write_under_site(tmp_path, monkeypatch, capsys):
    import sys
    from drug_criteria.cli.procedure_names import main

    site = tmp_path / "site"
    site.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(site)
    monkeypatch.setattr(sys, "argv", ["procedure_names", "--site", str(site), "--output-dir", str(alias / "review")])
    with pytest.raises(SystemExit):
        main()
    assert "게시 경로 밖" in capsys.readouterr().err
    assert not list(site.iterdir())


def test_failed_refresh_only_removes_its_own_download(tmp_path, monkeypatch):
    from drug_criteria.cli import procedure_names

    existing = tmp_path / "attachment.hwp"
    existing.write_bytes(b"original")

    def fetch(folder):
        target = folder / existing.name
        target.write_bytes(b"bad")
        return target

    monkeypatch.setattr(procedure_names, "fetch_fee_list", fetch)
    with pytest.raises(ValueError, match="첨부 크기"):
        procedure_names.read_tables(tmp_path, None)
    assert list(tmp_path.iterdir()) == [existing]
    assert existing.read_bytes() == b"original"


def test_product_collision_review_reads_each_verified_shard_once(tmp_path, monkeypatch):
    from hashlib import sha256
    from drug_criteria.storage import search_records as records

    route = records.product_route("root")
    shard = tmp_path / records.product_shard_path(route)
    shard.parent.mkdir(parents=True)
    shard.write_text(json.dumps({"queries": {"root": [], "rootplaning": []}}))
    manifest = {"version": 2, "routes": {route: sha256(shard.read_bytes()).hexdigest()}}
    monkeypatch.setattr(records, "_read_search_asset", lambda *args: (manifest, None))
    reads = []
    original = records._product_shard

    def read(public, name, digest):
        reads.append(name)
        return original(public, name, digest)

    monkeypatch.setattr(records, "_product_shard", read)
    names = ["root", "roster", "rootplaning"]
    assert records.published_product_key_hits(tmp_path, names) == {"root", "rootplaning"}
    assert reads == [route]
    shard.write_text("{}")
    with pytest.raises(records.ProductChecksumError):
        records.published_product_key_hits(tmp_path, names)


def test_procedure_review_detects_route_or_product_conflicts(tmp_path, monkeypatch):
    from drug_criteria.cli import procedure_names as refresh

    pair = ["Root Planing", "치근활택술"]
    raw = json.loads((Path(__file__).parent / "fixtures/lookup_tiers.json").read_text())["lookup"]
    monkeypatch.setattr(refresh, "read_published_stage4b", lambda *_: ({"version": 2}, None))
    monkeypatch.setattr(refresh, "published_product_key_hits", lambda site, keys: keys)
    assert refresh.route_conflicts(tmp_path, raw, [pair]) == {pair[0]: "product"}
    monkeypatch.setattr(refresh, "published_product_key_hits", lambda *_: set())
    monkeypatch.setattr(refresh, "resolve_with_manifest",
                        lambda site, manifest, text, day, lookup: (text, day, [text]))
    assert refresh.route_conflicts(tmp_path, raw, [pair]) == {pair[0]: "route"}


def test_only_exact_reviewed_witnesses_are_projected():
    from drug_criteria.contracts.procedure_names import PROCEDURE_NAMES, SOURCE, current_evidence, lookup_procedure_names
    from drug_criteria.sources.law.fee_list import ATTACHMENT, NOTICE_URL

    pairs = lookup_procedure_names()
    assert SOURCE["attachment"] == ATTACHMENT and SOURCE["notice_url"] == NOTICE_URL
    assert len(pairs) == len(PROCEDURE_NAMES) == 259
    assert ["Root Planing", "치근활택술"] in pairs
    for row in PROCEDURE_NAMES.values():
        assert current_evidence(row["korean"], row["current"])["exact"] == row["current"]


def test_procedure_receipt_binds_projection_to_official_notice():
    from drug_criteria.contracts.procedure_names import SOURCE, lookup_procedure_names
    from drug_criteria.site.source_manifest import official_receipt_url, source_receipt
    from drug_criteria.verify.source_release import verify_procedure_receipts

    url = SOURCE["notice_url"]
    assert official_receipt_url("36723", url)
    for bad in (url + "&other=1", "https://www.law.go.kr/flDownload.do?flSeq=33854858", "https://www.hira.or.kr/"):
        assert not official_receipt_url("36723", bad)
    pairs = lookup_procedure_names()
    _, row = source_receipt("36723", SOURCE["attachment"]["sha256"], "2018-50", [33854858, 1, len(pairs)],
                            ["36723", "2018-50", "procedure_names"], "procedure_name", url, pairs, None)
    verify_procedure_receipts([row], True)
    verify_procedure_receipts([], False)
    for bad in ([], [row, row], [dict(row, url=url[:-1])], [dict(row, publisher="건강보험심사평가원")],
                [dict(row, field_sha256="1"*64)], [dict(row, artifact_sha256="0"*64)]):
        with pytest.raises(ValueError, match="영문 행위명"):
            verify_procedure_receipts(bad, True)
