# Monaparty 版 counterparty-core（ブランチ `monaparty-v11`）

`CounterpartyXCP/counterparty-core` v11.5.0（`8aab989`）を元に、Monaparty（Monacoin 上の Counterparty）として動かすための変更を載せるブランチ。

第 1 段階の目標は **現行 Monaparty（counterparty-lib v9 `monaparty-develop` `1da3a9d`）と全ブロックで同じ台帳になること**（ledger_hash / txlist_hash の一致）。upstream 由来の新機能は削除せず、有効化高を 99,999,999 にして凍結する。

## ネットワーク

| Monaparty | upstream の名前 | Monacoin |
|---|---|---|
| mainnet | `mainnet`（`block_index`） | mainnet |
| testnet | `testnet4`（`testnet4_block_index`） | testnet4（genesis `a2b106ce…`） |
| regtest | `regtest` | regtest |

`testnet3`・`signet` は使わない（値は testnet と同じにしてある）。

## このフォルダ

| パス | 内容 |
|---|---|
| `protocol_table.json` | 有効化高の正本（v9 の値、Monaparty 独自の項目、v9 と同じ挙動にする 4 項目）。ここに無い upstream の項目は、高さ 333,500 未満なら 0（v9 で直書きされていた古い挙動）、それ以外は凍結 |
| `tools/gen_protocol_changes.py` | `protocol_table.json` から `counterpartycore/protocol_changes.json` と Rust の `Heights`（`counterparty-rs/src/indexer/config.rs` の Mainnet・Testnet4）を作る。`--check` で生成物が最新か確かめる。`--summary` で全項目の分類を表示 |
| `checkpoints/{mainnet,testnet}.json` | v9 の台帳の ledger_hash / txlist_hash（mainnet 315 件、testnet 311 件）。合意ハッシュの版は mainnet 2・testnet 7 |
| `tools/gen_checkpoints.py` | 上から `lib/messages/data/checkpoints.py` の `CHECKPOINTS_MAINNET`・`CHECKPOINTS_TESTNET4` を作る（`--check` あり） |
| `upstream/` | 置き換えた upstream のファイルの原本（v11.5.0） |

## 変えたもの

- 有効化高（上記）と、値の項目（`dispenser_close_delay`・`sweep_antispam_fee` などは最も古い値＝0）
- チェーンパラメータ（`lib/config.py`）: MONA / XMP、版数 0x32 / 0x37（testnet 0x6f / 0x75）、WIF、magic、`BLOCK_FIRST`（1,158,585 / 79,400）、burn の期間、unspendable、`MAX_EXPIRATION`（4 × 20,160 = 80,640）、Monacoin Core の RPC ポート、dust（54,600 / 78,000）
- アドレスの符号化: Rust（`counterparty-rs/src/monacoin.rs`）と Python（`lib/utils/monacoin.py`。python-bitcoinlib と bitcoin-utils の値を差し替える）。HRP は mona / tmona / rmona
- ZMQ: Monacoin Core v0.20.4 に `pubsequence` が無いので、無ければ mempool を追わずに起動する（`lib/parser/follow.py`）
- チェックポイント、`mainnet_burns.csv`（Monaparty の 1,782 件）、`rps_events.json`（空）
- 外部への接続を止めた: telemetry、リモートの版の確認、bootstrap、Electrs の既定 URL
- `assets` の初期行（asset_id 0 / 1）を MONA / XMP に（`lib/ledger/migrations/0001.initial_migration.sql`）。SQL に直書きの `'BTC'`／`'XCP'`（supplies、API のビュー、compact_hash_schema）も同様
- 資産フラグ（XMPIP-0003〜0006・0020）: 発行の形式を `>QQB?If`／`>QQBB` にして flags を展開（形式 1 の `>QQ?` は v9 と同じく bool）。有効化前の非 listed・非 reassignable・NFT は無効、再発行でフラグは変えられない、NFT と assetgroups、手数料（NFT、`fee_revision_2021_1q` の 100 倍）、存在しない資産の譲渡・発行と譲渡の同時指定は無効（v9 と同じ）。注文（delisted・non-reassignable）、send1・enhanced send・mpma（non-reassignable）、dispenser（`is_vendable`）、sweep（フラグの引き継ぎ）。DB は `0012.monaparty_asset_flags.sql`（issuances の 4 列、assets.asset_group、assetgroups）。`assets` には有効な発行だけを入れる（v9 と同じ）。テストは `monaparty/tests/`

## まだのもの（主なもの）

- compose でフラグを指定できるようにする（今は常に既定値）。API（State DB の集計）にフラグと assetgroup を出す
- dispenser の v9 との差の見直し（v11 は状態 1 を受け付けるなど）
- Python 側の資産名の直書き（`"BTC"`／`"XCP"`）を `config.BTC`／`config.XCP` に
- 発行手数料の改定（`fee_revision_2021_1q`）と Monaparty だけの検証
- 凍結した upstream の項目のうち、無効の側の挙動が v9 と同じかの確認（v11 での再生で照合）
- upstream のテスト一式は Bitcoin のデータを前提にしており、そのままでは通らない（Monaparty 用に作り直す）
- regtest での起動確認、mainnet・testnet の全ブロック照合
