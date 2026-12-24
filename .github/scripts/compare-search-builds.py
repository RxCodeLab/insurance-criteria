"""Print the fields that differ between two builds of the shared search files."""
import json
import sys
from pathlib import Path

FILES = ("search-lookup.json", "search-index.json", "documents-index.json", "coverage/phase1.json")
SHOWN = 10


def differences(left, right, path=""):
    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(left.keys() | right.keys()):
            yield from differences(left.get(key), right.get(key), f"{path}/{key}")
    elif isinstance(left, list) and isinstance(right, list) and len(left) == len(right):
        for index, pair in enumerate(zip(left, right)):
            yield from differences(*pair, f"{path}[{index}]")
    elif left != right:
        yield path, left, right


def main(reference, candidate):
    for name in FILES:
        first, second = ((root / name).read_bytes() for root in (Path(reference), Path(candidate)))
        found = [] if first == second else list(differences(json.loads(first), json.loads(second)))
        print(f"{name}: {len(first):,} -> {len(second):,} bytes, {len(found)} fields differ")
        for path, old, new in found[:SHOWN]:
            print(f"  {path}: {str(old)[:160]} -> {str(new)[:160]}")


if __name__ == "__main__":
    main(*sys.argv[1:])
