import json
import os
from pathlib import Path

import pytest

from drug_criteria.contracts.text_normalization import compact_name


FIXTURE = json.loads((Path(__file__).parent / "fixtures/target_name_coverage.json").read_bytes())


@pytest.mark.parametrize("case", FIXTURE["cases"], ids=lambda row: row["id"])
def test_real_release_keeps_reviewed_target_queries(case):
    root = os.environ.get("TARGET_NAME_RELEASE_SITE")
    if root is None:
        pytest.skip("게시 후보 경로를 지정하면 실제 이름 색인을 확인합니다.")
    index = json.loads((Path(root) / "targets/index.json").read_bytes())
    target = case["target"]
    assert target in index["names"].get(compact_name(case["query"]), ())
    path = f'targets/drug/{case["slug"]}.html'
    assert index["targets"][target][0] == path
    assert (Path(root) / path).is_file()
