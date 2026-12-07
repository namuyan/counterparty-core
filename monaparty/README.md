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
| `tools/sync_openapi_text.py` | `openapi.json` の説明文（各ルートの説明とパラメータの説明）を API の docstring に合わせる。例・スキーマ・応答は変えない（全体の再生成は regtest のノードが要る `genapidoc.py`）。`--check` あり。パッケージを入れた環境で動かす |
| `upstream/` | 置き換えた upstream のファイルの原本（v11.5.0） |

## 変えたもの

- 有効化高（上記）と、値の項目（`dispenser_close_delay`・`sweep_antispam_fee` などは最も古い値＝0）
- チェーンパラメータ（`lib/config.py`）: MONA / XMP、版数 0x32 / 0x37（testnet 0x6f / 0x75）、WIF、magic、`BLOCK_FIRST`（1,158,585 / 79,400）、burn の期間、unspendable、`MAX_EXPIRATION`（4 × 20,160 = 80,640）、Monacoin Core の RPC ポート、待ち受けポートの既定値（mainnet 5030〜5032・5130、testnet 15030〜15032・15130。v9 ノードの 4000 番台と重ならない）、dust（54,600 / 78,000）
- アドレスの符号化: Rust（`counterparty-rs/src/monacoin.rs`）と Python（`lib/utils/monacoin.py`。python-bitcoinlib と bitcoin-utils の値を差し替える）。HRP は mona / tmona / rmona
- ZMQ: Monacoin Core v0.20.4 に `pubsequence` が無いので、無ければ mempool を追わずに起動する（`lib/parser/follow.py`）
- チェックポイント、`mainnet_burns.csv`（Monaparty の 1,782 件）、`rps_events.json`（空）
- 外部への接続を止めた: telemetry、リモートの版の確認、bootstrap、Electrs の既定 URL
- `assets` の初期行（asset_id 0 / 1）を MONA / XMP に（`lib/ledger/migrations/0001.initial_migration.sql`）。SQL に直書きの `'BTC'`／`'XCP'`（supplies、API のビュー、compact_hash_schema）も同様
- 資産フラグ（XMPIP-0003〜0006・0020）: 発行の形式を `>QQB?If`／`>QQBB` にして flags を展開（形式 1 の `>QQ?` は v9 と同じく bool）。有効化前の非 listed・非 reassignable・NFT は無効、再発行でフラグは変えられない、NFT と assetgroups、手数料（NFT、`fee_revision_2021_1q` の 100 倍）、存在しない資産の譲渡・発行と譲渡の同時指定は無効（v9 と同じ）。注文（delisted・non-reassignable）、send1・enhanced send・mpma（non-reassignable）、dispenser（`is_vendable`）、sweep（フラグの引き継ぎ）。DB は `0012.monaparty_asset_flags.sql`（issuances の 4 列、assets.asset_group、assetgroups）。`assets` には有効な発行だけを入れる（v9 と同じ）。テストは `monaparty/tests/`

- dispenser の validate を常に行う（`dispenser_parsing_validation` を 0。v9 は parse で常に validate。凍結のままだと mainchainrate が MAX_INT を超える dispenser〔mainnet 2,448,833〕で DB への書き込みが失敗して停止する）
- dispenser のメッセージは v9 の形だけ（Monaparty 独自の門 `dispenser_extended_formats`、凍結）: ちょうど 33 バイト（末尾に action・oracle のアドレスがあれば unpack できない）、状態は 0・10 だけ（1〔空アドレスに開く〕・11 などは無効）、有効化前の compose は拒否、compose の `open_address`・`oracle_address` は拒否。v11 のままだと、末尾に 21 バイトを足した開設で oracle 付きの dispenser ができ（`is_dispensable` が oracle の価格を引いて停止しうる）、末尾付きの閉鎖も有効になっていた。テストは `monaparty/tests/test_dispenser_v9.py`
- upstream が無条件で変えた形を v9 に戻す（Monaparty 独自の門、どれも凍結。テストは `monaparty/tests/test_v9_formats.py`）: destroy はちょうど 24 バイト（`>QQ8s`、`destroy_variable_tag`。compose の tag は 8 バイトまでの 16 進）、mpma の文字列メモが UTF-8 でなくても mpma は有効（`mpma_memo_utf8_required`）、最初の入力の SIGHASH フラグを検査しない（`sighash_flag_check`。dispense の支払いも）。P2SH 符号化（`p2sh_encoding`）は v9 と同じく無効なので、v9 の「入力ごとの source の不一致」の検査は戻していない
- dispense の候補にする出力: segwit・マルチシグの出力は `p2sh_dispensers_support`（= v9 の `hotfix_dispensers_with_non_p2pkh`）から（Rust の `parse_vout`。testnet 968,157）
- dispense の順序（同じアドレスの dispenser は作成順。`messages/dispense.py`）、Python の `"BTC"`／`"XCP"` の直書き（sweep の手数料、BTC の売り注文の期限切れ、API）
- 表示の名前: API の説明文（compose の docstring＝`/v2/routes`・`openapi.json`）、ログ、upstream で増えた検査のメッセージ（dividend・dispense・fairmint・pool）を MONA / XMP に。burn の説明は Monaparty の期間（1,166,000〜1,179,440）。アドレスの検査のエラーは「valid Monacoin address」。v9 も同じ文言だったもの（`cannot send bitcoins`、`Cannot debit bitcoins.`）は残す。`--backend-cookie-file` の既定は `~/.monacoin/.cookie`、`server.conf` の初回生成は `monacoin.conf` の最上位と `[main]` だけを読む（`[test]`・`[regtest]` の値を拾わない）。ルートのパス（`/v2/bitcoin/...`）は互換のため変えない。テストは `monaparty/tests/test_asset_names.py`
- API v2: `assets_info` に listed・reassignable・vendable・fungible・asset_group（State DB マイグレーション 0017）、`/v2/assetgroups` 系のルート。発行の compose は v9 の形式でフラグと NFT（`fungible=false`）を指定できる。凍結機能（fairminter・fairmint・attach・detach・move・pool）と taproot エンコードの compose は拒否、dispense はデータなしの支払い。**bet は台帳では v9 と同じく有効だが、mainnet では compose を拒否**（`api/composer.py` の `MONAPARTY_MAINNET_DISABLED_MESSAGES`。テストネットでは作れる）

## 本番リリースの前に整理するコード

開発中は DB を変えるたびにマイグレーションを足して、既存の DB を作り直さずに済むようにしている。本番リリースの前に、次をまとめて初期のスキーマに入れ（または一つにまとめ）、ここから消す。

- Ledger DB: `lib/ledger/migrations/0012.monaparty_asset_flags.sql`
- State DB: `lib/api/migrations/0017.add_monaparty_asset_columns.py`、`api/dbbuilder.py` の `MIGRATIONS_AFTER_ROLLBACK` の 0017、`api/statetables.py` の `has_monaparty_asset_columns()` による分岐（列が無い間は埋めない）
- 以後に足すマイグレーションも同じ扱い（ここに追記する）

## まだのもの（主なもの）

- counterblock からの移行（不要な API の廃止、集計の API の扱い、移行マニュアル）。UTXO の取得元（Electrs 相当）
- upstream のテスト一式は Bitcoin のデータを前提にしており、そのままでは通らない（Monaparty 用に作り直す）
- `openapi.json` の再生成（説明文は `tools/sync_openapi_text.py` で合わせたが、例は upstream の Bitcoin の regtest のまま。`/v2/assetgroups` 系の 4 ルートは未掲載）。Monacoin Core の regtest で `genapidoc.py` を動かす
