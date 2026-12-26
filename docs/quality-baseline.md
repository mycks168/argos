# 品質ゲートのベースライン

ARGOS 本体（`src/argos`）に残っている品質ゲートの違反を、ファイルごとに数えた一覧。
新しい違反を増やさず、既存の違反を少しずつ返すための基準にする。

測定日: 2026-12-27（#26 を終えた時点）

## 全体

| 観点 | 件数 | 主な中身 |
|---|---:|---|
| 1. 大きさ・複雑度（ruff） | 0 | |
| 2. 型（mypy strict） | 0 | |
| 1. 400 行を超えるファイル | 2 | どちらも例外（下の「400 行を超えてよいもの」） |
| 3. 重複（jscpd） | 10 か所 | どれも共通化しないと判断したもの（下の「数に入れないもの」） |
| 4. 未使用のコード（vulture） | 93 | すべて誤検知（下の「数に入れないもの」） |
| 4. 依存（deptry） | 322 | ほぼ誤検知（下の「数に入れないもの」） |

## ファイルごとの件数

ruff と mypy の違反はない。残る件数は、どれも「数に入れないもの」に当たる。

| ファイル | 行数 | ruff | mypy | 重複 | 未使用 | 計 |
|---|---:|---:|---:|---:|---:|---:|
| `core/app.py` | 889 |  |  |  | 4 | 4 |
| `tools/waydroid_watchdog.py` |  |  |  |  | 4 | 4 |

## 400 行を超えてよいもの

400 行を超えたら、責務が混ざっていないかを見直す合図にする。見直して責務が1つなら分けず、ここに理由を書く。

- `core/app.py`（889 行）: `ArgosApp` は、部品の組み立て（`_init_*` と `_create_*`、約 430 行）・起動と停止・部品どうしの接続だけを受け持つ。会話・入力・端末・ダッシュボードの中身は、すでに `core/` の受け持ちごとのファイルに出してある。組み立ては、部品を作る順番そのものが部品どうしのつながりを決めるため、分けると順番の決まりを2か所で持つことになる。
- `core/speech_controller.py`（431 行）: 合成・再生・中断（世代とスロット）・ミュートを、1本の読み上げの流れとして1つのクラスで扱う。中断の判定が合成と再生の両方にまたがるため、分けると同じ状態を2か所で持つことになる。

## 返し方

違反は、作業ごとのサブ Issue（親は #19）に分けて、機能の作業と並べて1件ずつ直す。

| Issue | 対象 |
|---|---|
| #21 | ★ 以外のファイルの型注釈の付け忘れ・`Any`・mypy・書き方の小さな違反 |
| #22 | ★ 以外のファイルの構造の違反（引数・分岐・ネスト・複雑度・文の数）と重複、400 行を超えるファイル |
| #23 | `tools/window_layout/`（もとは1ファイルの `tools/window_layout.py`） |
| #24 | `installer.py`（入口だけを残し、部品は `install/` に分けた） |
| #25 | `services/dashboard/server.py`（起動と停止だけを残し、受け口は受け持ちごとのファイルとパスの表に分けた） |
| #26 | `core/app.py` |

- サブ Issue を1件終えるたびに、この一覧を測り直して更新する。
- 機能の作業で触ったファイルは、違反を増やさない。

## 数に入れないもの

- vulture の `config/settings.py` の 43 件: 設定の項目（`Settings` のフィールド）で、ほかのモジュールから名前で読まれている。vulture は属性の読み取りを追い切れないため「未使用」と出る。
- vulture の Protocol と TypedDict の 11 件: Protocol のメソッドの引数（`additional_headers`・`open_timeout`・`input_feed`・`output_names`・`bufsize`・`function`）と、TypedDict の項目（`install/system_commands.py` の `RunOptions` の `capture_output`、`loadavg`・`mem_available_kb`・`swap_free_kb`・`has_fix`、`tools/window_layout/` の `LayoutState`・`LayoutReport` の11件）。形を決めるためだけの名前で、vulture は呼び出し側との対応を追えないため「未使用」と出る。`config/groups.py` の `DataclassInstance` は、型変数の上限に文字列で書いているため読み取りを追えない。
- deptry の「依存に書かれていない」315 件: 大半は自分のパッケージ `argos`、同梱サービス（`argos_reminder` など）、スキルのスクリプトを外部の依存と取り違えたもの。`yaml` は `pyyaml` の import 名。
- deptry の「使っていない依存」7 件: どれも使っている。`pillow`・`adafruit-circuitpython-rgb-display` は `hardware/lcd.py`、`misaki` は `services/tts/kokoro.py`、`opencv-python-headless` は `services/face_detection.py`、`lgpio` は `hardware/gpio.py` が実行時に読み込む。`pyyaml` は `yaml` として、`pytest-cov` はテストの実行で使う。
- vulture の `install/plan.py` の `current_path`: サービス定義の項目で、`argos-install --json` の出力に `asdict` で入るため、名前では読まれない。
- vulture の `core/app.py` の `_gpio`・`_bluetooth_media`（4 件）: 起動した入力の見張りを、動いている間つかんでおくための参照。読み取らないが、放すと見張りが止まる。
- jscpd の `core/terminal_gateway.py` と `services/dashboard/terminal_gateway.py`: `process_turn` の引数。後者は本体の口の Protocol で、前者はその実装なので、同じ形でなければならない。
- vulture の標準ライブラリやライブラリが名前で呼ぶもの: `http.server` が呼ぶ `do_GET`・`do_POST`・`do_PUT`・`log_message`・`close_connection`、PyAV に設定する `bit_rate`・`pts`、`yaml.Dumper` の上書きの引数 `indentless`、遅延 import の `services/agent/__init__.py` の `__getattr__`。
- jscpd の、形が同じでも変わる理由が違うので共通化しない重複（上の Protocol の1か所とあわせて 10 か所）:
  - `hardware/audio_input_stream.py` と `services/wakeword/livekit.py`: スレッドを起動する数行。
  - `services/agent/providers/antigravity/cli.py` と `providers/hermes/cli.py`: CLI を起動する部分。引数がそれぞれ違う。
  - `services/agent/providers/` の `antigravity`・`claude`・`hermes` の `cli.py`（3 か所）: ファイル先頭の import の並び。
  - `dashboard.html` と `grid.html`、`map.html` と `rain_radar.html`、`timer.html` と `timers.html`（2か所）: 画面ごとの `<script>` の読み込みと CSS。

## 測り方

リポジトリのルートで実行する。しきい値は品質ゲートのスキル（`code-quality-gate`）に従う。

```bash
# 大きさ・複雑度・規約
uvx ruff check --isolated --preview \
  --select "C901,PLR0911,PLR0912,PLR0913,PLR0915,PLR1702,ANN,ARG,ERA,SIM,RET,B,N,E741,F401,F841,TID252" \
  --config "lint.explicit-preview-rules=true" --config "lint.mccabe.max-complexity=10" \
  --config "lint.pylint.max-args=5" --config "lint.pylint.max-branches=12" \
  --config "lint.pylint.max-returns=4" --config "lint.pylint.max-statements=50" \
  --config "lint.pylint.max-nested-blocks=3" \
  --config "lint.flake8-tidy-imports.ban-relative-imports='all'" \
  --output-format concise src/argos

# 型
uv run --extra dev mypy --strict --disallow-any-explicit src/argos

# ファイルの行数（400 行超）
find src/argos -name '*.py' | xargs wc -l | awk '$2 != "total" && $1 > 400' | sort -rn

# 重複
npx -y jscpd src/argos --min-tokens 50 --min-lines 5 --reporters console

# 未使用のコード・依存
uvx vulture src/argos tests --min-confidence 60
uvx deptry .
```
