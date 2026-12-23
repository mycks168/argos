# 品質ゲートのベースライン

ARGOS 本体（`src/argos`）に残っている品質ゲートの違反を、ファイルごとに数えた一覧。
新しい違反を増やさず、既存の違反を少しずつ返すための基準にする。

測定日: 2026-12-23（develop `b9b85ed`）

## 全体

| 観点 | 件数 | 主な中身 |
|---|---:|---|
| 1. 大きさ・複雑度（ruff） | 372 | 型注釈の付け忘れ 141、`Any` 41、`return` が多すぎ 35、ネストが深すぎ 32、引数が多すぎ 31、複雑すぎ 27 |
| 2. 型（mypy strict） | 453 | 55 ファイル |
| 1. 400 行を超えるファイル | 15 | 最大は `core/app.py` の 2854 行 |
| 3. 重複（jscpd） | 27 か所 | 重複率 1.04% |
| 4. 未使用のコード（vulture） | 76 | うち 43 件は誤検知（下の「数に入れないもの」） |
| 4. 依存（deptry） | 322 | ほぼ誤検知（下の「数に入れないもの」） |

## ファイルごとの件数

★ は大きな整理が要るもの。それぞれ1件のサブ Issue で直す（下の「返し方」）。

| ファイル | 行数 | ruff | mypy | 重複 | 未使用 | 計 |
|---|---:|---:|---:|---:|---:|---:|
| **`tools/window_layout.py`** ★ | 730 | 105 | 141 | 1 |  | 247 |
| **`installer.py`** ★ | 1529 | 43 | 39 |  | 1 | 83 |
| **`services/dashboard/server.py`** ★ | 1196 | 27 | 19 | 3 | 6 | 55 |
| `config.py` | 1073 | 1 |  |  | 43 | 44 |
| **`core/app.py`** ★ | 2854 | 22 | 12 | 1 | 6 | 41 |
| `services/wakeword/livekit.py` | 806 | 14 | 21 |  | 1 | 36 |
| `services/dashboard/settings_config.py` | 604 | 13 | 14 |  | 1 | 28 |
| `yaml_config.py` |  | 9 | 19 |  | 1 | 29 |
| `services/face_auth.py` |  | 12 | 14 |  |  | 26 |
| `services/stt/stream.py` | 567 | 5 | 18 |  | 2 | 25 |
| `core/speech_controller.py` | 453 | 18 | 5 |  |  | 23 |
| `router/registry.py` | 493 | 7 | 12 |  |  | 19 |
| `hardware/audio.py` | 937 | 8 | 7 | 3 |  | 18 |
| `tools/waydroid_watchdog.py` |  | 4 | 11 |  |  | 15 |
| `hardware/input_profiles.py` |  | 11 | 2 |  |  | 13 |
| `services/codex/cli.py` | 441 | 6 | 5 |  |  | 11 |
| `services/dashboard/location.py` |  | 3 | 9 |  |  | 12 |
| `services/agent/runner.py` | 574 | 5 | 1 |  | 3 | 9 |
| `services/antigravity/cli.py` |  | 3 | 3 | 4 |  | 10 |
| `hardware/audio_priority.py` |  | 3 | 7 |  |  | 10 |
| `services/wakeword/streaming_scorer.py` |  | 2 | 8 |  |  | 10 |
| `router/fast_router.py` |  | 4 | 5 |  |  | 9 |
| `services/agent/client.py` | 410 |  | 6 | 1 |  | 7 |
| `services/wakeword/addressing.py` |  |  | 8 |  |  | 8 |
| `services/tts/kokoro.py` |  | 1 | 6 |  |  | 7 |
| `services/dashboard/dashboard_models.py` |  |  |  |  | 6 | 6 |
| `hardware/lcd.py` |  |  | 6 |  |  | 6 |
| `services/agent/runner_client.py` |  | 4 | 2 |  |  | 6 |
| `services/claude/cli.py` |  | 3 |  | 3 |  | 6 |
| `services/dashboard/websocket_channel.py` |  | 2 | 4 |  |  | 6 |
| `config_groups.py` |  | 1 | 3 |  | 1 | 5 |
| `services/agent_usage.py` |  | 1 | 3 |  | 1 | 5 |
| `services/wakeword/onnx_session.py` |  | 1 | 2 |  | 2 | 5 |
| `core/android_notice_watcher.py` |  | 1 | 4 |  |  | 5 |
| `services/antigravity/stream.py` |  | 2 | 3 |  |  | 5 |
| `services/stt/whisper.py` |  | 1 | 4 |  |  | 5 |
| `core/auth_coordinator.py` |  | 3 | 1 |  |  | 4 |
| `services/dashboard/state.py` | 643 | 3 |  |  |  | 3 |
| `core/notice_speaker.py` |  | 3 | 1 |  |  | 4 |
| `services/wakeword/__init__.py` |  | 4 |  |  |  | 4 |
| `services/android_notice/summarizer.py` |  | 1 | 2 |  |  | 3 |
| `hardware/bluetooth_media.py` |  | 2 |  | 1 |  | 3 |
| `services/agent/__init__.py` |  | 1 | 1 |  | 1 | 3 |
| `services/stt/gateway.py` |  |  | 3 |  |  | 3 |
| `services/conversation_store.py` |  |  | 3 |  |  | 3 |
| `services/tts/voicevox.py` |  | 1 | 2 |  |  | 3 |
| `services/dashboard/static/dashboard.html` |  |  |  | 3 |  | 3 |
| `core/backchannel_player.py` |  | 2 | 1 |  |  | 3 |
| `hardware/usb_knob.py` |  | 2 |  |  |  | 2 |
| `services/startup.py` |  |  |  | 2 |  | 2 |
| `services/dashboard/static/map.html` |  |  |  | 2 |  | 2 |
| `hardware/gpio.py` |  |  | 2 |  |  | 2 |
| `services/bluetooth_chime.py` |  | 1 | 1 |  |  | 2 |
| `services/dashboard/audio_devices.py` |  |  | 2 |  |  | 2 |
| `services/dashboard/static/timer.html` |  |  |  | 2 |  | 2 |
| `hardware/button.py` |  | 1 | 1 |  |  | 2 |
| `services/response_text.py` |  | 2 |  |  |  | 2 |
| `services/notice_speech.py` |  | 1 |  | 1 |  | 2 |
| `services/wakeword/vad.py` |  |  | 1 |  |  | 1 |
| `services/bluetooth_devices.py` |  | 1 |  |  |  | 1 |
| `core/periodic_monitor.py` |  |  |  |  | 1 | 1 |
| `services/agent/session_store.py` |  | 1 |  |  |  | 1 |
| `services/tts/filter.py` |  |  | 1 |  |  | 1 |
| `services/http_base.py` |  |  | 1 |  |  | 1 |
| `services/agent/claude_tmux_session.py` |  |  | 1 |  |  | 1 |
| `services/wakeword/candidates.py` |  |  | 1 |  |  | 1 |
| `services/agent/remote_argos.py` |  |  | 1 |  |  | 1 |
| `services/agent/remote_console.py` |  |  | 1 |  |  | 1 |
| `services/android_notice/rules.py` |  |  | 1 |  |  | 1 |
| `services/stt/debug_recording.py` |  |  | 1 |  |  | 1 |
| `services/android_notice/parser.py` |  | 1 |  |  |  | 1 |
| `services/acknowledgement/selector.py` |  |  | 1 |  |  | 1 |

合計: ruff 372 / mypy 453 / 重複 27 / 未使用 76 / 400行超 15 ファイル / 対象 72 ファイル

★ の4件の中身:

- `tools/window_layout.py`: 型注釈の付け忘れが大半
- `installer.py`: 1529行。インストールの段階ごとに分ける
- `services/dashboard/server.py`: 全部の処理を `_create_handler` の中に書いている作り
- `core/app.py`: 2854行。責務ごとに分ける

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
