from pathlib import Path


BASE = Path(__file__).resolve().parents[2]
DATA = BASE / "data"
RAW = DATA / "raw"
DB_PATH = DATA / "criteria.db"
LEDGER_SUCCESSIONS = DATA / "coverage" / "ledger_successions.json"
BENEFIT_STAYS = DATA / "coverage" / "benefit_stays.json"
RATE_STAYS = DATA / "coverage" / "rate_stays.json"
