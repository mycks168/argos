# 品質ゲートのベースライン

ARGOS 本体（`src/argos`）に残っている品質ゲートの違反を、ファイルごとに数えた一覧。
新しい違反を増やさず、既存の違反を少しずつ返すための基準にする。

測定日: 2026-12-23（#21 を終えた時点）

## 全体

| 観点 | 件数 | 主な中身 |
|---|---:|---|
| 1. 大きさ・複雑度（ruff） | 299 | 型注釈の付け忘れ 126（すべて ★）、`return` が多すぎ 35、引数が多すぎ 32、ネストが深すぎ 31、複雑すぎ 27 |
| 2. 型（mypy strict） | 217 | 5 ファイル。★ 以外は `tools/waydroid_watchdog.py` の 7 件だけ（`window_layout.py` に型がないため。#23 で消える） |
| 1. 400 行を超えるファイル | 15 | 最大は `core/app.py` の 2889 行 |
| 3. 重複（jscpd） | 27 か所 | 重複率 1.02% |
| 4. 未使用のコード（vulture） | 86 | うち 53 件は誤検知（下の「数に入れないもの」） |
| 4. 依存（deptry） | 322 | ほぼ誤検知（下の「数に入れないもの」） |

## ファイルごとの件数

★ は大きな整理が要るもの。それぞれ1件のサブ Issue で直す（下の「返し方」）。

| ファイル | 行数 | ruff | mypy | 重複 | 未使用 | 計 |
|---|---:|---:|---:|---:|---:|---:|
| **`tools/window_layout.py`** ★ | 730 | 105 | 141 | 2 |  | 248 |
| **`installer.py`** ★ | 1528 | 43 | 39 |  | 1 | 83 |
| **`services/dashboard/server.py`** ★ | 1200 | 27 | 18 | 6 | 6 | 57 |
| `config.py` | 1102 | 1 |  |  | 43 | 44 |
| **`core/app.py`** ★ | 2889 | 22 | 12 | 2 | 6 | 42 |
| `tools/waydroid_watchdog.py` |  | 4 | 7 |  | 3 | 14 |
| `core/speech_controller.py` | 462 | 11 |  |  |  | 11 |
| `hardware/input_profiles.py` |  | 11 |  |  |  | 11 |
| `services/wakeword/livekit.py` | 842 | 6 |  | 3 | 1 | 10 |
| `services/stt/stream.py` | 595 | 4 |  |  | 4 | 8 |
| `services/antigravity/cli.py` |  | 3 |  | 4 |  | 7 |
| `services/claude/cli.py` |  | 3 |  | 4 |  | 7 |
| `services/agent/runner.py` | 573 | 3 |  |  | 3 | 6 |
| `yaml_config.py` |  | 5 |  |  | 1 | 6 |
| `hardware/audio.py` | 949 | 2 |  | 3 |  | 5 |
| `services/agent/runner_client.py` |  | 4 |  | 1 |  | 5 |
| `services/dashboard/dashboard_models.py` |  |  |  |  | 5 | 5 |
| `services/dashboard/settings_config.py` | 624 | 4 |  |  | 1 | 5 |
| `services/dashboard/static/dashboard.html` |  |  |  | 5 |  | 5 |
| `services/startup.py` |  |  |  | 5 |  | 5 |
| `router/fast_router.py` |  | 4 |  |  |  | 4 |
| `services/dashboard/location.py` |  | 3 |  |  | 1 | 4 |
| `services/hermes/cli.py` |  |  |  | 4 |  | 4 |
| `services/wakeword/onnx_session.py` |  |  |  |  | 4 | 4 |
| `hardware/bluetooth_media.py` |  | 2 |  | 1 |  | 3 |
| `hardware/usb_knob.py` |  | 2 |  | 1 |  | 3 |
| `router/registry.py` | 496 | 3 |  |  |  | 3 |
| `services/codex/cli.py` | 463 | 1 |  | 2 |  | 3 |
| `services/dashboard/state.py` | 643 | 3 |  |  |  | 3 |
| `services/dashboard/static/map.html` |  |  |  | 3 |  | 3 |
| `services/face_auth.py` |  | 3 |  |  |  | 3 |
| `config_groups.py` |  |  |  |  | 2 | 2 |
| `core/auth_coordinator.py` |  | 2 |  |  |  | 2 |
| `core/backchannel_player.py` |  | 2 |  |  |  | 2 |
| `core/notice_speaker.py` |  | 2 |  |  |  | 2 |
| `services/agent_usage.py` |  | 1 |  |  | 1 | 2 |
| `services/antigravity/stream.py` |  | 1 |  |  | 1 | 2 |
| `services/bluetooth_chime.py` |  | 1 |  |  | 1 | 2 |
| `services/dashboard/static/timer.html` |  |  |  | 2 |  | 2 |
| `services/dashboard/static/timers.html` |  |  |  | 2 |  | 2 |
| `services/notice_speech.py` |  | 1 |  | 1 |  | 2 |
| `services/response_text.py` |  | 2 |  |  |  | 2 |
| `core/android_notice_watcher.py` |  | 1 |  |  |  | 1 |
| `core/periodic_monitor.py` |  |  |  |  | 1 | 1 |
| `hardware/audio_priority.py` |  | 1 |  |  |  | 1 |
| `hardware/button.py` |  | 1 |  |  |  | 1 |
| `services/agent/__init__.py` |  |  |  |  | 1 | 1 |
| `services/agent/client.py` | 437 |  |  | 1 |  | 1 |
| `services/agent/session_store.py` |  | 1 |  |  |  | 1 |
| `services/android_notice/parser.py` |  | 1 |  |  |  | 1 |
| `services/android_notice/summarizer.py` |  | 1 |  |  |  | 1 |
| `services/bluetooth_devices.py` |  | 1 |  |  |  | 1 |
| `services/dashboard/static/grid.html` |  |  |  | 1 |  | 1 |
| `services/dashboard/static/rain_radar.html` |  |  |  | 1 |  | 1 |
| `services/tts/voicevox.py` |  | 1 |  |  |  | 1 |

合計: ruff 299 / mypy 217 / 重複 27 / 未使用 86 / 400行超 15 ファイル / 対象 55 ファイル

★ の4件の中身:

- `tools/window_layout.py`: 型注釈の付け忘れが大半
- `installer.py`: 1528行。インストールの段階ごとに分ける
- `services/dashboard/server.py`: 全部の処理を `_create_handler` の中に書いている作り
- `core/app.py`: 2889行。責務ごとに分ける

## 返し方

違反は、作業ごとのサブ Issue（親は #19）に分けて、機能の作業と並べて1件ずつ直す。

| Issue | 対象 |
|---|---|
| #21 | ★ 以外のファイルの型注釈の付け忘れ・`Any`・mypy・書き方の小さな違反 |
| #22 | ★ 以外のファイルの構造の違反（引数・分岐・ネスト・複雑度・文の数）と重複、400 行を超えるファイル |
| #23 | `tools/window_layout.py` |
| #24 | `installer.py` |
| #25 | `services/dashboard/server.py` |
| #26 | `core/app.py` |

- サブ Issue を1件終えるたびに、この一覧を測り直して更新する。
- 機能の作業で触ったファイルは、違反を増やさない。

## 数に入れないもの

- vulture の `config.py` の 43 件: 設定の項目（`Settings` のフィールド）で、ほかのモジュールから名前で読まれている。vulture は属性の読み取りを追い切れないため「未使用」と出る。
- vulture の Protocol と TypedDict の 10 件: Protocol のメソッドの引数（`additional_headers`・`open_timeout`・`input_feed`・`output_names`・`bufsize`・`function`）と、TypedDict の項目（`loadavg`・`mem_available_kb`・`swap_free_kb`・`has_fix`）。形を決めるためだけの名前で、vulture は呼び出し側との対応を追えないため「未使用」と出る。`config_groups.py` の `DataclassInstance` は、型変数の上限に文字列で書いているため読み取りを追えない。
- deptry の「依存に書かれていない」315 件: 大半は自分のパッケージ `argos`、同梱サービス（`argos_reminder` など）、スキルのスクリプトを外部の依存と取り違えたもの。`yaml` は `pyyaml` の import 名。
- deptry の「使っていない依存」7 件: どれも使っている。`pillow`・`adafruit-circuitpython-rgb-display` は `hardware/lcd.py`、`misaki` は `services/tts/kokoro.py`、`opencv-python-headless` は `services/face_auth.py`、`lgpio` は `hardware/gpio.py` が実行時に読み込む。`pyyaml` は `yaml` として、`pytest-cov` はテストの実行で使う。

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
