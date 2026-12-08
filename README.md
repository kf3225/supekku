# spec-harness

設計書を「時間軸を持たない現在のシステム写像（Timeless Snapshot）」として生成・更新し、
設計理由や不採用案を ADR へ自動分離する CLI ハーネスです。Python 3.15+ と
Pydantic 2.14 以上、そしてローカルの Claude Code CLI（`claude`）だけに依存します。

## コンセプト

| 原則 | 内容 |
| --- | --- |
| Timeless Snapshot | 設計書には現在の仕様・構造・実行時因果（If-Then）・強い不変条件・対象外のみを現在形で書く |
| Zero-Reference Rule | 参照は `ADR → 設計書` の一方向のみ。設計書に ADR ID やリンクを書かない |
| 4 区分トリアージ | ①仕様は残す ②制約は理由を剥がして不変条件へ ③理由・不採用案は ADR へ ④日付・履歴・予定は破棄 |
| Clean Rewrite | 既存設計書は履歴を残さず「最初から新仕様だったかのように」上書きする |
| edit_log | 変更履歴は設計書に書かず、stdout JSON と `--debug-dir` の `edit_log.md` に「どこを・なぜ・どう変えたか」を出す |
| SPEC_LOSS | Clean Rewrite で機能要件・数値・エラー条件が落ちていないか、Reviewer が元設計書と突合する |

パイプラインは Scout（調査と言語判定）→ Writer（執筆）→ Layer 1 lint（決定論的な語彙・書式チェック、
違反があれば自己修復リトライ）→ Reviewer（意味論レビュー、FAIL なら差し戻し）→ 永続化（設計書と ADR）です。
PASS するまでファイルは一切書き換わりません。

## 導入

```sh
# GitHub リポジトリから（uv tool install / uvx 対応）
uv tool install git+https://github.com/kf3225/supekku
spec-harness --help

# 試すだけなら
uvx --from git+https://github.com/kf3225/supekku spec-harness --help
```

前提: Python 3.15 以上（`uv` が自動で用意します）、`claude` CLI がログイン済みであること。

### Skill として追加する（`npx skills add`）

このリポジトリは [Agent Skills](https://agentskills.io) 形式の Skill `stateless-spec-writer`
（`src/spec_harness/assets/stateless-spec-writer/SKILL.md`）を同梱しています。
[Vercel Labs の skills CLI](https://github.com/vercel-labs/skills) で、任意のリポジトリ・任意のエージェント
（Claude Code、pi、Codex CLI など `~/.agents/skills/` や `.agents/skills/` を見るもの全て）に追加できます。

```sh
npx skills add kf3225/supekku --list                    # 内容確認
npx skills add kf3225/supekku                          # カレントリポジトリに追加（対話的に agent を選択）
npx skills add kf3225/supekku -g                       # ユーザー全体に追加（~/.agents/skills など）
npx skills add kf3225/supekku -a claude-code -y        # agent を明示して確認を省略
```

Skill は「前提の確認 → リポジトリの設定 (`paths.spec_dir`) を把握 → 指示文を書く → `spec-harness run` → 結果を報告」
という手順をエージェントに教えるだけの薄いもので、実体は `spec-harness` CLI です。
CLI は別途 `uv tool install git+https://github.com/kf3225/supekku` で導入してください。
Claude Code で設計書への直接編集も防ぎたい場合は、リポジトリごとに `spec-harness init`、または
`spec-harness init --global` で Hook を導入します（他のエージェントでは Skill の指示に従って
直接編集しない運用になります）。

### プロジェクトへの導入

```sh
cd /path/to/repo
spec-harness init            # .spec-harness.jsonc と .claude/ を生成
spec-harness init --global   # ~/.claude/ に SKILL.md と Hook を導入
```

`init` は `.spec-harness.jsonc`（未存在時のみ）、`.claude/skills/stateless-spec-writer/SKILL.md`
（`npx skills add` が見つけるのと同じファイル）、
および `.claude/settings.json` の `PreToolUse` Hook（`Write|Edit|MultiEdit|Bash` → `spec-harness hook --host claude`）
を既存設定を壊さずにマージします。Hook は設計書ディレクトリへの直接編集をブロックし、
`spec-harness run` へ誘導します（設定も `docs/specs` も無いリポジトリでは何もしません）。

## 使い方

### `run` — 設計書の生成・更新

```sh
spec-harness run --spec docs/specs/auth.md --instruction-file /tmp/spec_instruction.md
spec-harness run --spec docs/specs/auth.md --instruction "認証まわりの設計書を更新" --hints src/auth/token.py
spec-harness run --spec docs/specs/auth.md --instruction-file i.md --dry-run      # 書き込まずプレビュー
spec-harness run --spec docs/specs/auth.md --instruction-file i.md --debug-dir .spec-harness-debug/run1
spec-harness run --spec docs/specs/auth.md --instruction-file i.md --lang ja      # auto / ja / en
```

| オプション | 説明 |
| --- | --- |
| `--hints <paths...>` | Scout が追加で読むファイル |
| `--lang auto\|ja\|en` | `auto` なら Scout が既存設計書・指示文から判定（日本語 → `ja`、それ以外は `en`） |
| `--max-lint-retries N` / `--max-review-retries N` | `retries` の上書き |
| `--dry-run` | 書き込まず `planned_writes` と `spec_preview` を stdout へ |
| `--debug-dir <dir>` | プロンプト・生出力・差分・`edit_log.md` などのトレースを保存 |
| `--repo-root` / `--config` | リポジトリルートと設定ファイルの明示 |

結果は stdout の JSON です（`status`, `language`, `written`, `edit_log`, `usage`, ...）。
終了コードは `0`（PASS / dry-run）、`1`（リトライ上限超過・Runner エラー。ファイルは未変更）、
`2`（設定・CLI・パス検証エラー）です。

`--debug-dir` を付けたときの出力:

```text
<debug_dir>/
├── input.json          # spec パス、instruction、hints、解決済み config
├── scout_report.json
├── edit_log.md         # PR 説明文に貼れる Markdown テーブル
├── raw/                # 01_scout_stdout.txt, 02_writer_r1_l1_stdout.txt, ...
├── attempts/           # r1_l1_spec.md, r1_l1_bundle.json, r1_l1_diff.patch, r1_review.json, ...
└── summary.json
```

### `lint` — LLM なしの Layer 1 チェック

```sh
spec-harness lint docs/specs/*.md            # --lang auto はひらがな・カタカナで判定
spec-harness lint docs/specs/auth.md --lang en
```

Frontmatter・コードブロック・インラインコード・URL を除外した本文に対して、
禁止見出し・時制／暫定／亡霊フレーズ・ADR 参照・日付・Phase 予定を検査します。
`lint-disable` のような迂回構文は意図的に存在しません。

### `hook` — Claude Code 連携

`spec-harness hook --host claude` は stdin の PreToolUse イベントを読み、
設計書ディレクトリ配下の `.md` への `Write` / `Edit` / `MultiEdit`、および
同ディレクトリを対象とする一般的な `Bash` の書き込みを終了コード `2` でブロックします。
`spec-harness run` 自体は対象外ですが、同じ行の別コマンドや出力リダイレクトも個別に検査します。
この Hook は誤編集を防ぐためのもので、任意のシェル実行を制限するサンドボックスではありません。
`pydantic` は読み込みません。

## 設定 (`.spec-harness.jsonc`)

探索順: `--config` → `<repo>/.spec-harness.jsonc` → `~/.config/spec-harness/config.jsonc` → デフォルト。
環境変数 `SPEC_HARNESS_LANGUAGE`, `SPEC_HARNESS_HOST`, `SPEC_HARNESS_RUNNER`,
`SPEC_HARNESS_MODEL_SCOUT` / `_WRITER` / `_REVIEWER` で上書きできます。

実行ファイルを選ぶ `runner.options.cli_path` と追加引数を指定する `runner.options.extra_args` は、
ユーザー設定か `--config` で明示した信頼できるファイルでのみ指定できます。
自動検出されるリポジトリ設定にこれらの項目があるとエラーになります。

```jsonc
{
  "language": "auto", // "auto" | "ja" | "en"
  "paths": { "spec_dir": "docs/specs", "adr_dir": "docs/adr" },
  "host": "claude",
  "runner": {
    "provider": "claude-cli",
    "models": { "scout": "haiku", "writer": "sonnet", "reviewer": "sonnet" },
    "timeout_sec": 300,
    "options": {}
  },
  "retries": { "layer1_lint": 2, "layer2_review": 2 },
  "lint": {
    "vocab": {
      "ja": {
        // カテゴリ単位で語彙を追加・除外する（正規表現は書かない）
        "add": { "forbidden_headings": ["社内稟議メモ"], "future_temporary_phrases": ["今期は"] },
        "remove": { "past_meta_verb_stems": ["合意"] }
      },
      "en": { "add": { "decision_ghost_phrases": ["per the offsite"] }, "remove": {} }
    }
  }
}
```

カテゴリ: `forbidden_headings`, `past_diff_phrases`, `future_temporary_phrases`,
`decision_ghost_phrases`, `adr_reference_phrases`, `past_meta_verb_stems`（日本語のみ）。
既定語彙は `src/spec_harness/assets/vocab/{ja,en}.jsonc` にプレーン文字列配列として置かれています。
`remove` でカテゴリが空になるとそのルール自体が無効になります。

## ADR の扱い

- 新しい ADR は `docs/adr/0001-<slug>.md` の形式で、既存の最大番号 + 1 で採番されます。
- Writer が `existing_adr_path` を指定した場合、既存 ADR の本文はそのままに、Frontmatter の
  `related_specs` に不足している設計書パスだけを追記します。Frontmatter がなければ先頭に追加します。
  指定された ADR が見つからなければ Writer に差し戻し、新規 ADR に置き換えません。
- ADR の Frontmatter（`adr_id`, `title`, `status`, `related_specs`）が `ADR → 設計書` の参照を担います。

## 開発

```sh
uv sync --python 3.15
uv run ruff check . && uv run ruff format --check .
uv run ty check          # src/ と tests/ を型チェック
uv run pytest -v         # claude バイナリ不要（FakeRunner を注入）
```

### Runner / Host の追加方法

- **Runner**（実行バックエンド）: `src/spec_harness/runners/base.py` の `AgentRunner` Protocol を実装し、
  `runners/registry.py` の `create_runner()` に `provider` 名を登録します。パイプラインは
  `run_structured(response_model=..., read_only_tools=bool)` だけに依存し、ツール名などを知りません。
- **Host**（呼び出し元エージェント）: `hosts/base.py` の `HostAdapter`（`parse_hook_input` / `format_allow` /
  `format_deny` / `install`）を実装し、`hosts/registry.py` の `create_host()` に登録します。
  Hook 判定ロジックは `hook.py` にありホスト非依存です。
