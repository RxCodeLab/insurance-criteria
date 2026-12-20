import argparse
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path

from drug_criteria.contracts.source_authorization import RESPONSE_DEFAULT_META, RESPONSE_ORIGINS_PATH
from drug_criteria.search.response import published_dated_states, published_response_inputs
from drug_criteria.storage.search_records import RESPONSE_CRITERION_FEEDS

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "eval" / "public_search_v2.jsonl"
BROWSER = ROOT / "eval" / "p3c_response_pair_browser.js"
BROWSER_UI = ROOT / "eval" / "p3c_response_pair_ui.js"
PINNED = ("search-index.json", "coverage/phase1.json", "search-lookup.json", RESPONSE_ORIGINS_PATH)
FIRST = 10


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def input_pins(site):
    return {"cases": digest(CASES), **{name: digest(site / name) for name in PINNED}}


def legacy_copy(site, target):
    for folder, _, files in os.walk(site):
        relative = Path(folder).relative_to(site)
        (target / relative).mkdir(parents=True, exist_ok=True)
        for name in files:
            if relative == Path(".") and name == "index.html":
                continue
            os.link(Path(folder) / name, target / relative / name)
    home = (site / "index.html").read_text(encoding="utf-8")
    if home.count(RESPONSE_DEFAULT_META) != 1:
        raise SystemExit("the site does not carry the dated default")
    (target / "index.html").write_text(home.replace("\n" + RESPONSE_DEFAULT_META, ""), encoding="utf-8")


def cli(site, case):
    command = [sys.executable, "-m", "drug_criteria.cli.search", "--site", str(site), "--no-open", "--json",
               "--date", case["care_date"]]
    if case["material_mode"] != "auto":
        command.extend(["--material-mode", case["material_mode"]])
    for facet, value in case["filters"].items():
        command.extend(["--" + facet, value])
    result = subprocess.run([*command, "--", case["query"]], capture_output=True, text=True, timeout=120, cwd=ROOT)
    if result.returncode:
        return {"error": result.stderr.strip().splitlines()[-1:]}
    return json.loads(result.stdout)


def lane(surface):
    return [(group["tier"], group["members"][0]["target"], group["members"][0]["state"],
             [[member["id"], member["state"]] for member in group["members"]]) for group in surface.get("groups", [])]


def member_states(groups):
    return {(group[1], member): state for group in groups[:FIRST] for member, state in group[3]}


def changes(before, after):
    keys_before, keys_after = [row[1] for row in before], [row[1] for row in after]
    tiers_after, states_before = {row[1]: row[0] for row in after}, {row[1]: row[2] for row in before[:FIRST]}
    return {
        "groups": len(after), "lost": sorted(set(keys_before) - set(keys_after)),
        "lost_first": sorted(set(keys_before[:FIRST]) - set(keys_after[:FIRST])),
        "tiers_changed": sorted(key for tier, key, *_ in before if key in tiers_after and tiers_after[key] != tier),
        "reordered": keys_before != keys_after,
        "states_changed_first": sorted([key, states_before[key], state] for _, key, state, _ in after
                                       if key in states_before and states_before[key] != state),
        "member_states_changed_first": sorted(
            [*key, before_state, after_states[key]] for key, before_state in member_states(before).items()
            if key in (after_states := member_states(after)) and after_states[key] != before_state),
    }


def compare(case, legacy, dated):
    rest = {key: value for key, value in dated.items() if key not in ("groups", "criteria_state")}
    return {
        "id": case["id"], "query": case["query"], "date": case["care_date"],
        "errors": [name for name, surface in (("legacy", legacy), ("dated", dated)) if "error" in surface],
        **changes(lane(legacy), lane(dated)),
        "other_lanes_changed": rest != {key: value for key, value in legacy.items() if key != "groups"},
        "criteria_state": dated.get("criteria_state", {}).get("state"),
        "reason": dated.get("criteria_state", {}).get("reason"),
        "dated_lane": lane(dated)[:FIRST], "legacy_lane": lane(legacy)[:FIRST],
    }


def browser_lanes(site, cases):
    payload = {"site": str(site), "cases": [{"id": case["id"], "query": case["query"], "date": case["care_date"],
                                             "filters": case["filters"]} for case in cases]}
    result = subprocess.run(["node", str(BROWSER_UI)], input=json.dumps(payload), capture_output=True, text=True,
                            check=True, timeout=3600, cwd=ROOT)
    lanes = json.loads(result.stdout.strip().splitlines()[-1])
    rows = []
    for case in cases:
        legacy, dated = lanes[case["id"]]["legacy"], lanes[case["id"]]["dated"]
        errors = [name for name, value in (("legacy", legacy), ("dated", dated)) if "error" in value]
        row = {"id": case["id"], "errors": errors, "state": dated.get("state")}
        if not errors:
            row.update(changes([tuple(group) for group in legacy["groups"]], [tuple(group) for group in dated["groups"]]))
            row["dated_lane"] = [tuple(group) for group in dated["groups"][:FIRST]]
            row["legacy_lane"] = [tuple(group) for group in legacy["groups"][:FIRST]]
        rows.append(row)
    return rows


def python_states(site, days):
    criteria = json.loads((site / "search-index.json").read_bytes())
    coverage = json.loads((site / "coverage/phase1.json").read_bytes())
    origins = json.loads((site / RESPONSE_ORIGINS_PATH).read_bytes())
    rows, feeds = published_response_inputs(criteria, coverage, origins)
    result = {}
    for day in days:
        states, empty = published_dated_states({"date": day, "filters": {"series": list(RESPONSE_CRITERION_FEEDS)}},
                                               rows, feeds)
        result[day] = {"states": {str(index): list(value) for index, value in sorted(states.items())}, "empty": empty}
    return result


def browser_states(site, days):
    result = subprocess.run(["node", str(BROWSER)], input=json.dumps({"site": str(site), "days": days}),
                            capture_output=True, text=True, check=True, timeout=600)
    return json.loads(result.stdout)


def main():
    parser = argparse.ArgumentParser(description="Paired replay of the legacy ranking and the dated default.")
    parser.add_argument("site", type=Path, help="guarded build with the dated default flag")
    parser.add_argument("scratch", type=Path, help="empty folder for the legacy copy and the report")
    parser.add_argument("--pins", type=Path, default=ROOT / "eval" / "response_pair_inputs.json")
    parser.add_argument("--write-pins", action="store_true")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    pins = input_pins(args.site)
    if args.write_pins:
        args.pins.write_text(json.dumps(pins, indent=1) + "\n", encoding="utf-8")
    elif json.loads(args.pins.read_text(encoding="utf-8")) != pins:
        raise SystemExit("inputs differ from the pinned replay inputs")
    cases = [json.loads(line) for line in CASES.read_text(encoding="utf-8").splitlines() if line.strip()]
    legacy = args.scratch / "legacy-site"
    legacy_copy(args.site, legacy)
    with ThreadPoolExecutor(args.workers) as pool:
        surfaces = list(pool.map(lambda case: (cli(legacy, case), cli(args.site, case)), cases))
    rows = [compare(case, *pair) for case, pair in zip(cases, surfaces, strict=True)]
    browser_rows = browser_lanes(args.site, cases)
    days = sorted({case["care_date"] for case in cases})
    python, browser = python_states(args.site, days), browser_states(args.site, days)
    state_differences = {day: sorted(index for index in python[day]["states"].keys() | browser[day]["states"].keys()
                                     if python[day]["states"].get(index) != browser[day]["states"].get(index))
                         for day in days}
    def arm(rows):
        return {
            "errors": [row["id"] for row in rows if row["errors"]],
            "lost": {row["id"]: row["lost"] for row in rows if row.get("lost")},
            "lost_first": {row["id"]: row["lost_first"] for row in rows if row.get("lost_first")},
            "tiers_changed": {row["id"]: row["tiers_changed"] for row in rows if row.get("tiers_changed")},
            "reordered": [row["id"] for row in rows if row.get("reordered")],
            "states_changed_first": {row["id"]: row["states_changed_first"]
                                     for row in rows if row.get("states_changed_first")},
            "member_states_changed_first": {row["id"]: row["member_states_changed_first"]
                                            for row in rows if row.get("member_states_changed_first")},
        }

    by_id = {row["id"]: row for row in rows}
    summary = {
        "pins": pins, "cases": len(rows), "cli": arm(rows), "browser": arm(browser_rows),
        "runtimes_differ": {name: [row["id"] for row in browser_rows
                                   if not row["errors"] and [list(entry[:3]) for entry in row[name]]
                                   != [list(entry[:3]) for entry in by_id[row["id"]][name]]]
                            for name in ("dated_lane", "legacy_lane")},
        "other_lanes_changed": [row["id"] for row in rows if row["other_lanes_changed"]],
        "browser_criteria_states": {state: sum(row["state"] == state for row in browser_rows)
                                    for state in ("answered", "no_match", "uncovered", "partial", "failed")},
        "criteria_states": {state: sum(row["criteria_state"] == state for row in rows)
                            for state in ("answered", "no_match", "uncovered", "partial")},
        "partial": {row["id"]: row["reason"] for row in rows if row["criteria_state"] == "partial"},
        "days": days, "state_rows": {day: len(python[day]["states"]) for day in days},
        "state_differences": {day: indexes[:20] for day, indexes in state_differences.items() if indexes},
        "empty_differences": [day for day in days if python[day]["empty"] != browser[day]["empty"]],
    }
    (args.scratch / "pair_rows.json").write_text(json.dumps({"cli": rows, "browser": browser_rows}, ensure_ascii=False,
                                                            indent=1) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
