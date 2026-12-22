import sqlite3
from pathlib import Path

from alembic import command
from alembic.config import Config


def test_catalog_upgrade_preserves_existing_rows(tmp_path, monkeypatch):
    database = tmp_path / "legacy.sqlite"
    with sqlite3.connect(database) as connection:
        connection.executescript("""
            CREATE TABLE shops (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
            CREATE TABLE product_varieties (id INTEGER PRIMARY KEY);
            CREATE TABLE bills (id INTEGER PRIMARY KEY, total_paise INTEGER NOT NULL);
            CREATE TABLE bill_items (id INTEGER PRIMARY KEY);
            CREATE TABLE shop_customers (id INTEGER PRIMARY KEY, phone TEXT NOT NULL, consent_at DATETIME NOT NULL);
            INSERT INTO shops VALUES (1, 'Shop');
            INSERT INTO bills VALUES (1, 12345);
            INSERT INTO shop_customers VALUES (1, '+919876543210', '2026-01-01');
        """)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database.as_posix()}")
    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "migrations"))
    command.stamp(config, "20261216_0007")
    command.upgrade(config, "head")
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT name, tax_bps, discount_bps FROM shops").fetchone() == ("Shop", 0, 0)
        assert connection.execute("SELECT total_paise, tax_paise, discount_paise FROM bills").fetchone() == (12345, 0, 0)
        assert connection.execute("SELECT phone, previous_phones FROM shop_customers").fetchone() == ("+919876543210", "[]")
        columns = {row[1]: row for row in connection.execute("PRAGMA table_info(shop_customers)")}
        assert columns["consent_at"][3] == 0
