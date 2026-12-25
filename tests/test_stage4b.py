import gzip
import io
import json
import shutil
import subprocess
from http.client import IncompleteRead
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from unittest.mock import Mock

import pytest

from drug_criteria.cli.search import print_stage4b_target
from drug_criteria.contracts.ledger import ledger_from_json
from drug_criteria.contracts.paths import DATA
from drug_criteria.contracts.reviewed_branch_records import load_reviewed_branch_records
from drug_criteria.contracts.stage4b import (
    FIRST_WAVE_GZIP, MANIFEST_PATH, MAX_FILES, MAX_RAW_BYTES, browse_mode, compact, decode_material_history, digest,
    exact_key, name_key,
)
from drug_criteria.search.stage4b import exact_input, exact_rows, resolve_published
from drug_criteria.site.criterion import criteria_page
from drug_criteria.site.presentation.search_report import build_html_report
from drug_criteria.site.stage4b import Assets, stage4b_output
from drug_criteria.sources.hira.material_observation import collect, fetch_page
from drug_criteria.storage.material_observation import (
    CURRENT, load_material_observation, material_edition_paths, pin, promote, zipped,
)
from drug_criteria.storage.stage4b import fee_observation, load_stage4b, read_asset, stage4b_source_paths
from drug_criteria.verify.coverage import load_registry, stage4b_coverage
from drug_criteria.verify.stage4b_links import check_stage4b_links


def test_normalization_and_inline_date():
    rows = json.loads(Path(__file__).with_name("stage4b_normalization.json").read_bytes())
    for raw, normalized, *inline in rows:
        assert exact_key(raw) == normalized
        assert exact_input(raw, "20261211") == tuple(inline[0] if inline else [raw.strip(), "20261211"])


def criterion_fixture():
    members, relations = [], []

    def add(item, revision, title, start, code="", *, domain="행위", end=None, unverified=None, method="title_code",
            checked="20261211", **extra):
        members.append({"item_id": item, "revision_id": revision, "title_display": title, "domain": domain,
                        "valid_from": start, "valid_to": end, "unverified_from": unverified, "kind": "operative",
                        "proof": [{"checked_through": checked, "locator": {"type": "cell", "row": 4}}],
                        "official_url": "https://law.go.kr/admRulInfoP.do?admRulSeq=1234",
                        "page_path": f"criteria/{revision}.html", **extra})
        if code:
            relations.append({"subject": {"series": "mohw_benefit", "id": revision, "item_id": item},
                              "target": {"type": "procedure_code", "id": code}, "kind": "applies_to", "method": method,
                              "status": "confirmed"})

    add("mohw_benefit:ff0a7fc98e0d73713add247a", "c4f39aa09c4dae7c", "자14-1 티눈제거술", "20230701", "자14-1")
    seeg = "mohw_benefit:86a46d2b60af8092bfc736dd"
    add(seeg, "9b092549b9c0a395", "SEEG Electrode", "20220901", "자473가(1)(다)", end="20221101", method="text_code")
    add(seeg, "8732d8065f91e8cb", "SEEG Electrode", "20221101", "자473가(1)(다)", method="text_code",
        checked="20261212")
    add("root", "99cb79bca4cd6c13", "자658 경피적 대동맥판삽입", "20240101", "자658", unverified="20260706")
    add("note", "bfdc1ac50b785697", "자658 ‘주’ 급여기준", "20250201", "자658주", end="20260706")
    add("note", "f9f0963e3b28811d", "자658주1 급여기준", "20260706", "자658주1")
    records = load_reviewed_branch_records()["records"]
    for member in members:
        if branch := records.get(member["revision_id"]):
            source = branch["source"]
            member.update(item_id=branch["item_id"], title_display=branch["title"], page_path=branch["destination"],
                          notice_number=source["notice"], official_url=source["url"])
            member["proof"][0].update(attachment_ordinal=source["attachment"], attachment_sha256=source["sha256"],
                                      locator={"new": {"table": source["table"], "rows": [source["row"]] * 2,
                                                       "cells": source["cells"]}})
    old, new = "cc6b80bb09bea8ed", "15004de20c70c07f"
    add("old-coil", old, "Detachable coil", "20190801", end="20191101",
        successor={"page_path": f"criteria/{new}.html#revision-{new}", "effective": "20191101",
                   "title_display": "Detachable coil", "domain": "치료재료"})
    add("new-coil", new, "Detachable coil", "20191101", domain="치료재료",
        predecessor={"page_path": f"criteria/{old}.html#revision-{old}", "effective": "20191101",
                     "title_display": "Detachable coil", "domain": "행위"})
    return {"benefit_members": members}, relations


@pytest.fixture(scope="module")
def reviewed_inputs():
    from drug_criteria.l1.selective_target_classes import selective_target_classes
    from drug_criteria.l1.target_cost_special import special_target

    selective = ledger_from_json(**json.loads((DATA / "ledgers" / "selective_benefit_43592.json").read_bytes()))
    special = ledger_from_json(**json.loads((DATA / "ledgers" / "copay_exception_36368.json").read_bytes()))
    stays = json.loads((DATA / "coverage" / "rate_stays.json").read_bytes())
    return load_stage4b(DATA, selective_target_classes(selective, stays), {"V193": special_target(special, "V193")})


def test_a_stayed_rate_change_leaves_the_rate_before_it_in_place(reviewed_inputs):
    from drug_criteria.l1.selective_target_classes import without_stayed_rates

    def rates(code):
        return [(start, end, fields["copay_rate"][0], fields["copay_rate"][1][0])
                for _, start, end, fields in reviewed_inputs.selective_classes[code]]

    synovial = rates("250099")
    assert synovial[:3] == [("20210601", "20240301", "80", "2021-157"), ("20240301", "20240305", "90", "2024-33"),
                            ("20240305", "20251130", "80", "2021-157")]
    assert synovial[3][0] == "20251130" and synovial[3][2:] == ("90", "2024-33")
    knee = rates("250178")
    assert knee[-2:] == [("20241101", "20250226", "90", "2024-183"), ("20250226", knee[-1][1], "80", "2021-222")]
    with pytest.raises(ValueError):
        without_stayed_rates(reviewed_inputs.selective_classes["250099"], {
            "code": "250099", "notice_no": "2030-1", "from": "20240305", "until": None, "rate": "80"})


@pytest.fixture(scope="module")
def preview(tmp_path_factory, reviewed_inputs):
    root = tmp_path_factory.mktemp("stage4b")
    select = {"C5031011", "D0001010", "B0059403", "M1019490", "J4068000"}
    data = reviewed_inputs
    classes = {key: rows for key, rows in data.selective_classes.items()
               if key in {"250010", "250081", "250082", "250650", "250651"}}
    originals = classes["250010"]
    classes["259999"] = [
        [originals[0][0], start, end, {**fields, "printed_code": ["259999", fields["printed_code"][1]],
                                      "copay_rate": [rate, fields["copay_rate"][1]]}]
        for (_, start, end, fields), rate in zip(originals, ("50", "90"))
    ]
    data = replace(data, observed_materials=[row for row in data.observed_materials
                                             if row[0] in select or "catheter" in name_key(row[1])],
                   historical_materials={k: v for k, v in data.historical_materials.items() if k in select},
                   december_materials={k: v for k, v in data.december_materials.items() if k in select},
                   selective_classes=classes,
                   statistic_rows=[row for row in data.statistic_rows if row[1] in {"10100", "S0435", "N0143"}],
                   fee_rows=[row for row in data.fee_rows if row[1] in {"10100", "S0435", "N0143"}])

    def emit(name, value):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)

    coverage, relations = criterion_fixture()
    records = json.loads(Path(__file__).with_name("fixtures").joinpath("stage4b-criteria.json").read_bytes())
    by_page = {}
    for member in coverage["benefit_members"]:
        by_page.setdefault(member["page_path"], []).append(member)
    for path, members in by_page.items():
        rendered = [{**records[m["revision_id"]], "key": m["item_id"]} for m in members if m["revision_id"] in records]
        if rendered:
            html = criteria_page(rendered[-1], rendered, path,
                                 coverage_members={(m["item_id"], m["revision_id"]): m for m in members})
        else:
            html = "".join(f'<main id="revision-{m["revision_id"]}">{m["title_display"]}</main>' for m in members)
        emit(path, html.encode())
    checksum, assets = stage4b_output(data, coverage, relations, "20261211", emit)
    assert assets.check_first_wave() <= FIRST_WAVE_GZIP
    emit("index.html", f'<meta name="search-stage4b" content="{MANIFEST_PATH}" data-sha256="{checksum}">'.encode())
    return root


def test_stage4b_uses_the_oldest_relevant_date_in_the_manifest_and_target_pages(preview, reviewed_inputs):
    manifest = json.loads((preview / MANIFEST_PATH).read_bytes())
    assert manifest["collected"] == "20261207"
    for page, day in {"material": "20261207", "material-class": "20261207",
                      "procedure": "20261209", "selective-material": "20261208"}.items():
        assert f'data-collected="{day}"' in (preview / f"targets/{page}.html").read_text()


@pytest.mark.parametrize(("query", "day", "revision", "state"), [
    ("티눈제거술", "20261206", "c4f39aa09c4dae7c", "시행 중"),
    ("자14‑1", "20261206", "c4f39aa09c4dae7c", "시행 중"),
    ("SEEG 전극", "20221031", "9b092549b9c0a395", "시행 중"),
    ("자473가（１）（다）", "20221101", "8732d8065f91e8cb", "시행 중"),
    ("S0435", "20261206", "8732d8065f91e8cb", "시행 중"),
    ("S0435", "20261212", "8732d8065f91e8cb", "시행 중"),
    ("S0435", "20261213", "8732d8065f91e8cb", "해당일 확인 불가"),
    ("자658", "20260705", "99cb79bca4cd6c13", "시행 중"),
    ("자658", "20260706", "99cb79bca4cd6c13", "해당일 확인 불가"),
    ("자658주1", "20260705", "bfdc1ac50b785697", "시행 중"),
    ("자658주1", "20260706", "f9f0963e3b28811d", "시행 중"),
    ("Detachable coil", "20191031", "cc6b80bb09bea8ed", "시행 중"),
    ("Detachable coil", "20191101", "15004de20c70c07f", "시행 중"),
])
def test_criterion_routes(preview, query, day, revision, state):
    _, date, rows = resolve_published(preview, query, day)
    assert date == day
    criteria = [row for row in rows if row["namespace"] == "criterion"]
    actual, = [row for row in criteria if row["path"].endswith(f"#revision-{revision}")]
    assert actual["state"] == state
    registry = load_reviewed_branch_records()["records"]
    path = registry.get(revision, {}).get("destination", f"criteria/{revision}.html")
    assert actual["path"] == f"{path}?date={day}#revision-{revision}"
    if query == "Detachable coil":
        operative, = [row for row in criteria if row["state"] == "시행 중"]
        assert operative["domain"] == ("행위" if day == "20191031" else "치료재료")
        key, target = (("successor", "15004de20c70c07f") if day == "20191031" else
                       ("predecessor", "cc6b80bb09bea8ed"))
        assert operative[key] == f"criteria/{target}.html?date={day}#revision-{target}"
    if query == "Detachable coil" and day == "20191101":
        assert [row["state"] for row in criteria] == ["시행 중", "종료"]
    if query == "자658" and day == "20260706":
        assert actual["last"][0] == "20260705"
    if query == "자658주1" and day == "20260706":
        assert actual["assignment_key"] == ["mohw", "criterion", "classification", "", "자658주1"]
    if query == "S0435":
        assert actual["current_notice"]
        assert actual["checked_through"] == "20261212"
        if day == "20261213":
            assert actual["last"][:2] == ["20261212", "시행 중"]


def test_material_and_fee_collisions(preview):
    _, _, rows = resolve_published(preview, "D0001010", "20261211")
    assert {row["namespace"] for row in rows} == {"3074384", "28658"}
    _, _, rows = resolve_published(preview, "10100", "20261211")
    assert {row["operation"] for row in rows if row["namespace"] == "15021028"} == {"diagnosis", "korean_medicine"}


def test_mohw_history_and_december_events(preview):
    def material(code, day):
        return next(row for row in resolve_published(preview, code, day)[2] if row["namespace"] == "28658")

    assert material("C5031011", "20261211")["last"][:2] == ["20210131", "급여중지"]
    row = material("B0059403", "20270601")
    assert row["state"] == "해당일 확인 불가"
    assert row["announcements"][0][0] == "20270601"
    assert row["announcements"][0][3][0:2] == ["2026-240", 6]
    _, _, rows = resolve_published(preview, "M1019490", "20261207")
    proof, = [row for row in rows if row["namespace"] == "28658"]
    manifest = json.loads((preview / MANIFEST_PATH).read_bytes())
    detail = decode_material_history(read_asset(preview, proof["detail"]), manifest["material_sources"])
    start, end, fields, events = detail["events"][0]
    assert (start, end, len(events)) == ("20261201", "20261208", 2)
    assert fields["amount"][0] == 3090
    assert fields["rate"][0] == 90
    assert detail["locations"][fields["amount"][1]][4:6] == [25, 8]
    assert detail["locations"][fields["rate"][1]][4:6] == [107, 10]
    assert material("M1019490", "20261211")["state"] == "해당일 확인 불가"


def test_default_material_mode_and_dated_class(preview):
    manifest = json.loads((preview / MANIFEST_PATH).read_bytes())
    assert browse_mode(manifest["windows"], "20261211") == "all"
    assert browse_mode(manifest["windows"], "20210115") == "dated"
    assert browse_mode(manifest["windows"], "20261211", "dated") == "dated"
    _, _, rows = resolve_published(preview, "035010", "20210115")
    row, = [item for item in rows if item["namespace"] == "28658"]
    assert row["scope"] == "class"
    assert any(entry[3] == "C5031011" for reference, _, _ in row["detail"] for entry in read_asset(preview, reference))
    assert resolve_published(preview, "자473가(1)(다", "20221101")[2] == []


def receipt_rows(codes):
    rows = [[code, "품목"] for code in codes]
    page = ["material", 1, len(rows), len(rows), codes[0], codes[-1], digest(compact(rows))]
    return rows, [page]


def test_promotion_is_atomic_and_reuses_projection(tmp_path):
    rows, pages = receipt_rows(["B0000001", "B0000002"])
    old = promote(tmp_path, "20261211", rows, pages)
    current = tmp_path / CURRENT
    original = current.read_bytes()
    with pytest.raises(ValueError):
        promote(tmp_path, "20261212", rows[:-1], pages)
    assert current.read_bytes() == original
    assert load_material_observation(tmp_path) == (old, rows)
    repeat = promote(tmp_path, "20261212", rows, pages)
    assert repeat["projection"] == old["projection"]
    assert len(material_edition_paths(tmp_path)) == 4
    replacement = promote(tmp_path, "20261213", *receipt_rows(["B0000003"]))
    canonical = material_edition_paths(tmp_path)
    assert len(canonical) == 3
    assert tmp_path / old["projection"]["name"] not in canonical
    assert tmp_path / replacement["projection"]["name"] in canonical
    (tmp_path / replacement["projection"]["name"]).write_bytes(b"bad")
    with pytest.raises(ValueError):
        load_material_observation(tmp_path)


def test_collector_rejects_changing_boundary_and_retries_bad_pages():
    sleep = Mock()
    provider_row = {"mcatCd": "B0000001", "itmNm": "품목", "mxUnprc": 500}
    valid = compact({"response": {"header": {"resultCode": "00"},
                                   "body": {"totalCount": 1, "pageNo": 1, "items": {"item": provider_row}}}})
    request = Mock(side_effect=[IncompleteRead(b""), valid])
    rows, page = fetch_page(1, "sample", request=request, sleep=sleep)
    assert rows == [["B0000001", "품목"]]
    sleep.assert_called_once_with(1)
    broken = Mock(side_effect=[(rows, page), (rows, [*page[:-1], "b" * 64])])
    with pytest.raises(ValueError, match="경계 페이지"):
        collect("sample", fetch=broken, clock=lambda: "20261212")


def test_failed_refresh_uses_only_complete_prior_edition(tmp_path, monkeypatch, capsys):
    from drug_criteria.cli import fetch_material_observation

    directory = tmp_path / "stage4b"
    old = promote(directory, "20261211", *receipt_rows(["B0000001"]))
    monkeypatch.setattr(fetch_material_observation, "DATA", tmp_path)
    from drug_criteria.sources.hira.material_observation import TRANSPORT

    pagesize = TRANSPORT["page_size"]
    first_page = compact({"response": {"header": {"resultCode": "00"}, "body": {
        "totalCount": pagesize + 1, "pageNo": 1,
        "items": {"item": [{"mcatCd": f"B{i:07d}", "itmNm": "품목"} for i in range(pagesize)]},
    }}})

    def request(number, key):
        if number == 1:
            return first_page
        raise IncompleteRead(b"")

    requests = Mock(side_effect=request)
    pause = Mock()
    monkeypatch.setattr(fetch_material_observation, "collect", lambda key: collect(
        key, fetch=lambda number, token: fetch_page(number, token, request=requests, sleep=pause)))
    monkeypatch.setenv("HIRA_DATA_GO_KEY", "sample")
    monkeypatch.setattr("sys.argv", ["fetch_material_observation"])
    fetch_material_observation.main()
    output = capsys.readouterr().out
    assert "이전 판 사용" in output and "20261211" in output
    assert load_material_observation(directory)[0] == old

    monkeypatch.setattr("sys.argv", ["fetch_material_observation", "--require-refresh"])
    with pytest.raises(SystemExit, match="갱신하지 못했습니다"):
        fetch_material_observation.main()
    assert load_material_observation(directory)[0] == old
    assert [call.args[0] for call in requests.call_args_list] == [1, 2, 2, 2, 2] * 2
    assert [call.args[0] for call in pause.call_args_list] == [1, 2, 4] * 2


def test_build_gate_counts_raw_bytes_files_and_shared_home():
    written = []
    assets = Assets(lambda path, _: written.append(path))
    assets.raw = MAX_RAW_BYTES - 2
    assets.files = MAX_FILES - 1
    assets.write("targets/a", b"aa")
    assert written == ["targets/a"]
    with pytest.raises(ValueError, match="크기 한도"):
        assets.write("targets/b", b"")
    with pytest.raises(ValueError, match="크기 한도"):
        assets.check_home(b"a")

    assets.files -= 1
    with pytest.raises(ValueError, match="크기 한도"):
        assets.write("targets/b", b"a")
    assert written == ["targets/a"]


def test_packed_detail_selection_preserves_digest(preview):
    _, _, rows = resolve_published(preview, "M1019490", "20261207")
    proof, = [row for row in rows if row["namespace"] == "28658"]
    path, checksum, selector = proof["detail"]
    packed = read_asset(preview, [path, checksum])
    assert packed[selector] == read_asset(preview, proof["detail"])
    assert len(packed) > 1
    with pytest.raises(ValueError, match="선택한 항목"):
        read_asset(preview, [path, checksum, "missing"])
    with pytest.raises(ValueError, match="해시"):
        read_asset(preview, [path, "0" * 64, selector])


def test_exact_reader_accepts_previous_preview_format(tmp_path):
    code = "abc"
    directory = tmp_path / "targets"

    def pin(value):
        content = compact(value)
        checksum = digest(content)
        target = directory / f"{checksum}.json"
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(content)
        return [target.relative_to(tmp_path).as_posix(), checksum]

    terminal = pin({code: [{"namespace": "legacy", "label": "ABC"}]})
    branches = pin({"branches": [code], "leaves": {code + "$": terminal}})
    manifest = {"version": 1, "exact": {digest(b"a")[:2]: branches}}
    assert exact_rows(tmp_path, manifest, code) == [{"namespace": "legacy", "label": "ABC"}]


@pytest.mark.parametrize("day", ["20260706", "20261212"])
def test_compound_context_keeps_planes_independent(preview, day):
    _, _, rows = resolve_published(preview, "D0001010 10100", day)
    assert {row["namespace"] for row in rows if row.get("code") == "D0001010"} == {"28658", "3074384"}
    assert {row["operation"] for row in rows if row["namespace"] == "15021028"} == {"diagnosis", "korean_medicine"}
    _, _, rows = resolve_published(preview, "자658주1 V193", day)
    assert {row["label"] for row in rows if row["namespace"] == "43592"} == {"250650", "250651"}
    assert any("f9f0963e3b28811d" in row.get("path", "") for row in rows)
    if day == "20261212":
        scopes = [row for row in rows if row["namespace"] in {"43592", "36368"}]
        assert {row["namespace"] for row in scopes} == {"43592", "36368"}
        for row in scopes:
            assert "fields" not in row
            assert row["field_locators"]


def test_date_evidence_reaches_stdout_and_report(preview, capsys):
    _, _, rows = resolve_published(preview, "B0059403", "20270601")
    _, _, special = resolve_published(preview, "V193", "20261212")
    _, _, selective = resolve_published(preview, "250650", "20261212")
    targets = [*rows, *special, *selective]
    for row in targets:
        print_stage4b_target(preview, row)
    report = build_html_report(["B0059403"], [], stage4b_targets=targets, stage4b_site_url=preview.as_uri())
    for output in (capsys.readouterr().out, report):
        assert "2027-06-01 급여중지 예고 · 제2026-240호 · 첨부 6" in output
        assert "마지막 확인의 항목별 근거" in output
        assert "본인부담률 80%" not in output


@pytest.mark.parametrize("mutation", [
    "selector", "announcement", "browse_page", "selective_missing", "item_missing", "class_missing",
    "selective_empty", "selective_unlocated", "selective_gap",
    "selective_duplicate", "selective_extended", "selective_overlap",
])
def test_publication_gate_rejects_broken_pins_and_announcement(preview, tmp_path, mutation):
    root = tmp_path / "publication"
    shutil.copytree(preview, root)
    files = {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}
    assert check_stage4b_links(root, files) > 20
    original_manifest = (root / MANIFEST_PATH).read_bytes()
    manifest = json.loads(original_manifest)

    def pin(folder, value):
        raw = compact(value)
        relative = f"targets/{folder}/{digest(raw)}.json"
        (root / relative).write_bytes(raw)
        files.add(relative)
        return [relative, digest(raw)]

    if mutation == "browse_page":
        pages = read_asset(root, manifest["browse"]["all"]["pages"])
        pages[0] = "f" * 64
        manifest["browse"]["all"]["pages"] = pin("browse-pages", pages)
    else:
        target = "250650" if mutation.startswith("selective_") else "035010" if mutation == "class_missing" else "b0059403"
        for key, ref in manifest["exact"].items():
            shard = read_asset(root, ref)
            if target in shard:
                break
        if mutation.startswith("selective_") and mutation != "selective_missing":
            row = next(row for row in shard[target] if row["namespace"] == "43592")
            groups = read_asset(root, row["detail"])
            if mutation == "selective_empty":
                groups = []
            elif mutation == "selective_unlocated":
                del groups[0][3]["printed_code"]
            elif mutation == "selective_duplicate":
                groups.append(groups[0][:])
                row["spans"].append(row["spans"][0][:])
            elif mutation == "selective_overlap":
                scope, start, end, fields = groups[0]
                later = (date.fromisoformat(start) + timedelta(days=1)).strftime("%Y%m%d")
                groups.append([scope, later, end, fields])
                row["spans"].append([later, end, "selective", fields["printed_code"][1]])
            else:
                end = date.fromisoformat(groups[0][2])
                change = -1 if mutation == "selective_gap" else 4
                groups[0][2] = (end + timedelta(days=change)).strftime("%Y%m%d")
            row["detail"] = pin("selective", groups)
            manifest["exact"][key] = pin("exact", shard)
        elif mutation.endswith("_missing"):
            if mutation == "selective_missing":
                row = next(row for row in shard[target] if row["namespace"] == "43592")
                del row["detail"]
            else:
                kind = "c" if mutation == "class_missing" else "m"
                row = next(row for row in shard[target] if row[0] == kind)
                row[4] = None
            manifest["exact"][key] = pin("exact", shard)
        elif mutation == "selector":
            item = next(row for row in shard[target] if row[0] == "m")
            item[4][-1] = "missing"
            manifest["exact"][key] = pin("exact", shard)
        else:
            item = next(row for row in shard[target] if row[0] == "m")
            source_id = item[5][0][3][0]
            manifest["material_sources"][source_id][-1] = "https://outside.invalid/notice"
    new_manifest = compact(manifest)
    (root / MANIFEST_PATH).write_bytes(new_manifest)
    home = root / "index.html"
    home.write_text(home.read_text().replace(digest(original_manifest), digest(new_manifest)))
    exception = OSError if mutation == "browse_page" else ValueError
    error = "selective" if mutation.startswith("selective_") and mutation != "selective_missing" else None
    with pytest.raises(exception, match=error):
        check_stage4b_links(root, files)


def test_fee_receipt_rejects_extra_fields_and_duplicate_keys(tmp_path):
    reference = "fee-observation-receipt.json"
    original = json.loads((DATA / "stage4b" / reference).read_bytes())
    for payload in [compact({**original, "extra": "unreviewed"}),
                    compact(original).replace(b'"kind":', b'"kind":"duplicate","kind":', 1)]:
        (tmp_path / reference).write_bytes(payload)
        with pytest.raises(ValueError):
            fee_observation(tmp_path, {"name": reference, "bytes": len(payload), "sha256": digest(payload)})


def gzip_with_filename(value):
    buffer = io.BytesIO()
    with gzip.GzipFile(filename="unapproved.json", mode="wb", fileobj=buffer, mtime=0) as stream:
        stream.write(compact(value))
    return buffer.getvalue()


@pytest.mark.parametrize("mutation", ["metadata", "extra_member", "object_row", "retained_archive"])
def test_material_candidate_rejects_repinned_unapproved_artifacts(tmp_path, mutation):
    rows, pages = receipt_rows(["B0000001"])
    receipt = promote(tmp_path, "20261211", rows, pages)
    if mutation == "retained_archive":
        receipt["pages"][0][6] = "0" * 64
        raw = compact(receipt)
        filename = f"material-observation-20261211-{digest(raw)}.json"
    else:
        if mutation == "object_row":
            compressed = zipped([{"mcatCd": rows[0][0], "itmNm": rows[0][1]}])
        elif mutation == "metadata":
            compressed = gzip_with_filename(rows)
        else:
            compressed = zipped(rows) + zipped([])
        name = f"material-code-name-{digest(compressed)}.json.gz"
        (tmp_path / name).write_bytes(compressed)
        receipt["projection"] = pin(name, compressed)
        raw = compact(receipt)
        filename = CURRENT
    (tmp_path / filename).write_bytes(raw)
    with pytest.raises(ValueError):
        material_edition_paths(tmp_path)


@pytest.mark.parametrize("mutation", ["metadata", "object_row", "extra_field"])
def test_fee_candidate_rejects_repinned_unapproved_projection(tmp_path, mutation):
    directory = DATA / "stage4b"
    procedure_name = "procedure-manifest.json"
    receipt_name = "fee-observation-receipt.json"
    projection_name = "fee-block2-observation.json.gz"
    procedure = json.loads((directory / procedure_name).read_bytes())
    fee = json.loads((directory / receipt_name).read_bytes())
    projection = json.loads(gzip.decompress((directory / projection_name).read_bytes()))
    if mutation == "metadata":
        compressed = gzip_with_filename(projection)
    else:
        if mutation == "object_row":
            projection["rows"][0] = {"mdfeeCd": projection["rows"][0][1]}
        else:
            projection["unapproved"] = True
        compressed = zipped(projection)
    (tmp_path / projection_name).write_bytes(compressed)
    fee["projection"] = pin(projection_name, compressed)
    receipt = compact(fee)
    (tmp_path / receipt_name).write_bytes(receipt)
    procedure["fee_observation"] = pin(receipt_name, receipt)
    (tmp_path / procedure_name).write_bytes(compact(procedure))
    with pytest.raises(ValueError):
        stage4b_source_paths(tmp_path)


@pytest.mark.parametrize(("code", "day", "count", "rate"), [
    ("250081", "20240501", 3, "80"),
    ("250081", "20241201", 4, "80"),
    ("250082", "20241201", 4, "80"),
    ("250010", "20230101", 2, "80"),
    ("259999", "20230101", 2, None),
])
def test_overlapping_selective_groups_reach_compound_cli_and_report(preview, capsys, code, day, count, rate):
    query = f"{code} 10100"
    _, _, rows = resolve_published(preview, query, day)
    target, = [row for row in rows if row["namespace"] == "43592"]
    selection = target["selective"]
    groups = selection["groups"]
    assert len(groups) == count
    assert len({(scope, fields["code_name"][0]) for scope, _, _, fields in groups}) == count
    assert selection["rate"] == rate
    assert selection["conflict"] == (rate is None)
    if code in {"250081", "250082"}:
        scopes = {scope.split("|", 1)[1] for scope, *_ in groups}
        assert scopes >= {"냉동제거술용", "간암냉동제거술[유도료별도산정]", "경피적냉동제거술[유도료별도산정]-간암"}
        assert any(scope.endswith("근골격계종양") for scope in scopes) == (count == 4)
        if count == 4:
            assert ("20241201", "2024-229") in {(start, fields["printed_code"][1][0])
                                                for _, start, _, fields in groups}
    else:
        assert len({fields["code_name"][0] for _, _, _, fields in groups}) == 2

    print_stage4b_target(preview, target)
    markup = build_html_report([query], [], stage4b_targets=[target], stage4b_site_url=preview.as_uri())
    for output in (capsys.readouterr().out, markup):
        if rate:
            assert output.count("본인부담률 80%") == 1
        else:
            assert "본인부담률은 적용 범위에 따라 다릅니다." in output
            assert "50%" not in output and "90%" not in output
        for scope, _, _, fields in groups:
            assert f'적용 범위 {scope.split("|", 1)[1]} · 구분 {fields["code_name"][0]}' in output
            for field in ("printed_code", "code_name", "copay_rate"):
                notice, _, _, _, line, column, url = fields[field][1]
                assert f"제{notice}호" in output and f"행 {line} · 열 {column}" in output
                assert url in output


def test_stage4b_coverage_entries_use_verified_source_counts(reviewed_inputs):
    sources = load_registry()
    stage4b_coverage(sources, reviewed_inputs)
    by_id = {row["id"]: row for row in sources}
    expected = {"28658": (32582, "과거 코드"), "36723": (10, "연결"), "43592": (272, "코드"),
                "36368": (1, "코드"), "3074384": (reviewed_inputs.material_receipt["projected_row_count"], "코드"),
                "15077713": (7105, "행위 코드")}
    for identifier, (count, unit) in expected.items():
        assert by_id[identifier]["published_count"] == count
        assert by_id[identifier]["published_unit"] == unit
    material = by_id["28658"]
    assert len(material["historical_windows"]) == 6
    assert material["december_codes"] == 505 and material["december_checked"] == "20261207"
    assert "전체 행위수가 목록 미수록" in by_id["36723"]["history"]
    assert by_id["36723"]["publish_mode"] == "link"
    assert "급여 상태와 금액 미확인" in by_id["3074384"]["history"]
    assert "2025년 심사" in by_id["15077713"]["history"]


def test_a_procedure_code_is_shown_with_its_statistics_name(preview, capsys):
    _, _, rows = resolve_published(preview, "N0143", "20261212")
    row, = [row for row in rows if row["namespace"] == "15077713"]
    print_stage4b_target(preview, row)
    markup = build_html_report(["N0143"], [], stage4b_targets=[row], stage4b_site_url=preview.as_uri())
    for output in (capsys.readouterr().out, markup):
        assert "티눈제거술(전기소작,냉동응고술 또는 약물밀봉대) (자14-1가)" in output


def test_active_selective_scope_citations_reach_stdout_and_html(preview, capsys):
    _, _, rows = resolve_published(preview, "자658주1 V193", "20260706")
    targets = [row for row in rows if row["namespace"] == "43592"]
    assert len(targets) == 2
    for row in targets:
        print_stage4b_target(preview, row)
    markup = build_html_report(["자658주1 V193"], [], stage4b_targets=targets, stage4b_site_url=preview.as_uri())
    for output in (capsys.readouterr().out, markup):
        for qualifier, line in (("기구", 75), ("GUIDE WIRE", 76)):
            assert f"구분 경피적 대동맥판 삽입술에서의 경피적 뇌색전방어기구 거치술용 {qualifier}" in output
            assert f"행 {line} · 열 5" in output
        assert output.count("본인부담률 80%") == 2


@pytest.mark.parametrize(("query", "day", "revision"), [
    ("N0143", "20261206", "c4f39aa09c4dae7c"),
    ("S0435", "20221031", "9b092549b9c0a395"),
    ("S0435", "20221101", "8732d8065f91e8cb"),
    ("Detachable coil", "20191031", "cc6b80bb09bea8ed"),
    ("Detachable coil", "20191101", "15004de20c70c07f"),
])
def test_resolved_revision_link_reaches_rendered_public_body(preview, query, day, revision):
    # The corn criterion is reached from the verified parent of N0143's statistical class.
    resolved_query = "자14-1" if query == "N0143" else query
    _, _, rows = resolve_published(preview, resolved_query, day)
    route, = [row["path"] for row in rows if row.get("path", "").endswith("#revision-" + revision)]
    destination = urlsplit(route)
    html = (preview / destination.path).read_text()
    body = html.split(f'id="{destination.fragment}"', 1)[1].split("</article>", 1)[0].casefold()
    if query == "S0435":
        assert all(word in body for word in ("cable", "1/4", "cortical electrode", "foramen ovale electrode", "depth electrode"))
        assert ("stylet" in body) == (day == "20221101")
    elif query == "N0143":
        assert all(word in body for word in ("제2023-121호", "티눈제거술", "손ㆍ발"))
    else:
        assert all(word in body for word in ("detachable coil", "뇌동맥류", "급여개수"))
    assert destination.query == f"date={day}"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is required to replay the shipped browser resolver.")
def test_browser_broad_fixture_and_compound_order_match_python(preview, reviewed_inputs):
    script = Path(__file__).with_name("stage4b-fixture-check.cjs")
    output = subprocess.check_output(["node", str(script), str(preview)], text=True)
    browser = json.loads(output)
    expected = sum("catheter" in name_key(name) for _, name in reviewed_inputs.observed_materials)
    assert browser["browse"] == [expected, expected]
    assert browser["first"] == [3, 3]
    assert all(waves >= 10 for waves in browser["waves"])
    _, _, cli = resolve_published(preview, "S0435 10100", "20221101")
    identities = [[r["namespace"], r.get("operation"), r.get("code") or r["label"], r.get("path")] for r in cli]
    assert browser["ordered"] == identities
    for code, day in (("250081", "20240501"), ("250081", "20241201"), ("250010", "20230101"), ("259999", "20230101")):
        _, _, rows = resolve_published(preview, f"{code} 10100", day)
        target, = [row for row in rows if row["namespace"] == "43592"]
        assert browser["selective"][f"{code} {day}"] == target["selective"]
    seeg = next(index for index, row in enumerate(identities) if row[0] == "criterion")
    assert all(index < seeg for index, row in enumerate(identities) if row[2] == "10100")


@pytest.mark.parametrize("mutation", ["fee_locator", "fee_path", "material_label", "browse_proof", "material_ref", "class_ref", "class_interval", "criterion_extra", "criterion_key"])
def test_publication_rejects_unauthorized_stage4b_fields(monkeypatch, mutation):
    from types import SimpleNamespace
    from drug_criteria.site import stage4b as publication

    data = SimpleNamespace(
        material_locators={0: ("2020-99", 1, "a" * 64, "표", 4, 1)},
        material_receipt={"fetched_on_kst": "20261212"},
        observed_materials=[("D0001010", "카테터")],
        historical_materials={"D0001010": [("20200501", "20200601", "active", {"name": ["카테터", 0], "class_code": ["250140", 0],
                                      "class_name": ["감시용 탐침", 0]}, 0)]},
        december_materials={}, december_checked="20261212", fee_rows=[("diagnosis", "10100")],
        fee_receipt={"fetched_on_kst": "20261212", "operations": [{"scope": "diagnosis", "endpoint": "/getFee"}]},
        statistic_rows=[], statistics={}, witness_rows=[], special={}, selective_classes={},
    )
    material = publication.material_assets
    procedure = publication.procedure_assets
    criterion = publication.criterion_assets

    def criterion_mutation(coverage, relations, rows):
        criterion(coverage, relations, rows)
        if mutation == "criterion_extra":
            rows["사마귀제거술"][0]["extra"] = "검토하지 않은 필드"
        if mutation == "criterion_key":
            rows["미승인 별칭"] = rows.pop("사마귀제거술")

    def material_mutation(data, assets, rows, sources):
        windows, browse = material(data, assets, rows, sources)
        if mutation == "material_label":
            rows["d0001010"][1][2] = "승인되지 않은 명칭"
        if mutation == "browse_proof":
            browse["dated"][0][2].clear()
        if mutation == "material_ref":
            rows["d0001010"][1][4][0] = "targets/material-history/other.json"
        if mutation == "class_ref":
            rows["250140"][0][4][0][0][1] = "b" * 64
        if mutation == "class_interval":
            rows["250140"][0][4][0][1] = "20200502"
        return windows, browse

    def fee_mutation(data, assets, rows):
        procedure(data, assets, rows)
        if mutation == "fee_locator":
            rows["10100"][0]["locator"] = ["/other"]
        if mutation == "fee_path":
            rows["10100"][0]["path"] = "https://www.data.go.kr/data/3074384/openapi.do"

    monkeypatch.setattr(publication, "material_assets", material_mutation)
    monkeypatch.setattr(publication, "procedure_assets", fee_mutation)
    monkeypatch.setattr(publication, "criterion_assets", criterion_mutation)
    from drug_criteria.contracts.public_search import WART_ITEM

    members = [{"item_id": WART_ITEM, "title_display": "사마귀", "revision_id": "wart",
                "domain": "행위", "page_path": "criteria/wart.html"}]
    with pytest.raises(ValueError, match="검토한 원천|수가 코드 관측|검토한 원장"):
        publication.stage4b_output(data, {"build_id": "fixture", "benefit_members": members}, [], "20261212", lambda *args: None)


@pytest.mark.parametrize("query", ["V193", "250650"])
def test_exact_code_leads_after_its_proof_ends_without_its_values(preview, query):
    from drug_criteria.cli.search import visible_routes
    _, _, rows = resolve_published(preview, query, "20261212")
    shown, order = visible_routes(rows, [], {}, False)
    assert order[0] == "sec-stage4b-exact"
    assert shown[0]["label"] == query and shown[0]["state"] == "해당일 확인 불가"
    assert "fields" not in shown[0] and "assignment_key" not in shown[0]


@pytest.mark.parametrize("query, leading", [("마16가(2)", False), ("KA162 마16가(2)", True), ("마16가(2) KA162", True)])
def test_ended_procedure_rows_lead_by_billing_code_in_any_word_order(monkeypatch, query, leading):
    from drug_criteria.cli.search import exact_code_rows
    from drug_criteria.search import stage4b
    row = {"namespace": "36723", "operation": "diagnosis", "label": "마16가(2)", "code": "KA162", "area": "행위",
           "path": "targets/procedure.html", "spans": [["20260101", "20261209", "witness", None]]}
    monkeypatch.setattr(stage4b, "exact_rows", lambda _site, _manifest, key: (
        [dict(row)] if exact_key(key) in {"마16가(2)", "ka162"} else []))
    parsed = {"codes": [exact_key(part) for part in query.split()], "routes": []}
    rows = stage4b.resolve_query(None, {"fee_lookup": "https://example.invalid"}, query, "20261222", parsed)
    exact, leads = exact_code_rows(rows)
    assert leads is leading and len(exact) == int(leading)
    assert all("assignment_key" not in item for item in rows if item["namespace"] == "36723")


def test_in_force_text_output_drops_the_ended_exact_code(preview):
    from drug_criteria.cli.search import exact_code_rows, filtered_routes
    _, _, rows = resolve_published(preview, "V193", "20261212")
    assert exact_code_rows(filtered_routes(rows, {}, False))[1]
    assert exact_code_rows(filtered_routes(rows, {}, True)) == ([], False)
    assert exact_code_rows(filtered_routes(rows, {"area": "약제"}, False)) == ([], False)


def test_home_and_cli_default_dates_must_agree(preview, tmp_path):
    root = tmp_path / "site"
    shutil.copytree(preview, root)
    files = {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}
    home = root / "index.html"
    control = '<div class="coverage-date" id="care-date-control" data-collected="{}" hidden>'
    original = home.read_text(encoding="utf-8")
    home.write_text(original + control.format("20261207"), encoding="utf-8")
    check_stage4b_links(root, files)
    home.write_text(original + control.format("20261222"), encoding="utf-8")
    with pytest.raises(ValueError, match="기본 진료일"):
        check_stage4b_links(root, files)
