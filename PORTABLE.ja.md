# 3つのCLIで公式の機能を使う

公式と同じ配布範囲のビルドは `bash scripts/build.sh` で作る。
カレンダー、定期手順、MCPサーバー、開始時の手引きを含める場合は
`bash scripts/build.sh --portable` を使う。出力は次の2種類。
どちらも利用者設定を書き換えない。両方を同じホストに重複登録しない。

- `dist-portable/agent-skills/skills` は共通スキルの配置元。以下の ROOT はその下の `obsidian-core`。
- `dist-portable/gemini-cli` は Gemini 専用。ROOT はその下の `.gemini`。

共通スキルは skills の直下にあるディレクトリ群を ~/.agents/skills/ に配置する。
Gemini 専用版は .gemini と GEMINI.md を Vault ルートに置く。
既存の設定を管理ツールで配布している場合は、管理元から配置する。
新旧のパスを混在させず、以前の配布先を復元用に保持する。Claude Code の
プラグインを使う場合は同じ役割のフックを二重登録しない。
本体の標準手順は `references/operating-manual.md` を参照する。
カレンダーは Google Calendar 連携が必要。接続がない場合は停止する。
日程作成・変更は利用者の確認後にだけ行う。

## フック

以下はリポジトリのルートから配布内容を確認する例。Python 3.10 以上を使う。
保存と自動参照の設定、モデル送信、停止は IDLE-SAVE.ja.md に従う。
追加フックは Vault 内で手引きをモデルに渡す。Gemini では検索時の案内と
書き込み時の検証も行う。検証には bash と jq が必要。
出力を確認して既存の配列にマージする。設定全体を上書きしない。

```sh
ROOT="$PWD/dist-portable/agent-skills/skills/obsidian-core"
python3 "$ROOT/hooks/portable_events.py" --agent codex --print-hooks
python3 "$ROOT/hooks/portable_events.py" --agent gemini --print-hooks
```

Codex の検索・書き込み検査には同梱の setup_codex_hooks.py を使う。
圧縮時は Claude 専用 PostCompact と共通の圧縮前保存のいずれかを選ぶ。
停止は追加したエントリーだけを管理元から外してCLIを再起動する。
MCP は別途 `integrations/obsidian-mcp-server/README.md` を参照する。

## 定期実行

`OBSIDIAN_VAULT_PATH` を対象Vaultの絶対パスにする。初期状態では何も予約しない。
モデルは自動保存と同じ設定を使う。Claude は未指定なら sonnet、
Codex・Gemini は未指定なら各 CLI の設定。明示的な default は各 CLI に任せる。
ログインシェルだけの環境変数は launchd には渡らない。
登録する場合は共通設定ファイルでモデルを指定する。
Codex ではファイルの閲覧と検索に限って ls、cat、rg、sed -n、編集には apply_patch を使うよう指示する。
workspace-write で動作する。閲覧範囲やコマンドの制限はモデルへの指示であり、OS による読取制限ではない。
`morning` は毎日8時、`nightly` は毎日22時、`weekly` は金曜18時、
`health-check` は日曜21時。夜間処理では矛盾を保留し、解決は対話時に行う。

```sh
python3 "$ROOT/scripts/maintenance.py" nightly
python3 "$ROOT/scripts/maintenance.py" nightly --agent codex --plist | plutil -lint -
```

1行目は公式の指示、2行目は macOS 用 plist の構文検査結果だけを出力する。
実行すると選択したCLIのモデルにVaultの情報が渡り、利用枠を消費し、
ノートの編集が可能になる。保存先と権限を確認し、最初はテスト用Vaultを使う。
対象のCLIは認証済みで PATH から起動可能であること。実行先は
`--agent codex`、`--agent gemini`、`--agent claude` のいずれか1つに限定する。
保護タグ設定時と別の保存中は停止する。コマンドの終了成功だけでは
ノートの内容が正しいことを保証しない。実際の更新と操作ログを確認する。

手動実行はプレビューに `--agent codex --run` を付ける。自動化するときは
`--plist` の出力を管理元で1手順につき1件の LaunchAgent として管理する。
パスに一時ディレクトリや古い配布先が残っていないか確認する。
既存のタイマーと並行登録しない。実行を止める場合は対象のジョブだけを
登録解除する。失敗時はCLI認証、PATH、保護設定、保存中のジョブを確認し、
二重更新がないかを確認してから再試行する。
