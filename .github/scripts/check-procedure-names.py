"""Exercise reviewed procedure rewrites against a complete served publication."""

import argparse
import io
import json
import subprocess
import sys
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from drug_criteria.cli import search
from drug_criteria.cli.procedure_names import review, route_conflicts
from drug_criteria.contracts.procedure_names import PROCEDURE_NAMES, lookup_procedure_names, name_key
from drug_criteria.search.local import checked_lookup
from drug_criteria.storage.search_records import read_published_indexes, read_published_lookup


def cli(query, day, *, active=False, text=False):
    flags = ["--in-force"] if active else []
    command = ["search", "--site", "public", "--date", day, "--no-open", *flags, query]
    if not text:
        command.append("--json")
    with patch.object(sys, "argv", command), redirect_stdout(io.StringIO()) as out:
        search.main()
    return out.getvalue() if text else json.loads(out.getvalue())


def signature(result):
    return [(g["tier"], g["members"][0]["target"]) for g in result["groups"]]


def main(url):
    site = Path("public")
    raw, problem = read_published_lookup(site)
    pairs = lookup_procedure_names()
    assert not problem and raw["procedure_names"] == pairs
    assert not route_conflicts(site, raw, pairs)
    records, hashes = read_published_indexes(site)
    assert hashes["search-index.json"] == raw["index_sha256"]
    groups = {name_key(row["english"]): [row] for row in PROCEDURE_NAMES.values()}
    report = review(groups, [r for r in records if not r.get("role")], checked_lookup(dict(raw, procedure_names=[])))
    assert not report["lost"] and [x["pair"] for x in report["candidates"]] == pairs
    day = raw["as_of"]
    cases = [("Root Planing", "치근활택술", 5), ("Scaling", "치석제거", 8), ("Subgingival Curettage", "치주소파술", 5)]
    negative = ["ct", "test", "mri"]
    queries = [q for en, ko, _ in cases for q in (en.lower(), ko)] + negative + ["root planing"]
    fixtures = [dict(id=str(i), query=q, in_force=i == len(queries)-1, filters={}, material_mode="auto",
                     assertions=[], care_date=day) for i, q in enumerate(queries)]
    # The day after the build is later than every check: the criteria in force at the last check still have to be found.
    later = (datetime.strptime(day, "%Y%m%d") + timedelta(days=1)).strftime("%Y%m%d")
    fixtures.append({**fixtures[-1], "id": "later", "care_date": later})
    with TemporaryDirectory() as tmp:
        path, output = Path(tmp) / "queries.json", Path(tmp) / "browser.json"
        path.write_text(json.dumps(fixtures))
        subprocess.run(["node", ".github/scripts/public-search-browser.cjs", url, output, "--queries", path], check=True)
        browser = json.loads(output.read_bytes())
    results = {}
    for fixture in fixtures:
        i, query = fixture["id"], fixture["query"]
        page = browser[i]
        result = results[i] = cli(query, fixture["care_date"], active=fixture["in_force"])
        assert page.get("complete") and signature(page) == signature(result), (i, page.get("error"))
        if query in negative:
            assert result["procedure_name"] is None and page["procedure"] is None
            with patch.object(search, "checked_lookup", lambda value: checked_lookup(dict(value, procedure_names=[]))):
                assert cli(query, day) == result
    for n, (en, ko, minimum) in enumerate(cases):
        a, b = str(2*n), str(2*n+1)
        note = f"고시 영문 행위명: {en} → {ko}"
        assert note in cli(en.lower(), day, text=True)
        assert browser[a]["procedure"] == note and browser[b]["procedure"] is None
        assert results[a]["procedure_name"] == {"english": en, "korean": ko} and results[b]["procedure_name"] is None
        for channel in (results, browser):
            # The similar rows follow the words that were typed. What writes the name is the same for both.
            direct = [[row for row in signature(channel[i]) if row[0] != "semantic"] for i in (a, b)]
            assert direct[0] == direct[1] != []
            assert channel[a]["documents"] == channel[b]["documents"]
            assert sum(key.startswith("mohw_benefit:") for _, key in signature(channel[a])) >= minimum, en
    for channel in (results, browser):
        titles = [g["members"][0]["title"] for g in channel["0"]["groups"]]
        assert titles.index("전처치 없이 산정된 치주질환 수술의 인정기준") < titles.index("전처치 없이 산정된 차105 치은박리소파술 급여기준")
        assert all("차105" not in g["members"][0]["title"] for g in channel["9"]["groups"])
        assert channel["later"]["groups"]
    print(f"영문 행위명 {len(pairs)}건 · 게시 조회 대조 완료")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8765/")
    main(parser.parse_args().url)
