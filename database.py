"""Centralized database persistence layer for Pizza Mahal.

Supports:
- Centralized PostgreSQL (`DATABASE_URL` = postgres:// or postgresql://, e.g. Neon, Supabase, Render, Railway)
  for multi-city, multi-instance cloud deployments.
- Local SQLite WAL (`backend/data/pizza_mahal.db`) fallback when `DATABASE_URL` is unset.

Stores menu snapshots, branch config, orders, and dynamic brand logo assets so everything
survives restarts and stays consistent across all client devices.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from schemas import BranchConfig, MenuCategory, MenuItem, MenuSnapshot, PriceOption, ThemeTokens

def _resolve_sqlite_path() -> Path:
    if os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME"):
        return Path("/tmp/pizza-mahal/pizza_mahal.db")
    local_dir = Path(__file__).resolve().parent / "data"
    try:
        local_dir.mkdir(parents=True, exist_ok=True)
        probe = local_dir / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return local_dir / "pizza_mahal.db"
    except OSError:
        return Path("/tmp/pizza-mahal/pizza_mahal.db")


DB_PATH = _resolve_sqlite_path()
_DB_INITIALIZED = False


def get_database_url() -> str:
    return os.getenv("DATABASE_URL", "").strip()


def is_postgres_enabled() -> bool:
    url = get_database_url().lower()
    return url.startswith("postgres://") or url.startswith("postgresql://")


def _connect_sqlite() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def _connect_postgres() -> Any:
    import psycopg  # type: ignore
    from psycopg.rows import dict_row  # type: ignore

    url = get_database_url()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    return psycopg.connect(url, row_factory=dict_row, autocommit=False, connect_timeout=5)


def _sqlite_schema() -> str:
    return """
    CREATE TABLE IF NOT EXISTS snapshot_meta (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        version INTEGER NOT NULL,
        updated_at TEXT NOT NULL,
        source_pdf TEXT NOT NULL,
        source_logo TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS branch_config (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        brand_name TEXT NOT NULL,
        tagline TEXT NOT NULL,
        address TEXT NOT NULL,
        primary_phone TEXT NOT NULL,
        primary_whatsapp TEXT NOT NULL,
        secondary_phone TEXT NOT NULL,
        secondary_whatsapp TEXT NOT NULL,
        social_facebook TEXT NOT NULL,
        currency TEXT NOT NULL,
        logo_path TEXT NOT NULL,
        header_logo_path TEXT NOT NULL,
        theme_json TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS categories (
        id TEXT PRIMARY KEY,
        sort_order INTEGER NOT NULL,
        title TEXT NOT NULL,
        subtitle TEXT NOT NULL,
        icon TEXT NOT NULL,
        is_highlighted INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS menu_items (
        id TEXT PRIMARY KEY,
        sort_order INTEGER NOT NULL,
        name TEXT NOT NULL,
        category_id TEXT NOT NULL,
        sub_category TEXT NOT NULL,
        description TEXT NOT NULL,
        image TEXT NOT NULL,
        flavors_json TEXT NOT NULL,
        prices_json TEXT NOT NULL,
        badge TEXT,
        is_deal INTEGER NOT NULL DEFAULT 0,
        deal_includes_json TEXT NOT NULL,
        deal_pizza_count INTEGER NOT NULL DEFAULT 0,
        deal_pizza_size TEXT
    );
    CREATE TABLE IF NOT EXISTS orders (
        order_ref TEXT PRIMARY KEY,
        created_at TEXT NOT NULL,
        total_amount INTEGER NOT NULL,
        order_json TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS brand_assets (
        asset_name TEXT PRIMARY KEY,
        content_type TEXT NOT NULL,
        data BLOB NOT NULL,
        updated_at TEXT NOT NULL
    );
    """


def _postgres_schema() -> list[str]:
    return [
        """
        CREATE TABLE IF NOT EXISTS snapshot_meta (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            version INTEGER NOT NULL,
            updated_at TEXT NOT NULL,
            source_pdf TEXT NOT NULL,
            source_logo TEXT NOT NULL
        );
        """,
        """
        CREATE TABLE IF NOT EXISTS branch_config (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            brand_name TEXT NOT NULL,
            tagline TEXT NOT NULL,
            address TEXT NOT NULL,
            primary_phone TEXT NOT NULL,
            primary_whatsapp TEXT NOT NULL,
            secondary_phone TEXT NOT NULL,
            secondary_whatsapp TEXT NOT NULL,
            social_facebook TEXT NOT NULL,
            currency TEXT NOT NULL,
            logo_path TEXT NOT NULL,
            header_logo_path TEXT NOT NULL,
            theme_json TEXT NOT NULL
        );
        """,
        """
        CREATE TABLE IF NOT EXISTS categories (
            id TEXT PRIMARY KEY,
            sort_order INTEGER NOT NULL,
            title TEXT NOT NULL,
            subtitle TEXT NOT NULL,
            icon TEXT NOT NULL,
            is_highlighted BOOLEAN NOT NULL DEFAULT FALSE
        );
        """,
        """
        CREATE TABLE IF NOT EXISTS menu_items (
            id TEXT PRIMARY KEY,
            sort_order INTEGER NOT NULL,
            name TEXT NOT NULL,
            category_id TEXT NOT NULL,
            sub_category TEXT NOT NULL,
            description TEXT NOT NULL,
            image TEXT NOT NULL,
            flavors_json TEXT NOT NULL,
            prices_json TEXT NOT NULL,
            badge TEXT,
            is_deal BOOLEAN NOT NULL DEFAULT FALSE,
            deal_includes_json TEXT NOT NULL,
            deal_pizza_count INTEGER NOT NULL DEFAULT 0,
            deal_pizza_size TEXT
        );
        """,
        """
        CREATE TABLE IF NOT EXISTS orders (
            order_ref TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            total_amount INTEGER NOT NULL,
            order_json TEXT NOT NULL
        );
        """,
        """
        CREATE TABLE IF NOT EXISTS brand_assets (
            asset_name TEXT PRIMARY KEY,
            content_type TEXT NOT NULL,
            data BYTEA NOT NULL,
            updated_at TEXT NOT NULL
        );
        """,
    ]


def init_db() -> None:
    global _DB_INITIALIZED
    if _DB_INITIALIZED:
        return
    if is_postgres_enabled():
        with _connect_postgres() as conn:
            with conn.cursor() as cur:
                for stmt in _postgres_schema():
                    cur.execute(stmt)
            conn.commit()
        _DB_INITIALIZED = True
        return

    with _connect_sqlite() as conn:
        conn.executescript(_sqlite_schema())
    _DB_INITIALIZED = True


def has_db_snapshot() -> bool:
    init_db()
    if is_postgres_enabled():
        with _connect_postgres() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS cnt FROM snapshot_meta WHERE id = 1")
                row = cur.fetchone()
                return bool(row and row["cnt"] > 0)

    with _connect_sqlite() as conn:
        row = conn.execute("SELECT COUNT(*) AS cnt FROM snapshot_meta WHERE id = 1").fetchone()
        return bool(row and row["cnt"] > 0)


def save_snapshot_to_db(snapshot: MenuSnapshot) -> None:
    init_db()
    br = snapshot.branch

    if is_postgres_enabled():
        with _connect_postgres() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO snapshot_meta (id, version, updated_at, source_pdf, source_logo)
                    VALUES (1, %s, %s, %s, %s)
                    ON CONFLICT (id) DO UPDATE SET
                        version = EXCLUDED.version,
                        updated_at = EXCLUDED.updated_at,
                        source_pdf = EXCLUDED.source_pdf,
                        source_logo = EXCLUDED.source_logo
                    """,
                    (snapshot.version, snapshot.updatedAt, snapshot.sourcePdf, snapshot.sourceLogo),
                )
                cur.execute(
                    """
                    INSERT INTO branch_config (
                        id, brand_name, tagline, address, primary_phone, primary_whatsapp,
                        secondary_phone, secondary_whatsapp, social_facebook, currency,
                        logo_path, header_logo_path, theme_json
                    )
                    VALUES (1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO UPDATE SET
                        brand_name = EXCLUDED.brand_name,
                        tagline = EXCLUDED.tagline,
                        address = EXCLUDED.address,
                        primary_phone = EXCLUDED.primary_phone,
                        primary_whatsapp = EXCLUDED.primary_whatsapp,
                        secondary_phone = EXCLUDED.secondary_phone,
                        secondary_whatsapp = EXCLUDED.secondary_whatsapp,
                        social_facebook = EXCLUDED.social_facebook,
                        currency = EXCLUDED.currency,
                        logo_path = EXCLUDED.logo_path,
                        header_logo_path = EXCLUDED.header_logo_path,
                        theme_json = EXCLUDED.theme_json
                    """,
                    (
                        br.brandName,
                        br.tagline,
                        br.address,
                        br.primaryPhone,
                        br.primaryWhatsApp,
                        br.secondaryPhone,
                        br.secondaryWhatsApp,
                        br.socialFacebook,
                        br.currency,
                        br.logoPath,
                        br.headerLogoPath,
                        br.theme.model_dump_json(),
                    ),
                )
                cur.execute("DELETE FROM categories")
                for idx, cat in enumerate(snapshot.categories):
                    cur.execute(
                        """
                        INSERT INTO categories (id, sort_order, title, subtitle, icon, is_highlighted)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        """,
                        (cat.id, idx, cat.title, cat.subtitle, cat.icon, bool(cat.isHighlighted)),
                    )
                cur.execute("DELETE FROM menu_items")
                for idx, item in enumerate(snapshot.items):
                    cur.execute(
                        """
                        INSERT INTO menu_items (
                            id, sort_order, name, category_id, sub_category, description, image,
                            flavors_json, prices_json, badge, is_deal, deal_includes_json,
                            deal_pizza_count, deal_pizza_size
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            item.id,
                            idx,
                            item.name,
                            item.categoryId,
                            item.subCategory,
                            item.description,
                            item.image,
                            json.dumps(item.flavors),
                            json.dumps([p.model_dump() for p in item.prices]),
                            item.badge,
                            bool(item.isDeal),
                            json.dumps(item.dealIncludes),
                            item.dealPizzaCount,
                            item.dealPizzaSize,
                        ),
                    )
            conn.commit()
        return

    with _connect_sqlite() as conn:
        conn.execute("BEGIN IMMEDIATE;")
        try:
            conn.execute(
                """
                INSERT INTO snapshot_meta (id, version, updated_at, source_pdf, source_logo)
                VALUES (1, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    version = excluded.version,
                    updated_at = excluded.updated_at,
                    source_pdf = excluded.source_pdf,
                    source_logo = excluded.source_logo
                """,
                (snapshot.version, snapshot.updatedAt, snapshot.sourcePdf, snapshot.sourceLogo),
            )
            conn.execute(
                """
                INSERT INTO branch_config (
                    id, brand_name, tagline, address, primary_phone, primary_whatsapp,
                    secondary_phone, secondary_whatsapp, social_facebook, currency,
                    logo_path, header_logo_path, theme_json
                )
                VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    brand_name = excluded.brand_name,
                    tagline = excluded.tagline,
                    address = excluded.address,
                    primary_phone = excluded.primary_phone,
                    primary_whatsapp = excluded.primary_whatsapp,
                    secondary_phone = excluded.secondary_phone,
                    secondary_whatsapp = excluded.secondary_whatsapp,
                    social_facebook = excluded.social_facebook,
                    currency = excluded.currency,
                    logo_path = excluded.logo_path,
                    header_logo_path = excluded.header_logo_path,
                    theme_json = excluded.theme_json
                """,
                (
                    br.brandName,
                    br.tagline,
                    br.address,
                    br.primaryPhone,
                    br.primaryWhatsApp,
                    br.secondaryPhone,
                    br.secondaryWhatsApp,
                    br.socialFacebook,
                    br.currency,
                    br.logoPath,
                    br.headerLogoPath,
                    br.theme.model_dump_json(),
                ),
            )
            conn.execute("DELETE FROM categories;")
            for idx, cat in enumerate(snapshot.categories):
                conn.execute(
                    """
                    INSERT INTO categories (id, sort_order, title, subtitle, icon, is_highlighted)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (cat.id, idx, cat.title, cat.subtitle, cat.icon, int(cat.isHighlighted)),
                )
            conn.execute("DELETE FROM menu_items;")
            for idx, item in enumerate(snapshot.items):
                conn.execute(
                    """
                    INSERT INTO menu_items (
                        id, sort_order, name, category_id, sub_category, description, image,
                        flavors_json, prices_json, badge, is_deal, deal_includes_json,
                        deal_pizza_count, deal_pizza_size
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item.id,
                        idx,
                        item.name,
                        item.categoryId,
                        item.subCategory,
                        item.description,
                        item.image,
                        json.dumps(item.flavors),
                        json.dumps([p.model_dump() for p in item.prices]),
                        item.badge,
                        int(item.isDeal),
                        json.dumps(item.dealIncludes),
                        item.dealPizzaCount,
                        item.dealPizzaSize,
                    ),
                )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise


def _rows_to_snapshot(meta: Any, br_row: Any, cat_rows: list[Any], item_rows: list[Any]) -> MenuSnapshot:
    branch = BranchConfig(
        brandName=br_row["brand_name"],
        tagline=br_row["tagline"],
        address=br_row["address"],
        primaryPhone=br_row["primary_phone"],
        primaryWhatsApp=br_row["primary_whatsapp"],
        secondaryPhone=br_row["secondary_phone"],
        secondaryWhatsApp=br_row["secondary_whatsapp"],
        socialFacebook=br_row["social_facebook"],
        currency=br_row["currency"],
        logoPath=br_row["logo_path"],
        headerLogoPath=br_row["header_logo_path"],
        theme=ThemeTokens.model_validate_json(br_row["theme_json"]),
    )
    categories = [
        MenuCategory(
            id=r["id"],
            title=r["title"],
            subtitle=r["subtitle"],
            icon=r["icon"],
            isHighlighted=bool(r["is_highlighted"]),
        )
        for r in cat_rows
    ]
    items = [
        MenuItem(
            id=r["id"],
            name=r["name"],
            categoryId=r["category_id"],
            subCategory=r["sub_category"],
            description=r["description"],
            image=r["image"],
            flavors=json.loads(r["flavors_json"]),
            prices=[PriceOption.model_validate(p) for p in json.loads(r["prices_json"])],
            badge=r["badge"],
            isDeal=bool(r["is_deal"]),
            dealIncludes=json.loads(r["deal_includes_json"]),
            dealPizzaCount=int(r["deal_pizza_count"]),
            dealPizzaSize=r["deal_pizza_size"],
        )
        for r in item_rows
    ]
    return MenuSnapshot(
        version=int(meta["version"]),
        updatedAt=meta["updated_at"],
        sourcePdf=meta["source_pdf"],
        sourceLogo=meta["source_logo"],
        branch=branch,
        categories=categories,
        items=items,
    )


def load_snapshot_from_db() -> MenuSnapshot | None:
    init_db()
    if is_postgres_enabled():
        with _connect_postgres() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM snapshot_meta WHERE id = 1")
                meta = cur.fetchone()
                cur.execute("SELECT * FROM branch_config WHERE id = 1")
                br_row = cur.fetchone()
                if not meta or not br_row:
                    return None
                cur.execute("SELECT * FROM categories ORDER BY sort_order ASC")
                cat_rows = cur.fetchall()
                cur.execute("SELECT * FROM menu_items ORDER BY sort_order ASC")
                item_rows = cur.fetchall()
                return _rows_to_snapshot(meta, br_row, cat_rows, item_rows)

    with _connect_sqlite() as conn:
        meta = conn.execute("SELECT * FROM snapshot_meta WHERE id = 1").fetchone()
        br_row = conn.execute("SELECT * FROM branch_config WHERE id = 1").fetchone()
        if not meta or not br_row:
            return None
        cat_rows = conn.execute("SELECT * FROM categories ORDER BY sort_order ASC").fetchall()
        item_rows = conn.execute("SELECT * FROM menu_items ORDER BY sort_order ASC").fetchall()
        return _rows_to_snapshot(meta, br_row, cat_rows, item_rows)


def save_brand_asset(asset_name: str, data: bytes, content_type: str, updated_at: str) -> None:
    init_db()
    if is_postgres_enabled():
        with _connect_postgres() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO brand_assets (asset_name, content_type, data, updated_at)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (asset_name) DO UPDATE SET
                        content_type = EXCLUDED.content_type,
                        data = EXCLUDED.data,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (asset_name, content_type, data, updated_at),
                )
            conn.commit()
        return

    with _connect_sqlite() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO brand_assets (asset_name, content_type, data, updated_at)
            VALUES (?, ?, ?, ?)
            """,
            (asset_name, content_type, data, updated_at),
        )


def load_brand_asset(asset_name: str) -> tuple[bytes, str] | None:
    init_db()
    if is_postgres_enabled():
        with _connect_postgres() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT data, content_type FROM brand_assets WHERE asset_name = %s",
                    (asset_name,),
                )
                row = cur.fetchone()
                if not row:
                    return None
                return bytes(row["data"]), str(row["content_type"])

    with _connect_sqlite() as conn:
        row = conn.execute(
            "SELECT data, content_type FROM brand_assets WHERE asset_name = ?",
            (asset_name,),
        ).fetchone()
        if not row:
            return None
        return bytes(row["data"]), str(row["content_type"])


def save_order_to_db(order_ref: str, created_at: str, total_amount: int, record: dict) -> None:
    init_db()
    if is_postgres_enabled():
        with _connect_postgres() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO orders (order_ref, created_at, total_amount, order_json)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (order_ref) DO UPDATE SET
                        created_at = EXCLUDED.created_at,
                        total_amount = EXCLUDED.total_amount,
                        order_json = EXCLUDED.order_json
                    """,
                    (order_ref, created_at, total_amount, json.dumps(record)),
                )
            conn.commit()
        return

    with _connect_sqlite() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO orders (order_ref, created_at, total_amount, order_json)
            VALUES (?, ?, ?, ?)
            """,
            (order_ref, created_at, total_amount, json.dumps(record)),
        )


def list_orders_from_db(limit: int = 30) -> list[dict]:
    init_db()
    if is_postgres_enabled():
        with _connect_postgres() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT order_json FROM orders ORDER BY created_at DESC LIMIT %s",
                    (limit,),
                )
                return [json.loads(r["order_json"]) for r in cur.fetchall()]

    with _connect_sqlite() as conn:
        rows = conn.execute(
            "SELECT order_json FROM orders ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [json.loads(r["order_json"]) for r in rows]
