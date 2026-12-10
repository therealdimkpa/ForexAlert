#
from pathlib import Path
import sqlite3

from config import settings


def inspect_database(db_path_str: str) -> None:
    db_path = Path(db_path_str)
    if not db_path.is_absolute():
        db_path = Path(__file__).resolve().parent / db_path

    print(f"[INFO] Database path: {db_path}")
    if not db_path.exists():
        print("[WARN] Database file does not exist yet. Run main.py or add a rule first.")
        return

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name;"
        )
        tables = [row["name"] for row in cursor.fetchall()]

        if not tables:
            print("[INFO] Database exists, but no user tables were found.")
            return

        print(f"[OK] Found {len(tables)} table(s): {', '.join(tables)}")

        for table in tables:
            print(f"\n--- Table: {table} ---")
            cursor.execute(f"SELECT * FROM {table};")
            rows = cursor.fetchall()
            if not rows:
                print("(0 rows)")
                continue

            for idx, row in enumerate(rows, start=1):
                row_dict = dict(row)
                print(f"Row {idx}: {row_dict}")


if __name__ == "__main__":
    inspect_database(settings.db_path)