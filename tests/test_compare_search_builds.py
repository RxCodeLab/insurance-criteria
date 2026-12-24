import json
import subprocess
import sys


def test_comparison_names_the_field_that_differs(tmp_path):
    for name, digest in (("a", "old"), ("b", "new")):
        (tmp_path / name / "coverage").mkdir(parents=True)
        for path in ("search-lookup.json", "search-index.json", "documents-index.json", "coverage/phase1.json"):
            (tmp_path / name / path).write_text(json.dumps({"rows": [1, 2], "sha": digest if "lookup" in path else "same"}))
    result = subprocess.run([sys.executable, ".github/scripts/compare-search-builds.py", tmp_path / "a", tmp_path / "b"],
                            capture_output=True, text=True, check=True).stdout
    assert "search-lookup.json" in result and "/sha: old -> new" in result
    assert result.count("0 fields differ") == 3
