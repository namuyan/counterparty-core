#
# file: counterpartycore/lib/api/migrations/0017.add_monaparty_asset_columns.py
#
# Monaparty: asset flags (listed, reassignable, vendable, fungible) and the NFT
# group of each asset in ``assets_info``.
import logging
import time

from counterpartycore.lib import config
from counterpartycore.lib.api.statetables import (
    MONAPARTY_ASSETS_INFO_COLUMNS,
    has_monaparty_asset_columns,
    populate_monaparty_asset_columns,
)
from yoyo import step

logger = logging.getLogger(config.LOGGER_NAME)

__depends__ = {"0016.add_rollback_block_index_indexes"}

COLUMN_TYPES = {
    "listed": "BOOL",
    "reassignable": "BOOL",
    "vendable": "BOOL",
    "fungible": "BOOL",
    "asset_group": "TEXT",
}


def _table_exists(db):
    rows = db.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'assets_info'"
    ).fetchall()
    return len(rows) > 0


def apply(db):
    start_time = time.time()
    attached = (
        len(
            db.execute(
                "SELECT name FROM pragma_database_list WHERE name = ?", ("ledger_db",)
            ).fetchall()
        )
        > 0
    )
    if not attached:
        db.execute("ATTACH DATABASE ? AS ledger_db", (config.DATABASE,))

    if not has_monaparty_asset_columns(db):
        for column in MONAPARTY_ASSETS_INFO_COLUMNS:
            db.execute(f"ALTER TABLE assets_info ADD COLUMN {column} {COLUMN_TYPES[column]}")  # noqa: S608  # nosec B608
    db.execute(
        "CREATE INDEX IF NOT EXISTS assets_info_asset_group_idx ON assets_info (asset_group)"
    )
    populate_monaparty_asset_columns(db)
    logger.debug(
        "Added the Monaparty columns to `assets_info` in %.2f seconds", time.time() - start_time
    )


def rollback(db):
    # Tolerant: on a rebuild the table may already have been dropped (0004).
    if not _table_exists(db):
        return
    db.execute("DROP INDEX IF EXISTS assets_info_asset_group_idx")
    if has_monaparty_asset_columns(db):
        for column in reversed(MONAPARTY_ASSETS_INFO_COLUMNS):
            db.execute(f"ALTER TABLE assets_info DROP COLUMN {column}")  # noqa: S608  # nosec B608


if not __name__.startswith("apsw_"):
    steps = [step(apply, rollback)]
