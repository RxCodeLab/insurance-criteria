import sys

from drug_criteria.infra.collection_outcome import run_fetch
from drug_criteria.sources.law.drug import main


if __name__ == "__main__":
    sys.argv[0] = "python -m drug_criteria.cli.fetch_law"
    run_fetch(main)
