"""A four-question SQLite fixture for end-to-end tests without the benchmark data."""

import json
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from core import bench_bird


@contextmanager
def tiny_bird():
    with tempfile.TemporaryDirectory(prefix="rsi-test-", dir=Path(__file__).parent) as tmp:
        root = Path(tmp)
        db = root / "databases" / "books"
        db.mkdir(parents=True)
        con = sqlite3.connect(db / "books.sqlite")
        try:
            con.executescript("""
              CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, copies INT);
              INSERT INTO books VALUES(1, 'Waves', 3), (2, 'Orbit', 1), (3, 'Leaves', NULL);
            """)
        finally:
            con.close()
        gold = root / "answers.jsonl"
        rows = [
            {
                "question_id": i,
                "question": "What is the title of the book with the most copies?",
                "evidence": "Exclude unknown counts.",
                "SQL": "SELECT title FROM books WHERE copies=(SELECT MAX(copies) FROM books)",
                "db_id": "books",
            }
            for i in range(4)
        ]
        gold.write_text("".join(json.dumps(r) + "\n" for r in rows))
        splits = root / "splits.json"
        splits.write_text(json.dumps({"train": [0, 1, 2, 3], "train2": [0, 1], "dev2": [2, 3]}))
        with patch.multiple(bench_bird, BIRD=root, GOLD=gold, SPLITS=splits):
            yield bench_bird.Bird(), root
