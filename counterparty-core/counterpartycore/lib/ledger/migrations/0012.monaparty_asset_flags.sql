-- Monaparty asset flags (XMPIP-0003/0004/0005/0006/0020) and asset groups.
-- Columns are appended so that upstream migrations stay untouched.
-- The flag columns are NULL only for issuances that could not be unpacked
-- (same as Monaparty v9).
ALTER TABLE issuances ADD COLUMN listed BOOL;
ALTER TABLE issuances ADD COLUMN reassignable BOOL;
ALTER TABLE issuances ADD COLUMN vendable BOOL;
ALTER TABLE issuances ADD COLUMN fungible BOOL;

-- Non-fungible assets: the group name lives in ``asset_group`` instead of
-- ``asset_longname``.
ALTER TABLE assets ADD COLUMN asset_group TEXT;
CREATE INDEX IF NOT EXISTS assets_asset_group_idx ON assets (asset_group);

CREATE TABLE IF NOT EXISTS assetgroups(
    tx_index INTEGER,
    tx_hash TEXT,
    msg_index INTEGER DEFAULT 0,
    block_index INTEGER,
    asset_group TEXT,
    owner TEXT,
    status TEXT,
    PRIMARY KEY (tx_index, msg_index),
    UNIQUE (tx_hash, msg_index));
CREATE INDEX IF NOT EXISTS assetgroups_block_index_idx ON assetgroups (block_index);
CREATE INDEX IF NOT EXISTS assetgroups_asset_group_status_idx ON assetgroups (asset_group, status);
