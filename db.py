"""
Database layer — PostgreSQL via psycopg2.
All functions silently no-op if DATABASE_URL is not set, so local dev without DB still works.
"""
import json
import os
from typing import Optional

# Load .env if present (local dev) — use explicit path so it works regardless of CWD
try:
    from dotenv import load_dotenv
    from pathlib import Path
    load_dotenv(Path(__file__).parent / ".env")
except ImportError:
    pass

_conn = None


def _get_conn():
    """Return a live psycopg2 connection, or None if DATABASE_URL is unset / unavailable."""
    global _conn
    url = os.environ.get("DATABASE_URL")
    if not url:
        return None
    # Re-use existing connection; reconnect if it dropped
    if _conn is not None:
        try:
            with _conn.cursor() as cur:
                cur.execute("SELECT 1")
            return _conn
        except Exception:
            _conn = None
    try:
        import psycopg2
        _conn = psycopg2.connect(url)
        _conn.autocommit = True
        _ensure_schema(_conn)
        return _conn
    except Exception as e:
        print(f"[db] connect failed: {e}")
        return None


def _ensure_schema(conn):
    with conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS seasons (
                year INTEGER PRIMARY KEY,
                data JSONB NOT NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS teams (
                year INTEGER PRIMARY KEY,
                data JSONB NOT NULL,
                updated_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS fixtures (
                year    INTEGER NOT NULL,
                division TEXT   NOT NULL,
                rows    JSONB  NOT NULL,
                updated_at TIMESTAMPTZ DEFAULT NOW(),
                PRIMARY KEY (year, division)
            )
        """)


# ---------------------------------------------------------------------------
# Seasons
# ---------------------------------------------------------------------------

def get_season(year: int) -> Optional[dict]:
    conn = _get_conn()
    if not conn:
        return None
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT data FROM seasons WHERE year = %s", (year,))
            row = cur.fetchone()
            return row[0] if row else None
    except Exception as e:
        print(f"[db] get_season error: {e}")
        return None


def upsert_season(year: int, data: dict):
    conn = _get_conn()
    if not conn:
        return
    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO seasons (year, data) VALUES (%s, %s)
                ON CONFLICT (year) DO UPDATE SET data = EXCLUDED.data
            """, (year, json.dumps(data)))
    except Exception as e:
        print(f"[db] upsert_season error: {e}")


def set_solving(year: int, is_solving: bool):
    """Persist solving flag so all API instances can see it."""
    conn = _get_conn()
    if not conn:
        return
    try:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE seasons
                SET data = jsonb_set(COALESCE(data, '{}'), '{solving}', %s::jsonb)
                WHERE year = %s
            """, (json.dumps(is_solving), year))
    except Exception as e:
        print(f"[db] set_solving error: {e}")


def list_seasons() -> Optional[list]:
    conn = _get_conn()
    if not conn:
        return None
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT data FROM seasons ORDER BY year DESC")
            return [row[0] for row in cur.fetchall()]
    except Exception as e:
        print(f"[db] list_seasons error: {e}")
        return None


# ---------------------------------------------------------------------------
# Teams
# ---------------------------------------------------------------------------

def get_teams(year: int) -> Optional[list]:
    conn = _get_conn()
    if not conn:
        return None
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT data FROM teams WHERE year = %s", (year,))
            row = cur.fetchone()
            return row[0] if row else None
    except Exception as e:
        print(f"[db] get_teams error: {e}")
        return None


def upsert_teams(year: int, teams: list):
    conn = _get_conn()
    if not conn:
        return
    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO teams (year, data, updated_at) VALUES (%s, %s, NOW())
                ON CONFLICT (year) DO UPDATE SET data = EXCLUDED.data, updated_at = NOW()
            """, (year, json.dumps(teams)))
    except Exception as e:
        print(f"[db] upsert_teams error: {e}")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def get_fixtures(year: int) -> Optional[list]:
    """Return all fixture rows for the year merged across all divisions, ordered by division."""
    conn = _get_conn()
    if not conn:
        return None
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT rows FROM fixtures WHERE year = %s ORDER BY division",
                (year,)
            )
            results = cur.fetchall()
            if not results:
                return None
            all_rows = []
            for (div_rows,) in results:
                all_rows.extend(div_rows)
            return all_rows
    except Exception as e:
        print(f"[db] get_fixtures error: {e}")
        return None


def get_fixtures_updated_at(year: int) -> Optional[str]:
    """Return the latest updated_at across all divisions as ISO string."""
    conn = _get_conn()
    if not conn:
        return None
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT MAX(updated_at) FROM fixtures WHERE year = %s", (year,))
            row = cur.fetchone()
            if row and row[0]:
                return row[0].strftime("%Y-%m-%dT%H:%M:%SZ")
            return None
    except Exception as e:
        print(f"[db] get_fixtures_updated_at error: {e}")
        return None


def upsert_fixtures(year: int, rows: list):
    """Upsert fixture rows into the DB, grouped by division."""
    conn = _get_conn()
    if not conn:
        return
    by_div: dict = {}
    for r in rows:
        div = r.get("Division", "")
        by_div.setdefault(div, []).append(r)
    try:
        with conn.cursor() as cur:
            for div, div_rows in by_div.items():
                cur.execute("""
                    INSERT INTO fixtures (year, division, rows, updated_at) VALUES (%s, %s, %s, NOW())
                    ON CONFLICT (year, division) DO UPDATE SET rows = EXCLUDED.rows, updated_at = NOW()
                """, (year, div, json.dumps(div_rows)))
    except Exception as e:
        print(f"[db] upsert_fixtures error: {e}")
