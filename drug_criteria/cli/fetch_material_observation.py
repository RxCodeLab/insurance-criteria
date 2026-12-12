import argparse
import os

from drug_criteria.contracts.paths import DATA
from drug_criteria.sources.hira.material_observation import collect
from drug_criteria.contracts.stage4b import DIRECTORY
from drug_criteria.storage.material_observation import load_material_observation, promote


def main():
    parser = argparse.ArgumentParser(description="심평원 치료재료 코드·품명 관측판을 수집합니다.")
    parser.add_argument("--require-refresh", action="store_true", help="수집 실패 시 이전 관측판으로 대체하지 않습니다.")
    args = parser.parse_args()
    directory = DATA / DIRECTORY
    try:
        key = os.environ.get("HIRA_DATA_GO_KEY")
        if not key:
            raise ValueError("HIRA_DATA_GO_KEY가 필요합니다.")
        receipt = promote(directory, *collect(key))
    except (OSError, EOFError, ValueError, KeyError, TypeError):
        if args.require_refresh:
            raise SystemExit("치료재료 관측판을 갱신하지 못했습니다.") from None
        try:
            receipt, _ = load_material_observation(directory)
        except (OSError, EOFError, ValueError, KeyError, TypeError):
            raise SystemExit("사용할 수 있는 치료재료 관측판이 없습니다.") from None
        print("::warning::치료재료 관측판 갱신 실패 · 이전 판 사용")
    print(f"치료재료 관측일 {receipt['fetched_on_kst']} · {receipt['projected_row_count']:,}개")


if __name__ == "__main__":
    main()
