"""Fixed locations. Everything is relative to the project root."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CORE = ROOT / "core"
DATA = ROOT / "data"
HARNESSES = ROOT / "harnesses"
RUNS = ROOT / "runs"
HISTORY = ROOT / "history"
LEDGER = RUNS / "ledger.jsonl"
CONFIG = ROOT / "config.json"
ENV = ROOT / ".env"
