# ARGOS一式インストーラ設計メモ

## 目的

ARGOS本体だけでなく、周辺サービスとスキルを含めて、1つのリポジトリからセットアップできるようにする。

最終的には、利用者がARGOSリポジトリを取得し、1コマンドで必要なPython仮想環境、`config.yaml`、systemd unit、ダッシュボードkioskを準備できる状態を目指す。

## 現環境で確認したサービス

2026-06-27時点の実機では、次のサービスがARGOSの周辺として動いている。

| サービス | 現在の場所 | 起動形態 | 用途 |
| --- | --- | --- | --- |
| `argos` | `/opt/argos` | systemd system | 音声エージェント本体 |
| `argos-agent-runner` | `/opt/argos` | systemd system | Codex/Antigravityなどの実行分離 |
| `argos-dashboard-kiosk` | `/opt/argos` | systemd user | HDMIダッシュボード表示 |
| `argos-window-layout` | `/opt/argos` | systemd user（任意） | Waydroidのアプリとダッシュボードの左右配置を再起動後に復元（labwc専用） |
| `argos-waydroid-watchdog` | `/opt/argos` | systemd user（任意） | Waydroidの音声の部品が壊れたら、原因の記録を残して自動で再起動する見張り |
| `tts-filter` | `/opt/argos/services/tts-filter` | systemd system | 読み上げ前の辞書変換 |
| `argos-reminder` | `/opt/argos/services/argos-reminder` | systemd user | 時刻、位置条件の通知 |
| `gps-server` | `/opt/argos/services/gps-server` | systemd system | GPS位置情報API |
| `screen-recorder` | `/opt/argos/services/screen-recorder` | systemd user | ダッシュボード録画API |
| `agent-limit` | `/opt/argos/services/agent-limit` | ファイル参照 | LLM利用枠JSON生成 |
| `skills` | `/opt/argos/skills` | Codex skill | Slack通知、地図表示、タスク記録など |

外部依存として、現環境では次のサービスも参照している。

| サービス | URL | 扱い |
| --- | --- | --- |
| `stt-gateway` | 環境ごとに設定 | 外部サービスとしてURL設定だけ行う |
| `VOICEVOX Engine` | `http://localhost:50021` | 利用者環境に別途用意する |
| `OSRM` | 環境ごとに設定 | 地図や経路系スキルの外部依存 |

## 取り込み方針

ARGOS本体に `installer/services.json` を置き、どのサービスを一式に含めるかを機械可読にする。

サービスコードの取り込み状態は次の分類で管理する。

1. `core`: ARGOS本体に既に含まれているもの。
2. `bundled`: `services/` または `skills/` 配下へ同梱済みのもの。
3. `optional`: 車載構成や開発補助で使うもの。既定では有効化しない。
4. `external`: GPUサーバーやVOICEVOXなど、ARGOSリポジトリ内へ入れないもの。

サブモジュールは使わない。利用者が追加操作を忘れやすいため、取り込む場合は履歴なしコピーまたは必要なら `git subtree` を検討する。

## 予定ディレクトリ構成

```text
argos/
  src/argos/                 # ARGOS本体
  services/
    tts-filter/
    argos-reminder/
    agent-limit/
    gps-server/
    screen-recorder/
  skills/
    slack-notifier/
    dashboard-overlay/
    argos-reminder/
    ...
  installer/
    services.json
  systemd/
    *.service
  docs/
    bundled_installer.md
```

## コードの置き場所

`argos-install` は `argos.installer:main` を名前で呼ぶ。別のPCの `--update` は、更新前のコマンドがこの名前でコードを読み込んでから更新を始めるため、入口は `src/argos/installer.py` に置いたまま変えない。入口には、引数の読み取りと、計画を適用する流れ（準備・インストール・有効化の3段階）だけを置き、部品は `src/argos/install/` に分ける。

| ファイル | 受け持ち |
|---|---|
| `plan.py` | 同梱サービスの一覧（`installer/services.json`）の読み取り、インストール計画の組み立てと表示 |
| `system_commands.py` | 外部コマンドの実行の型、サービス用ユーザー、root 権限でのファイルの書き込み |
| `prompts.py` | 対話の質問（URL・文字・はい/いいえ） |
| `configure.py` | `--configure` の質問の流れ（URL・音声機器・画面配置など） |
| `agent_slots.py` | エージェントと会話スロットの質問と、`config.yaml` のスロットの形との行き来 |
| `config_files.py` | `config.yaml` と `.env` の用意、トークンの生成と同梱サービスとの共有、権限 |
| `host_setup.py` | 専用機の準備（ユーザー・OSパッケージ・uv・グループ・linger・`uv sync`） |
| `systemd_units.py` | ユニットの書き出し・有効化・再起動 |
| `desktop.py` | デスクトップとの連携（labwc のキーとタッチ、画面配置、Waydroid の sudoers、Chromium のポリシー） |
| `agent_limit_cron.py` | 利用枠の更新の cron |

## インストーラ骨格

`uv run argos-install` は、既定ではdry-runでインストール計画を表示する。

```bash
uv run argos-install
uv run argos-install --json
```

実際に仮想環境作成、`config.yaml` 作成、systemd unit生成、enable/startまで行う場合は `--apply` を付ける。

```bash
uv run argos-install --apply
```

別PCをARGOS専用機として初期化する場合は `--bootstrap` も付ける。これにより、`argos` ユーザー作成、`audio` などのデバイスアクセスグループ付与、`alsa-utils`、STT Gateway向けOpus変換に使う`ffmpeg`、`build-essential`、`python3-dev`、`swig`、`liblgpio-dev`、`cron`、IPAフォント、ChromiumなどのOSパッケージ導入、`uv` のARGOS実行ユーザー向け導入、user service用のlinger設定、`/opt/argos` の所有者調整をまとめて行う。
user serviceが含まれる場合は、Chromiumやデスクトップセッションが使う `~/.config`、`~/.local`、`~/.cache` をARGOS実行ユーザー所有へ補正する。既存環境でこれらがrootや別ユーザー所有になっている場合も、`--apply` または `--update` で再補正する。
OSパッケージはUbuntuとRaspberry Pi OSの両方を想定し、Chromiumのようにパッケージ名が異なるものは導入可能な候補を自動選択する。`uv` はaptパッケージ名の差を避けるため、ARGOS実行ユーザーで `https://astral.sh/uv/install.sh` を実行し、`~/.local/bin` に配置する。ARGOS本体の `uv sync` は `--extra face` を付け、顔認証用のOpenCVを標準で入れる。サブプロジェクトの `uv sync` もARGOS実行ユーザーで実行し、`.venv` がroot配下のPythonを参照しないようにする。

```bash
sudo git clone https://github.com/mycks168/argos.git /opt/argos
cd /opt/argos
sudo env "PATH=$PATH" uv run argos-install --bootstrap --configure --apply
```

ARGOSの対応Pythonは3.11以上3.13未満である。`lgpio`の公式wheelがPython 3.12までしか
提供されないためで、Ubuntu 26などシステムPythonが3.13以降の環境では、`uv`が互換の
Pythonを自動的にダウンロードしてインストーラとサービス用仮想環境に使用する。
システムPythonをダウングレードする必要はない。

`develop` など未リリースブランチを検証する場合は、clone後に対象ブランチへ切り替えてからインストーラを実行する。mainへマージ済みの通常リリースではブランチ指定は不要。

`--bootstrap` は `argos` ユーザーがなければ作成し、`/opt/argos` の所有者も最終的に `argos:argos` に揃える。 kioskを含む構成ではXorg、LightDM、Openboxを導入し、`argos`ユーザーの軽量画面セッションへ自動ログインする。ARGOS本体、Agent Runner、TTSフィルター、相槌APIなどは `User=argos` のsystem serviceとして動かす。ダッシュボードkioskとリマインダーは `argos` ユーザーのuser serviceとして動かす。system serviceにも `HOME=/home/argos` と `PATH=/home/argos/.local/bin:/home/argos/.cargo/bin:...` を設定し、Codex、Antigravity、Claude、Hermesの認証情報とCLIを同じユーザー空間に集約する。

`config.yaml.example` は特定ホスト名や特定USBデバイス名を持たない汎用値にする。`--configure` を付けると、STTゲートウェイとBearerトークン、VOICEVOX、VOICEVOX Bearerトークン、OSRM、GPS API、ウェイクワード、Agent Runner、ダッシュボードHTTPS、利用するエージェントprovider、会話スロット、PTT GPIO、入力マイク、出力デバイスを対話式に設定する。Waydroidと画面を並べて使うかも質問する（既定は使わない。対応アプリはGoogleマップのみ）。`y` なら表示方式（`overlay`=ダッシュボードの中央ペインへ重ねる／`split`=左右に分割）も聞き、`window_layout.android_app: maps` と `window_layout.style` を保存して `argos-window-layout` を有効化・起動し、`n` なら無効化する。`waydroid` や `labwc` がなければ警告する。あわせて `audio.yield_to_apps` に `Waydroid` を追加し、ナビの案内音声が鳴っている間はARGOSの発話を一時停止する（`n` なら、この設定が入れた `Waydroid` だけを外す）。`y` のときは、labwcの `rc.xml` にタッチのマウス変換（`mouseEmulation="yes"`）が明示されていれば `no` に変えてピンチ操作を通す（バックアップを残す。明示がなければ何もしない）。`ptt.bluetooth_mac` も設定していれば、labwcに再生・次・前のメディアキーを何もしないコマンドとして割り当て、Waydroidなどのアプリへ渡さないようにする（割り当てがなければ `<default />` も足して標準の割り当てを残す。バックアップは `rc.xml.before-argos-media-keys`）。`ptt.knob_device`（USBメディアノブ）を設定していれば、画面分割の回答によらず、ミュート・音量・次・前のキーも同じ方法で割り当て、OSの音量操作やアプリへ渡さないようにする。あわせて `argos-waydroid-watchdog`（Waydroidの音声の部品が壊れたら自動で再起動する見張り）も有効化し、`n` なら無効化する。`y` のときは、`/etc/sudoers.d/argos-lxc-attach`（`Defaults!/usr/bin/lxc-attach !log_allowed, !pam_session`）も置く。ARGOSはGPS中継（毎秒）・見張り・Androidの通知の確認で `sudo lxc-attach` を頻繁に実行し、そのたびにsudoの実行記録とセッションの記録がjournalに残ってSDカードへの書き込みが増えるため、`lxc-attach` の成功した実行だけ記録しない（拒否などの失敗と、ほかのコマンドの記録は残る）。置く前に `visudo -cf` で書き方を確かめ、root所有・0440で置く。置けなかったときは警告だけ出してインストールを続ける。`n` でも、既に置いたファイルは消さない。質問しない通常の導入・更新では、unitを配置するだけで有効・無効の状態は変えない。詳細は `docs/waydroid.md` を参照。認証トークンは端末へ表示しない。旧 `.env` だけがある場合は全項目を `config.yaml` へ一度だけ移行し、以後ARGOS本体、Agent Runner、キオスクはルート`.env`を読まない。GPIOがないUbuntu環境では `ARGOS_PTT_GPIO` を空欄にする。音声デバイスは `arecord -L` と `aplay -L` から候補を表示し、番号選択または直接入力を受け付ける。

`argos-install --apply` と `--update` は、ARGOS本体の `config.yaml` にあるダッシュボードトークンを `services/argos-reminder/.env` にも反映する。両方が空の場合は共有トークンを生成する。これにより、argos-reminder が `POST /api/events` へ通知を送るときにBearer認証不一致で401になることを避ける。

エージェントproviderは `codex`、`antigravity`、`claude`、`hermes` からカンマ区切りで選択し、選択したproviderごとにスロット名、作業ディレクトリ、VOICEVOX話者IDを設定する。これにより、新規インストール時に不要なスロットが最初から表示されることを避ける。

インストール済み環境を更新する場合は `--update` を使う。`argos` ユーザーで `git pull --ff-only` を実行し、既存の `config.yaml` は保持する。旧 `.env` だけがある環境では内容を `config.yaml` へ移行してから、`uv sync`、systemd unit再生成、daemon-reload、既定サービス再起動を行う。

```bash
cd /opt/argos
sudo env "PATH=$PATH" uv run argos-install --update
```

OAuth認証はインストーラーで自動化しない。ブラウザ連携や対話操作が必要なため、インストール後に次のように `argos` ユーザーで実行して認証する。

```bash
sudo -iu argos
codex
agy
claude
hermes
```

外部依存として残すSTTゲートウェイ、VOICEVOX、OSRM、Slack Webhookなどは `/opt/argos/config.yaml` で指定する。

`agent-limit` は systemd 常駐サービスではなく補助ツールとして同梱する。インストーラーは `/opt/argos/services/agent-limit/update_limits.py` が存在する場合、ARGOS実行ユーザーのcrontabへ5分おきの更新ジョブを重複なしで登録する。登録済み判定には `# ARGOS agent-limit updater` のマーカーを使う。cron登録は一時ファイルをARGOS実行ユーザーに読ませず、`crontab -` の標準入力へ内容を渡す。

cronはログインシェルのPATHを引き継がないため、更新ジョブには `HOME` と `PATH` を明示する。`uv` は `~/.local/bin`、`~/.cargo/bin`、`/usr/local/bin`、`/usr/bin`、`/bin`、`/snap/bin` から探索する。cron登録に失敗した場合は警告を出し、systemd unit生成、daemon-reload、ダッシュボードkioskのenable/startなど残りのインストール処理は継続する。

ウェイクワードを標準機能として扱うため、ARGOS本体の通常依存に `onnxruntime` と `numpy` を含める。これにより、`--extra wakeword` を指定しなくてもONNXモデルの実行に必要なランタイムが入る。

stt-gateway のストリーミング（`/stream`）のため、通常依存に `av`（PyAV。Opus の生パケットのエンコード。wheel に libopus を含む）と `websockets`（WebSocket の同期クライアント）を含める。ストリーミングを使わない環境でも入るが、使わなければ読み込まない。

ウェイクワードの実行に必要なONNXモデルは `models/wakeword/` に同梱する。

- `argos.onnx`: 「アルゴス」検知用の分類器
- `melspectrogram.onnx`: 音声からメル特徴量を作る前処理モデル
- `embedding_model.onnx`: 音声埋め込みモデル
- `silero_vad_v6.onnx`: ウェイクワード後の発話終了判定に使うVADモデル

`ARGOS_WAKEWORD_MODEL_DIR` は既定で `models/wakeword` を参照するため、リポジトリを `/opt/argos` に配置して `uv run argos-install --apply` した場合は追加コピーなしで利用できる。別パスへモデルを置く場合だけ `config.yaml` の `wakeword.model_dir` または `wakeword.vad_model` を上書きする。

unit生成だけ確認したい場合は、出力先を一時ディレクトリへ向けて `--no-enable` を付ける。

```bash
uv run argos-install --apply --no-enable \
  --system-unit-dir /tmp/argos-systemd \
  --user-unit-dir /tmp/argos-user-systemd
```

## 次の実装単位

1. `gps-server` と `screen-recorder` を任意同梱サービスとして取り込むか判断する。
2. `stt-gateway` を外部サービスのままにするか、GPUサーバー向け別インストーラを作るか決める。
3. `VOICEVOX Engine` の導入手順を、Dockerまたは既存バイナリ前提で整理する。
4. `argos-install --apply` の実機リハーサルを行い、systemd権限やユーザーBusまわりを調整する。

## 注意点

- `tts-filter`、`argos-reminder`、`agent-limit` はARGOSリポジトリ内の同梱サービスとして扱う。
- `screen-recorder` と `argos-agent-scheduler` は任意同梱サービス候補として扱い、既定有効化の対象外とする。
- `stt-gateway` とOSRMは現環境ではGPUサーバー側にあり、ARGOS本体へ含めるより外部依存として扱う方が現実的。
