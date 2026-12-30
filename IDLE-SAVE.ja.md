# 作業した CLI で Idle Save を実行する

このフォークでは、Claude Code のほかに Codex CLI と Gemini CLI からも
同じ Idle Save を利用できます。Codex と Gemini CLI では Claude Code のインストールは不要です。
設定はユーザー単位です。ビルドしただけでは有効になりません。

| 作業した CLI | 返信後のイベント | 保存用の別プロセス |
| --- | --- | --- |
| Claude Code | Stop | `claude -p` |
| Codex CLI | Stop | `codex exec` (ephemeral, workspace-write) |
| Gemini CLI | AfterAgent | `gemini -p` (sandbox, auto_edit) |

返信後に標準で 300 秒間更新がないと保存を判定します。SessionEnd を受け取ると待ち時間を省きます。
初回は原則 1,500 文字以上です。「SQLite に決定。」のような短い決定も対象です。
圧縮前の PreCompact（Gemini は PreCompress）では文字数の下限を外し、未保存の発話を処理します。
圧縮後に回答だけが届いた場合も次の保存で拾います。
強制終了やログがないセッションでは保存できない場合があります。
各 CLI でログイン済みのアカウントまたは設定済みの接続先を使います。
保存もモデルの利用量に加算されます。別の CLI への切り替えは行いません。

## 別の会話の保存が重なったとき

同じパソコンの同じユーザーが同じ Vault に保存するときは、先に保存を始めた処理が終わるまで、
次の処理が待ちます。たとえば、会話 A の `/obsidian-save` 中に会話 B が終了すると、
Idle Save は A の変更範囲が確定してから B の未保存分を読みます。
Git 管理下で A を取り消すとき、B が後から編集した日報などは上書きせずに残します。
Git を使っていない Vault でも保存は順番に行いますが、取り消しはできません。

### 手動保存の途中で CLI が終了したとき

macOS と Linux では、次の保存処理が Codex または Claude Code のプロセス ID と起動時刻を確認します。
保存元のプロセスが終了したと分かれば、待機中の保存が先に進みます。
Codex のサンドボックスでプロセスを調べられない場合は、Idle Save が有効なときに
`SessionStart` と `UserPromptSubmit` のフックが確認した情報を使います。
この情報は会話 ID のハッシュ、プロセス ID、起動時刻、有効期限だけです。
最後の確認から 1 時間で失効し、次の確認時に古い記録を削除します。
複数の会話で Codex の常駐サーバーを共有している場合も、Idle Save のフックが
該当する会話の終了通知（`SessionEnd`）を受け取ると、その会話のロックを解放できます。
別の会話の終了や通常の返信（`Stop`）では解除しません。

サンドボックスの制限でプロセスを確認できず、終了通知も届かない場合などは、
手動保存の開始から最長 1 時間待ちます。ロックの有効期限は 1 時間です。
期限後は別の処理が書き込めるため、古い保存処理をそのまま続けないでください。

待機の解除だけでは、中断した会話の保存は再開しません。
途中で止まった保存は変更範囲を特定できないため、`/obsidian-undo` では取り消せません。
再開するときは、古い処理が停止していることと書き込み済みのノートを確認してから、
元の会話で `/obsidian-save` をもう一度実行してください。

この制御には、手動保存と Idle Save の両方で対応版を使う必要があります。
別の端末からの同期や Obsidian での直接編集は制御できません。

## 有効にする前に

会話の未保存分からユーザーとエージェントの発話を取り出し、既存の秘匿処理を行ってから
保存先の CLI に標準入力で渡します。秘密情報の完全な除去は保証できません。
モデルは Vault を読み書きします。Git の push 前の検査より先に会話を送信します。
利用が許可されたアカウント、作業内容、信頼できる Vault でのみ有効にしてください。
CLI 側の設定や有効なツールにも注意してください。
タグ単位の書き込み保護を指定している場合は、同じ保護を提供できない Codex と Gemini の保存を停止します。

## 関連ノートの自動参照

`OBSIDIAN_RECALL_ENABLED=1` を指定すると SessionStart で作業フォルダ名と題名が一致するノートを、
UserPromptSubmit（Gemini は BeforeAgent）で質問に関連するノートを探します。
対象を絞ってから公式の vault_ops.search で語彙検索し、一致した場合だけ最大 4 件、計 900 文字の抜粋を利用中のモデルに渡します。
失効状態と置換関係がある旧決定は自動参照から除外します。手動検索では履歴も取得できます。
未解決の type: conflict の sources にあるノートは、解決するまで自動参照から外します。
複数の話題が同じ出典にあるときは、そのノート全体が一時的に対象外です。
決定の decision 欄も抜粋の候補にし、履歴見出しや失効を示す表現がある行を除きます。
自由記述のすべての表現やリンクのない矛盾は判別できません。
判定には記録されたメタデータが必要です。印のない矛盾の点検には obsidian-reconcile --report-only を使います。
追加の共有手順は [PORTABLE.ja.md](PORTABLE.ja.md) を参照してください。
全プロジェクトが対象です。Projects、Dev Logs、Knowledge、Learning、Ideas、Tools、Tasks と
wiki 配下の projects、logs、concepts、decisions が対象です。raw、個人の財務・健康フォルダ、
リンク先、private タグや秘密情報のパターンを検出したノートは除外します。
機密情報の完全な検出は保証できません。指定した保護タグがある場合は自動参照を停止します。
保存と参照はそれぞれ 0 を指定して独立に停止できます。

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
   export OBSIDIAN_RECALL_ENABLED=1
   ```

   CLI を起動し直します。Codex では `/hooks` で 5 件のコマンドとパスを確認して信頼します。
   Gemini では `/hooks panel` で登録と有効状態を確認します。起動元ごとに登録し、他の CLI の設定は変更しません。
   Claude Code は [ユーザー設定](https://code.claude.com/docs/en/hooks) の env で
   `OBSIDIAN_IDLE_SAVE_ENABLED` を `"0"` にして公式プラグインの自動保存を止め、
   SessionStart、UserPromptSubmit、PreCompact、Stop、SessionEnd の 5 件に下記を
   command として登録します。Agent Skills は `~/.agents/skills` に配置します。
   公式の PostCompact 自動更新と併用しないでください。

   ```bash
   env OBSIDIAN_IDLE_SAVE_ENABLED="${OBSIDIAN_CLAUDE_SAVE_ENABLED:-1}" OBSIDIAN_RECALL_ENABLED="${OBSIDIAN_RECALL_ENABLED:-1}" uv run --no-project python -B "$HOME/.agents/skills/obsidian-core/hooks/obsidian_idle_save.py" --agent claude
   ```
5. 機密情報を含まないテスト用の会話で「試験用の検索基盤は運用が簡単なので SQLite に決定。」と伝えて正常終了します。
   Vault の `.claude-runs/YYYY-MM-DD.jsonl` で `idle-save` の `starting` と `completed`、
   さらに保存されたノートを確認します。ログ名は上流と共通です。
   新しいチャットで「試験用の検索基盤と選定理由は？」と尋ね、保存した内容と一致するか確認します。
   一致しなければ対象フォルダと語句、環境変数、フックの有効状態を確認してください。
   `too_small` は保存条件に達していない状態です。次の会話差分に持ち越します。
   `failed` の場合は CLI のログイン、実行パス、サンドボックス、書き込み権限を確認します。
   エラー終了時は保存位置を戻し、同じセッションの次の保存時に再試行します。

## 停止と対応範囲

追加したフックだけを外し、CLI を再起動します。起動時の
`OBSIDIAN_IDLE_SAVE_ENABLED=0`（上記の Claude Code は `OBSIDIAN_CLAUDE_SAVE_ENABLED=0`）でも以後のタイマーを止められます。
すでに起動した保存処理は終了まで動くことがあります。

Claude Code の PostCompact 用エージェント、Session Archive、Git フックの設定は変更しません。
Codex は event_msg の item_completed と旧形式の user_message / agent_message、
Gemini は発話単位の JSONL を読みます。
ツールの出力、内部推論、画像、旧式の Gemini の JSON ファイルは読み込みません。
モデル指定は Claude 用の OBSIDIAN_IDLE_SAVE_MODEL と分離し、
OBSIDIAN_IDLE_SAVE_CODEX_MODEL と OBSIDIAN_IDLE_SAVE_GEMINI_MODEL を使います。
未指定または default はホストの設定に従います。
OBSIDIAN_IDLE_SAVE_GIT_IDS=1 では、対応する実行成功記録からコミット ID だけを追加します。
Codex は exec_command_end、Gemini は toolCalls の成功記録が必要です。
記録がない場合や手動保存をまたぐ場合、曖昧な結果の場合は省略します。
CLI のログ形式の変更時には再検証が必要です。
