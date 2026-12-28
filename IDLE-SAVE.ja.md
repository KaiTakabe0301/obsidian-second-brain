# 作業した CLI で Idle Save を実行する

このフォークでは、Claude Code のほかに Codex CLI と Gemini CLI からも
同じ Idle Save を利用できます。Codex と Gemini CLI では Claude Code のインストールは不要です。
設定はユーザー単位です。ビルドしただけでは有効になりません。

| 作業した CLI | 返信後のイベント | 保存用の別プロセス |
| --- | --- | --- |
| Claude Code | Stop | 従来の Claude Code プラグインが起動する `claude -p` |
| Codex CLI | Stop | `codex exec` (ephemeral, workspace-write) |
| Gemini CLI | AfterAgent | `gemini -p` (sandbox, auto_edit) |

返信後に標準で 300 秒間更新がないと保存します。SessionEnd を受け取ると待ち時間を省きます。
強制終了やログがないセッションでは保存できない場合があります。
各 CLI でログイン済みのアカウントまたは設定済みの接続先を使います。
保存もモデルの利用量に加算されます。別の CLI への切り替えは行いません。

## 有効にする前に

会話の未保存分からユーザーとエージェントの発話を取り出し、既存の秘匿処理を行ってから
保存先の CLI に標準入力で渡します。秘密情報の完全な除去は保証できません。
モデルは Vault を読み書きします。Git の push 前の検査より先に会話を送信します。
利用が許可されたアカウント、作業内容、信頼できる Vault でのみ有効にしてください。
CLI 側の設定や有効なツールにも注意してください。
タグ単位の書き込み保護を指定している場合は、同じ保護を提供できない Codex と Gemini の保存を停止します。

## macOS での初期設定

1. 使用する CLI をインストールし、通常の対話ができることを確認します。
   [Codex のフック](https://developers.openai.com/codex/hooks/) または
   [Gemini CLI のフック](https://geminicli.com/docs/hooks/reference/) と、
   JSONL 形式の会話ログが必要です。既存の Vault のルートで `_CLAUDE.md` を確認します。
   このファイルは保存ルールを記した Markdown です。
2. このフォークのクローンを移動しない場所に置き、リポジトリ直下で実行します。
   Python 3.10 以降の安定したパスを使ってください。例では uv を使用します。

   ```bash
   bash scripts/build.sh --platform agent-skills
   hook="$PWD/dist/agent-skills/skills/obsidian-core/hooks/obsidian_idle_save.py"
   uv run --no-project python "$hook" --agent codex --print-hooks
   uv run --no-project python "$hook" --agent gemini --print-hooks
   ```

   それぞれの出力は設定用 JSON です。コマンドは設定を書き換えません。
   Gemini 専用ビルドの場合は `dist/gemini-cli/.gemini/hooks/obsidian_idle_save.py` も使えます。
3. 対象の CLI に対応する出力だけを取り込みます。Codex は
   `$CODEX_HOME/hooks.json` (既定は `~/.codex/hooks.json`)、Gemini は
   `~/.gemini/settings.json` です。既存の設定は残し、出力の `hooks` 内の各イベントの
   配列に新しい項目を 1 回だけ追加します。ファイルがなければ出力全体を保存します。
   既存の Idle Save を同じイベントに重複登録しないでください。
4. 対象の CLI を起動するシェルで次を実行します。パスは実際の Vault に合わせます。

   ```bash
   export OBSIDIAN_VAULT_PATH="$HOME/Vaults/obsidian-vault"
   export OBSIDIAN_IDLE_SAVE_ENABLED=1
   ```

   CLI を起動し直します。Codex では `/hooks` で 2 件のコマンドとパスを確認して信頼します。
   Gemini では `/hooks panel` で登録と有効状態を確認します。起動元ごとに登録し、他の CLI の設定は変更しません。
5. 機密情報を含まないテスト用の会話で、決定と理由を伝えて正常終了します。
   Vault の `.claude-runs/YYYY-MM-DD.jsonl` で `idle-save` の `starting` と `completed`、
   さらに保存されたノートを確認します。ログ名は上流と共通です。
   `too_small` は保存条件に達していない状態です。次の会話差分に持ち越します。
   `failed` の場合は CLI のログイン、実行パス、サンドボックス、書き込み権限を確認します。
   エラー終了時は保存位置を戻し、同じセッションの次の保存時に再試行します。

## 停止と対応範囲

追加した 2 件だけを外し、CLI を再起動します。起動時の
`OBSIDIAN_IDLE_SAVE_ENABLED=0` でも以後のタイマーを止められます。
すでに起動した保存処理は終了まで動くことがあります。

対象は Idle Save です。Claude Code の PostCompact 用エージェント、Session Archive、
Git フックの設定は変更しません。Codex は event_msg、Gemini は発話単位の JSONL を読みます。
ツールの出力、内部推論、画像、旧式の Gemini の JSON ファイルは読み込みません。
Claude 専用のモデル指定や Git コミット ID の追加には対応しません。
CLI のログ形式の変更時には再検証が必要です。
