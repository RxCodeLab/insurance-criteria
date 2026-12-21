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
    result = review(groups, [record, dict(record, key="b", title="Root Planing")], None)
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
