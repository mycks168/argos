# 基本設計

## ソースの構成と依存の向き

`src/argos` は、次のフォルダに分ける。依存は上から下への一方向だけにし、下のフォルダから上のフォルダを import しない。

| フォルダ | 受け持ち | import してよい先 |
|---|---|---|
| 直下の `main`・`agent_runner_main`・`installer` | 起動の入口。systemd とコマンドが名前で呼ぶ | すべて |
| `install/` | `argos-install` の部品（計画・対話の設定・設定ファイル・専用機の準備・systemd・デスクトップとの連携）。入口の `installer` だけが使う | `config`・`yaml_config`・`value_types` |
| `core/` | 会話の流れ（1ターンの処理・スロット・読み上げ・通知・本人確認の進め方） | `router`・`services`・`hardware`・`config`・`value_types` |
| `tools/` | エージェントとスキルが使うコマンド（`argos-tool`・画面配置など） | `router`・`services`・`config`・`value_types` |
| `router/` | ツールの振り分けと実行 | `config`・`value_types` |
| `services/` | 外の仕組みとのやり取り（エージェント・STT・TTS・ウェイクワード・ダッシュボード・本人確認・Bluetooth・通知） | `hardware`・`config`・`value_types` |
| `hardware/` | 機器の読み書き（音声の入出力・ボタン・入力機器・LCD・GPIO） | `config`・`value_types` |
| `config/` | 設定の読み取りと、設定の値の型 | `yaml_config`・`value_types` |
| `value_types/` | 層をまたいで使う値の型（JSON・HTTP・numpy の配列） | なし |

- スロットのキーは2種類あり、どちらも作る関数を1つにまとめる。
  - 動いている間にスロットを見分けるキー（`provider` と名前を NUL でつなぐ）: `config/agent_slot.py` の `runtime_slot_key`。本体・ダッシュボード・端末の中継・Runner が使う。Runner は前後の空白と provider の大文字小文字を整えてから渡す。
  - 会話の続きを保存するときのキー（名前・provider・作業フォルダのハッシュ）: `services/agent/session_store.py` の `slot_key`。エージェントの呼び出しと CLI 4種が使う。
- `yaml_config.py` は、スキルのスクリプトが `argos.yaml_config.project_environment()` として名前で読むため、直下に置く。
- `core/` は、`app.py` の `ArgosApp` に部品の組み立て・起動と停止・部品どうしの接続だけを置き、中身は受け持ちごとのファイルに分ける。分けた部品は `ArgosApp` を呼び返さず、使う操作は関数かデータクラスで受け取る。
  - 組み立て: `app_components.py`（設定から部品を作る）
  - 入力: `ptt_controller.py`（PTT の押す・離す・取り消し）、`slot_cycling.py`（2回押し・巻き戻しキーでのスロットの巡回と、その案内）、`input_handlers.py`（製品別の入力・録音を始めた機器・ノブの音量）、`wakeword_flow.py`・`wakeword_acceptance.py`（ウェイクワードの検知から会話へ渡すまで）、`utterance_stream.py`（録音しながら stt-gateway へ送る発話）、`utterance_flags.py`
  - 会話の1ターン: `voice_turn.py`（母艦の録音・文字の入力からエージェントの応答の読み上げまで）、`transcription.py`（stt-gateway と手元の Whisper）、`fast_route.py`（高速振り分けと、ARGOS だけで済ませた会話）、`backchannel_gate.py`（相槌を鳴らしてよいか）、`agent_progress.py`・`agent_prompt.py`
  - 端末 API: `terminal_gateway.py`（ダッシュボードのサーバーへ渡す本体の口）、`terminal_turn.py`（端末からの1ターン）、`terminal_slots.py`（端末からのスロット操作）、`terminal_agent_stream.py`
  - 後から届く応答: `runner_delivery.py`（Runner の結果の配信）、`pending_responses.py`（未読応答と通知の音を鳴らす1か所）、`pending_speech.py`
  - ダッシュボードの操作: `dashboard_control.py`（ミュート・音量・マイク・セッション）、`notification_announcer.py`（外部通知の音と読み上げ）、`session_compaction.py`（会話の引き継ぎ）
  - 見張り: `status_monitors.py`（利用枠・Wi-Fi・Bluetooth）
- `services/agent/` は、共通の土台（スロット・セッション・システム指示・応答の整形）を直下に置き、CLI ごとの呼び出しを `providers/`、Runner を `runner/`、tmux の常駐を `tmux/`、端末の中継を `console/`、子エージェントの回答を `background/` に分ける。`providers/` は直下の共通の土台だけを使う。

## スロット切替の音声案内

PTTダブルクリック・メディアキー・製品別入力の次/前スロット操作は、選択と画面更新を同期的に行い、音声完了を待たず入力元へ戻す。`SlotAnnouncer` の単一ワーカーが最後の操作から200ms後に案内する。連打は最新1件へ集約し、次の切替で前の案内の再生を停止する。合成が進行中なら通信終了後の音声を破棄し、古い案内を再生し直さない（合成HTTP要求そのものは強制中断しない）。案内後の未読応答は取り消されていない場合のみ開始する。PTT録音・キャンセル・端末からのスロット変更・停止でも古い案内予約を無効化する。Runnerで実行中のジョブは停止しない。

端末（argos-android など）からのスロット切替で、端末が `Accept: text/event-stream` を求めた場合は、案内と未読応答を母艦では鳴らさず、SSEで端末へ返す（下の「端末API」の `slots/next`）。ボタンを押した利用者が端末の前にいるため。連打の集約は端末側が行う（次の切替で前の通信を切り、再生を止める）。端末が通信を切ると、サーバーは次の書き込みで切断に気づき、残りの合成をやめる。

## 音声を鳴らす端末（メインの端末）

ARGOSが自分から鳴らす音（タイマーやリマインダー、別スロットの応答完了などの通知、現在スロットへ後から届いた応答の読み上げ）は、最後に使われた端末で鳴らす。母艦とスマホ（argos-android）が同じスロットと会話を共有するため、どちらか1か所で鳴らす。

- 最後に使われた端末（`SpeechRoute`）: 母艦のPTT・ウェイクワード・メディアキー・ノブのPTT操作とスロット切替（`_on_ptt_press`・`_on_wakeword_detected`・`_on_double_click`・`_on_previous_slot`）で「母艦」にする。端末APIの発話（`/api/terminal/turn`・`/api/terminal/stream`）とスロット切替（`slots/next`・`previous`）のうち、ヘッダー `X-Argos-Notice-Listener: 1` を付けたもので「端末」にする。ヘッダーで見分けるのは、ブラウザのPTTやグリッドの画面も同じ端末APIを使い、通知を受け取れないため。ダッシュボードの画面操作は含めない（スマホのアプリの中の画面も同じダッシュボードで、どちらの操作か見分けられないため）。起動時は「母艦」。
  - 端末が「アルゴス」と呼ばれて始めた発話（`X-Argos-Wakeword: 1`）では、端末が答えると決まってから「端末」にする（下の「同じ呼びかけに母艦と端末が反応したとき」）。
- 端末への配信: 端末は `GET /api/terminal/notices`（SSE、Bearer認証）をつなぎ続ける（`TerminalNoticeHub`）。つながると `ready` を送り、15秒ごとにコメント行で生存を知らせる。メインが「端末」のとき、ARGOSは読み上げる音声を母艦では再生せず、つながっているすべての通知ストリームへ `notice` イベント（`text`・`format`・`data`）で送る。`X-Argos-Audio: opus` ならOgg Opusにする。端末が受け取りきれない知らせは、1本あたり32件を超えたら捨てる。
  - つなぎ直した端末への送り直し: 通信が切れても、次に書き込むまで母艦からは分からず、送ったつもりの知らせが届かないことがある。そのため、知らせに番号（SSEの `id` と、`data` の `id`）を付け、最近の32件を10分だけとっておく。端末がつなぐときに `Last-Event-ID` で最後に受け取った番号を伝えれば、その続きだけを送る。伝えなければ、直前の60秒に出した知らせを送り直す（受け取り済みの知らせが2回鳴ることがある）。端末の種類では動きを変えない。とっておいた知らせは、再起動で消える。
  - 通知の読み上げ（`NoticeSpeaker`）: 再生の関数（`_play_notice`）が鳴らす先を選ぶ。端末へ送ったとき・端末がつながっていないときは、読み直しをしない。
  - 音や読み上げを求めた外部の通知（`/api/events` の `sound`・`speak`。タイマー、リマインダー、場所の通知など。`NotificationAnnouncer`）: 通知音と読み上げを端末へ送る。端末がつながっていなければ、聞き逃さないよう母艦で鳴らし、端末がつなぎ直したらそちらにも送る。ミュート中の扱いは、母艦で鳴らすときと同じ（読み上げず、端末へも送らない）。
  - 現在スロットへ後から届いた応答（Runnerの未配信回収など）: 文ごとに合成し、それぞれを `notice` で送る。最初の1件だけ `text` に応答全文を入れる。端末がつながっていなければ、応答を未読のまま残す。
- 母艦がミュート中は、現在スロットへ後から届いた応答を端末へ送らない（応答は会話履歴に残る）。`slots/next`・`slots/previous`・`slots/select` のSSEも、ミュート中は案内と未読応答の `audio` を送らず、本文だけを返す。
- メインが「端末」で、通知ストリームが1本もつながっていないときは、どこでも鳴らさない。通知欄と未読表示は残るため、利用者は後で確かめられる。母艦で鳴らさないのは、利用者が母艦の前にいないためである。
- 待つ条件（いまの会話が終わるまで待つ、ミュート中は鳴らさない、など）は母艦で鳴らす場合と同じにする。端末へ送った後の再生の完了は待たない。

## 設定ファイル

ARGOS本体の正規設定ファイルは、プロジェクト直下の `config.yaml` とする。雛形は `config.yaml.example` に置く。別の場所を使う場合は、実プロセスの環境変数 `ARGOS_CONFIG_FILE` でパスを指定する。

設定値の優先順位は、実プロセスの環境変数、`config.yaml`、プログラム既定値の順とする。環境変数名は外部連携と一時上書きの互換性のため維持する。ルートの旧 `.env` は通常起動では読み込まず、`argos-install --migrate-config` または初回インストール時の移行元としてだけ扱う。

スキルのスクリプトとエージェント向けのコマンド（`argos-tool`・`window_layout` など）は、設定を `argos.yaml_config.project_environment()` だけで得る。ARGOS 本体・`argos-tool`・systemd・エージェントの直接実行のどこから呼ばれても、同じ設定で動かすため。

- 設定ファイルは `ARGOS_CONFIG_FILE`、なければ ARGOS のフォルダ（`src/argos` の2つ上）の `config.yaml`。呼び出し元の作業フォルダの `config.yaml` は使わない（エージェントやツール置き場から動かすと、作業フォルダは ARGOS のフォルダとは限らないため）。
- その上に、空でない環境変数を重ねる。空の環境変数は、古い `.env` の空欄が `config.yaml` の設定を打ち消さないよう無視する。
- 設定ファイルを読めなければ、ファイルの場所を添えた `ValueError` にする。スクリプトは、補助の設定（雨雲レーダーの既定の地点など）を除き、操作せずにその旨を返す。
- スクリプトごとに `.env` を探したり、設定ファイルの場所を決めたりしない。

設定は機能別のYAMLマッピングに分ける。複数値と会話スロットは配列で表現する。

ARGOS本体が直接使う設定は`audio`、`ptt`、`tts`、`network`、`runtime`、`location`などの機能別マッピングへ置く。`environment`はスキルや外部スクリプトへそのまま渡す汎用環境変数の互換領域とし、ARGOS本体設定の置き場所には使わない。たとえばSlack通知スキルが使う`SLACK_WEBHOOK_URL`は`environment`へ置く。`environment`の値もARGOSとAgent Runnerから起動する子プロセスへ引き継ぐため、認証情報を含む`config.yaml`の権限は600にする。

```yaml
agent:
  provider: codex
  slots:
    - type: local
      name: Codex
      provider: codex
      cwd: /opt/argos
      voicevox_speaker: 13
      model: default
    - type: remote
      name: 自宅Codex
      url: https://home.example.ts.net
      token: 接続先のARGOS_DASHBOARD_TOKEN
      remote_name: 作業
      remote_provider: codex
remote_argos:
  timeout_seconds: 1800
audio:
  input_devices:
    - default
    - plughw:CARD=USBMic,DEV=0
location:
  provider: remote
  remote:
    url: https://example.invalid/location
```

`argos-install --configure --apply` は対話結果を `config.yaml` へ直接保存する。STT Gateway URLに続いてBearerトークンを必ず確認し、トークン入力は端末へ表示しない。既存の `.env` だけがある場合は既知の項目を階層化し、未分類の項目も `environment` 配下に文字列のまま保存して一度だけ移行する。Bearerトークンを含むため、生成ファイルの権限は600にする。tts-filterやargos-reminderなど、独立プロセスが専用に読む `services/*/.env` は引き続きインストーラーが生成・同期する。

`argos-install --migrate-config` は、プロジェクト直下の `.env` から `config.yaml`を生成する設定移行専用コマンドとする。依存更新、systemd unit生成、サービス再起動は行わない。既存の`config.yaml`がある場合は上書きせずエラーにする。

`agent.slots`は記載順がそのままダッシュボードとPTT切替の順番になる。`type: local`は同じホストのエージェントCLIを使う。`type: remote`は別のARGOSへ接続し、`url`、`remote_name`、`remote_provider`を必須とする。

## 外部仕様

### stt-gateway

`POST /transcribe` に multipart で WAV を送信する。

リクエスト:

- `file`: WAV ファイル（`STT_GATEWAY_USE_OPUS=true` のときは Opus ファイル）
- `language`: 既定値 `ja`
- `Authorization: Bearer <STT_GATEWAY_BEARER_TOKEN>`。トークン未設定時は送信しない。

`STT_GATEWAY_USE_OPUS=true` のときは、録音WAVを ffmpeg で Ogg Opus にエンコードしてから送信し、アップロードサイズを削減する。送信ファイル名は拡張子を `.opus` に、MIME は `audio/opus` にする。ビットレートは `STT_GATEWAY_OPUS_BITRATE`（既定 `24k`）で調整する。stt-gateway 側が Opus 受信に対応している必要がある。既定（`false`）では従来どおり WAV を送る。

レスポンス:

```json
{
  "ok": true,
  "text": "こんにちは",
  "language": "ja",
  "duration": 1.23,
  "latency_ms": 240,
  "model": "large-v3-turbo"
}
```

`STT_GATEWAY_URL` が空の場合は stt-gateway を使わず、faster-whisper でローカル文字起こしを行う。`STT_GATEWAY_URL` が設定済みでも、stt-gateway でエラーが起きた場合はダッシュボードに `stt-gateway` エラーを通知し、その録音を faster-whisper で文字起こしする。faster-whisper が未導入（`uv sync --extra whisper` をしていない）なら、試さずに飛ばし、stt-gateway の失敗（または未設定）と、ローカルも未導入であることをまとめた1つのエラー（`文字起こし` エラー）にする。フォールバックが使えないのに、`stt-gateway` エラーと `faster-whisper が未導入です` エラーを2つ並べない。
文字起こし結果が空文字だった場合は発話をエージェントへ送らず、ログに録音ファイルパスとRMSを出し、ダッシュボード通知に「音声を認識できませんでした。」を表示する。

#### 同じ呼びかけに母艦と端末が反応したとき

母艦とスマホが同じ部屋にあると、1回の「アルゴス」に両方が反応する。母艦がある場所では母艦が答える（`MothershipCalls`・`CalledTurn`）。

- 端末は、「アルゴス」と呼ばれて始まった発話の要求（`/api/terminal/stream` と、その送り直しの `POST /api/terminal/turn`）に、ヘッダー `X-Argos-Wakeword: 1` を付ける。付いていない発話（PTT など）は、母艦の状態にかかわらず端末が答える。
- 送り直しの `POST /api/terminal/turn` は、話してから時間がたって届く。端末は、話し始めと話し終わりが要求を送る何ミリ秒前かを、ヘッダー `X-Argos-Started-Ms-Ago`・`X-Argos-Ended-Ms-Ago` で送り、母艦はその期間で重なりを確かめる。どちらかが無い・数字でないときは、別の呼びかけを捨てないよう、端末が答える。母艦は直近8回の録音を覚えておく。
- 母艦が呼びかけ（追いかけ受付の発話を含む）を受け付けて録音した期間が、端末の発話の開始から終わりまでと少しでも重なれば、同じ呼びかけとみなす。検知しただけで受け付けなかったもの（マイクOFF・考え中など）は数えない。数えると、どちらも答えなくなるため。
- 端末が答えると決まるまでは、母艦の状態表示も、音声を鳴らす端末も変えない。先に「録音中」にすると、母艦が同じ呼びかけを受け付けなくなるため。重なっている間は、端末へ相槌を送らない。
- 端末の発話が終わったら、次のように決める。

| 母艦の聞き取り | 端末の発話 |
|---|---|
| 重なっていない | 待たずに、端末が答える |
| 用件まで聞き取れた | 捨てる。`/stream` は `superseded` イベント、`POST` は 409 を返す |
| 文字に「アルゴス」が無い・自分への話しかけではないと判断した | 同じく捨てる。端末には話しかけかを確かめる仕組みが無く、母艦が無視した会話に答えてしまうため |
| 空だった・「アルゴス」しか聞き取れなかった・失敗した・途中でマイクをOFFにした | 端末が答える |
| 10秒待っても決まらない | 捨てる（母艦がまだ聞いているため） |

- 端末が答えると決まった発話も、母艦のウェイクワードと同じ確かめ（`wakeword.verify`。`wakeword` なら文字に呼びかけがあるか、`intent` ならあわせて ARGOS への話しかけか）を通ったときだけ会話へ渡す（`CallAcceptance`）。端末のウェイクワードも、テレビや家族の会話に誤って反応するため。渡す本文からは、母艦と同じく先頭の呼びかけを除く。
- 確かめを通らなかった発話は、エージェントにも母艦の画面にも渡さず、声の出力先も変えない。端末には、空の `done`（`{"text": ""}`）を返す。エラー音を鳴らさずに待機へ戻させるため。`/stream` と送り直しの `POST /api/terminal/turn` で同じに扱う。
- 本人確認のロックや、受け取り済みの発話 ID の確かめは、呼びかけの確かめを通った後に行う。

#### 端末からのストリーミング（WebSocket `/api/terminal/stream`）

車の argos-android の PTT でも、母艦のマイクと同じように、話している最中の相槌と、stt-gateway が作る最初の返事を使えるようにする。`POST /api/terminal/turn` は録音を離してからまとめて受け取るため、どちらも使えない。

- 母艦のダッシュボードのサーバー（`ThreadingHTTPServer`）で、`Upgrade: websocket` の要求だけを WebSocket に切り替える。切り替えは `websockets` の sans-I/O の `ServerProtocol` で行い、別のポートや別のサーバーは立てない。Tailscale Serve（HTTPS）の後ろでも、そのまま通る。
- 認証は `Authorization: Bearer <ARGOS_DASHBOARD_TOKEN>`。ブラウザの WebSocket はヘッダーを付けられないが、今はアプリだけが使うため、URL のクエリでトークンを受け取ることはしない。認証できなければ、切り替えずに 401 を返す。
- 1 回の PTT で 1 本の接続を張り、返事を返し終えたら閉じる。

端末から送るもの:

| 種類 | 形式 | 内容 |
|---|---|---|
| 発話の開始 | テキスト（JSON） | `{"type": "start", "turn_id": "...", "name": "...", "provider": "...", "audio": "opus"}`。`turn_id` は端末が発話ごとに作る ID（1〜64 文字の英数字と `-`）。`name` と `provider` は省略できる（`POST /api/terminal/turn` のクエリと同じ規則）。`audio` は返事の音声の形式で、`opus` なら `X-Argos-Audio: opus` と同じ。省略時は WAV |
| 音声 | バイナリ | Opus の生パケット 1 つ（モノラル、20ms）。母艦は作り直さず、そのまま stt-gateway へ送る |
| 発話の終了 | テキスト（JSON） | `{"type": "end"}` |
| 取り消し | テキスト（JSON） | `{"type": "cancel"}`。エージェントへは何も渡さずに閉じる |

母艦から返すもの（テキストの JSON。`event` と中身は `POST /api/terminal/turn` の SSE と同じ。違うものだけ書く）:

| `event` | 内容 |
|---|---|
| `started` | `{"backchannel": true}`。stt-gateway が受け付けた。`backchannel` は相槌を出せるか |
| `backchannel` | `{"text": "うん", "offset_ms": 2340, "format": "wav", "data": "<base64>"}`。話している最中の相槌。`offset_ms` は stt-gateway が返す、発話の先頭からの音声上の位置。端末は、自分が録っている位置より遅れすぎた相槌を鳴らさない。母艦のスピーカーでは鳴らさない |
| `transcript`・`progress`・`text`・`audio`・`done`・`error` | SSE と同じ。`X-Argos-Wakeword: 1` を付けた発話が呼びかけの確かめを通らなかったときは、`transcript` を送らずに空の `done` を送って閉じる。`progress` の最初の 1 回は、stt-gateway が作った最初の返事（`ack`）を使う。届かなければ、これまでの決まった文言にする |
| `superseded` | `{"message": "ARGOS 本体が答えます"}`。同じ呼びかけに母艦が答えるため、端末の発話を捨てた。`X-Argos-Wakeword: 1` を付けた発話にだけ、`transcript` の代わりに送って閉じる |
| `error`（`code: "stt_unavailable"`） | stt-gateway につながらない・文字起こしを得られない。`transcript` より前にだけ送る。端末は録音を `POST /api/terminal/turn` で送り直す |

- `start` を受けたら、母艦の状態を「録音中」（`listening`）にする（「アルゴス」で始まった発話を除く）。母艦の画面や、ほかの Web の画面にも出る。`end` で「文字起こし中」に、その後はこれまでの端末ターンと同じに進む。
- stt-gateway へは、母艦のマイクと同じ `start` の指定（`ack`・`backchannel` の文言・間隔）を送る。相槌を見送る割合（`stt.backchannel_skip_rate`）と音量（`stt.backchannel_volume`）も、母艦のマイクと同じ値を使う。相槌の音声は母艦で合成し（文言と話者ごとに使い回す）、端末へ送る。
- `transcript` の後は、`POST /api/terminal/turn` に文字を送ったときと同じ処理（本人確認・スロットへの記録・エージェント・TTS）に入る。
- 接続が切れたら、stt-gateway への発話も閉じ、母艦の状態を元に戻す。エージェントへは何も渡さない。`end` から 30 秒たっても `transcript` が届かなければ、`error`（`stt_unavailable`）を返して閉じる。
- `STT_GATEWAY_STREAM` が無効、または `STT_GATEWAY_URL` が空のときは、`start` を受けた直後に `error`（`stt_unavailable`）を返す。
- LTE で回線が止まっても、WebSocket（TCP）なのでパケットが抜けたり入れ替わったりはしない。遅れて届くだけなので、母艦はそのまま stt-gateway へ流す。
- 時間切れ: 接続から 10 秒以内に `start` が来なければ閉じる。`start` から `end` までの間に 30 秒何も届かなければ、発話を閉じて母艦の状態を元に戻す（家の画面が「録音中」のまま残らないようにする）。
- 送り直しの重複を防ぐ: `transcript` を返す時点で、その `turn_id` を「受け取り済み」として覚える（直近 200 件）。端末が送り直しの `POST /api/terminal/turn` にヘッダー `X-Argos-Turn-Id` で同じ ID を付けたとき、受け取り済みなら処理せず `409 Conflict` を返す（ID は英数字とハイフンで 64 文字まで。形が違えば `400`）。逆に、先に送り直しで受け取った ID が後からストリーミングで文字起こしまで進んだときは、エージェントへ渡さず `error`（`code: "duplicate"`）で閉じる。

#### ストリーミング（WebSocket `/stream`）

`STT_GATEWAY_STREAM=true`（`stt.stream: true`）のときは、PTTとウェイクワードの録音を、録りながら stt-gateway の WebSocket `/stream` へ送る。話している最中の相槌（`backchannel`）と、文字起こしの後の最初の返事（`ack`）を受け取るため。`/stream` の仕様は stt-gateway の基本設計（2.4）に従う。端末（PiZero・ブラウザ）からの音声ターンは、WAVがまとめて届くため対象外で、従来どおり `POST /transcribe` を使う。

- 接続先は `STT_GATEWAY_URL` の `http`/`https` を `ws`/`wss` に替えた `<URL>/stream`。認証は `/transcribe` と同じ `Authorization: Bearer <STT_GATEWAY_BEARER_TOKEN>` ヘッダ（トークン未設定時は付けない）。
- 発話ごとに1本の接続を張る。録音開始で接続し、`{"type":"start","encoding":"opus","language":<STT_GATEWAY_LANGUAGE>,"ack":...,"backchannel":...}` を送る。つながるまでの音声はためておき、つながったら送る。
- `start` の `ack` と `backchannel` は、stt-gateway の「発話ごとの指定」（2026-11-15 追加）。`backchannel` は `phrases`（`STT_GATEWAY_BACKCHANNEL_PHRASES`、既定「そっか・なるほど・うん」）、`min_interval_ms`（`STT_GATEWAY_BACKCHANNEL_MIN_INTERVAL_MS`、既定1500）、`silence_ms`（`STT_GATEWAY_BACKCHANNEL_SILENCE_MS`、0〜2000、0なら送らない）だけを送る。stt-gateway は、この3つ以外（`threshold`・`timing`・`phrases_by_kind` など）を `invalid_message` で拒否し、その発話は始まらない。文言は stt-gateway の上限（1〜10個、1つ20文字まで）に収まるよう、設定の読み込み時にそろえる。
- `ack` は、ARGOS向けの返事の作り方（下の「最初の返事」）。`ARGOS_AGENT_PROGRESS_VOICE=false` のときは `"ack": false` を送り、返事を作らせない。
- `start` が受け付けられず、`started` より前に `invalid_message` が届いたときは、その発話は始まらない。`transcript` を待たずに失敗とし、録音ファイルでの文字起こしに切り替える。
- 音声は Opus の生パケット（コンテナなし、モノラル、20ms）。PyAV（libopus）でエンコードする。ビットレートは `STT_GATEWAY_OPUS_BITRATE`。録音のサンプリングレートが libopus の対応値（8/12/16/24/48kHz）以外のときは16kHzに変換する。
- 録音終了で残りの音声と `{"type":"end"}` を送り、`transcript` を待つ（30秒まで）。`ack` を受け取るか、待ち時間を過ぎたら接続を閉じる。
- 録りながら音声を渡せるのは共有マイク入力（`StreamRecorder`）だけのため、ストリーミング有効時はウェイクワードが無効でも共有マイク入力を使う。このときは常時聞く処理が無いため、購読者（PTTの録音）がいなくなったら arecord を止め、次の録音で開き直す（`stop_when_idle`）。マイクを開くのはPTTの録音中だけで、マイクを外したままでも開き直しの失敗ログは出続けない。ウェイクワード有効時は、従来どおり開いたままにする。
- ウェイクワード後の録音は、検知より前の先読み分（`ARGOS_WAKEWORD_PRE_ROLL_SECONDS`）も送る。文字起こしにウェイクワードが含まれるため、従来どおり呼びかけの確認と除去ができる。先読み分の位置に届いた相槌は鳴らさない。
- 録音ファイルも従来どおり保存する。接続できない、`transcript` が届かない、`transcribe_failed` などで文字起こしを得られない場合は、ダッシュボードに `stt-gateway（ストリーミング）` エラーを通知し、その録音ファイルで `POST /transcribe`（さらに失敗すれば faster-whisper）に切り替える。
- キャンセル、マイクOFF、終了のときは、送りかけの発話を閉じる。

相槌（`backchannel`）:

- 相槌のタイミングは stt-gateway が決める。Silero VAD で無音が続いたところ（既定90ms、`silence_ms` で変更可）を候補にし、区切りらしさの判定や、新しく1秒以上話したかなどで出すかどうかを決める。文言は `phrases` を順に回す。
- 経緯（2026-11-15〜16）：相槌モデル（MaAI）の確率でタイミングを決める方式では、ARGOS のマイクの音だと相槌がすべて話の途中（息継ぎ）に出てかぶった。話の種類（Kev-0.8B、14種類）で文言を選ぶ方式も試したが、ARGOS での話し方はほぼ「うん」で足り、種類の判定が相槌を消したり合わない文言を選んだりしたため、stt-gateway 側でどちらも外した。ARGOS からも、しきい値（`threshold`）・タイミングの方式（`timing`）・種類別の文言（`phrases_by_kind`）の設定を外した。
- 届いた相槌のうち `STT_GATEWAY_BACKCHANNEL_SKIP_RATE`（0〜1、既定0.25）の割合を、鳴らさずに見送る。人は相槌を打てるところで毎回打つわけではなく、毎回打つと機械っぽく聞こえたため。見送った相槌はログに出す。
- 相槌の文言は、起動時に全スロットの話者（現在の話者・既定の話者も含む）で事前合成する。
- 録音を止めずに、VOICEVOX（失敗時はKokoro）で合成した相槌を鳴らす。音量は読み上げ音量に `STT_GATEWAY_BACKCHANNEL_VOLUME`（0〜1、既定0.5）を掛けたもの。0なら鳴らさない。
- 話し始め（ウェイクワードの先読み分を除いた、送った音声の先頭）から `STT_GATEWAY_BACKCHANNEL_START_DELAY_MS`（既定2000ms）までの位置に届いた相槌は鳴らさない。話し始めた直後の相槌は割り込みに聞こえたため。マイクの音量（RMS）は使わない。車内ではロードノイズで音量が高く、話しているかの判断に使えないため。
- 相槌の文言は、VOICEVOXの3人の話者（四国めたん・春日部つむぎ・†聖騎士 紅桜†）で聞き比べて決めた（2026-11-15）。「うんうん」は1語として低→高→低と読まれ「う～ん」に聞こえ、「へえ」は上がって下がる抑揚が強く、「ええ」は不自然で、「そうなんだ」は長く、話者によって抑揚が不自然だった。`audio_query` の音の高さや間を書き換える方法も試したが、元の読み方より聞き取りにくくなったため使わない。「うん。」のように句点を付けても、1文だけでは読み方は変わらない。
- 鳴らすのは、ダッシュボードの状態が録音中（`listening`/`auth_listening`）で、ほかの音を鳴らしておらず、ミュート・他アプリ優先の保留中でないときだけ。前の相槌を鳴らしている間に届いた相槌は捨てる。
- 合成した相槌は話者ごとにメモリへ覚える。stt-gateway へ送る文言（`STT_GATEWAY_BACKCHANNEL_PHRASES`）は起動時に合成しておく。
- スピーカーの相槌をマイクが拾うと、文字起こしや、ウェイクワード後の発話終了の判定（VAD）に影響することがある。エコーキャンセルの無い環境では、音量を下げるか0にする。

相槌の調査:

- 届いた相槌はすべて、文言・位置（`offset_ms`）・確率（届いた場合）・遅れ・扱い（`delivered` 鳴らす側へ渡した、`pre_roll` 先読み分、`too_early` 話し始めてすぐ、`after_end` 録音終了後、`empty` 文言なし）をログ（`相槌を受信:`）に出す。遅れは、届いた時点で送り終えていた音声の長さから位置を引いたもので、話してから届くまでの時間の目安。
- 鳴らさなかったときは理由（ミュート中、ほかの音を再生中、録音中ではない、前の相槌を再生中など）を、鳴らしたときは受け取ってから再生を始めるまでの時間と、合成済みだったかをログに出す。
- `STT_GATEWAY_DEBUG_RECORDING_DIR`（`stt.debug_recording_dir`）を指定したときだけ、ストリーミングで送った発話の録音（WAV）と記録（JSON）を同じ名前で保存する。記録には、送った音声の長さ、発話の開始位置（`live_from_ms`）、文字起こし、最初の返事、失敗の内容、相槌を使えたか、届いた相槌の一覧、WAVの先頭に足した無音の長さ（`wav_leading_silence_ms`。PTTは200ms、ウェイクワードは0）を入れる。利用者の声が残るため既定では保存しない。保存先は権限700、ファイルは600にし、新しい50件だけ残す。

最初の返事（`ack`）:

- ARGOSでは、最初の返事の後にエージェントの本回答が続く。stt-gateway の既定のプロンプトは相手の言葉を繰り返してよいとしているため、「違和感あるんだね。」の後に本回答が「しっくりこないんだね。」と同じ受け止めを繰り返したり、「どうだった？」と聞き返した後に別の本回答が始まったりして不自然だった。そこで `start` の `ack` で、ARGOS向けのプロンプトを送る。
  - 以前は stt-gateway の README の推奨どおり、中身のない「つなぎ」の一言にしていた。しかし最初の返事のモデルを `gemma4:e4b` にすると「なるほどね。」に偏り（実機の発話206件中87件）、これから取りかかる感じが出なかった。そこで2026-11-22に、話の種類で言い方を変える版（stt-gateway 側の検証での `always_varied` 案）に変えた。同じ206件で、取りかかる系の返事は106件から約195件に、返事の種類は31から100に増え、固定の文言への差し替えと聞き返しは0件だった（p50 約133ms）。
  - `system_prompt`：会話の聞き手で、返事の後に別の担当がきちんと答える。答えを知らないので質問や依頼には答えず、これから取りかかることだけを一言で伝える。質問（どう？・なに？・どうやるの？など）なら「調べるね。」、作業の依頼なら「やってみるね。」、困りごとや不具合なら「見てみるね。」、相談や雑談なら「考えるね。」、あいさつにだけはあいさつで返す。何をするかの中身は言わず、この4つの言い方だけで返す。相手の言葉は繰り返さず、聞き返さない。日本語で、10文字以内、くだけた口調、1文。
  - 作業の中身を言わせないのは、言い方を変える案のままだと「なるほど、じゃあ電源切るね。」のように具体的な作業を約束することがあったため。実際の作業はエージェントが行い、断ったり失敗したりすると返事と食い違う。小型のLLMは禁止として書いた言葉に引っ張られる（下記 2026-11-15）ので、禁止する動詞は並べず、使う4つの言い方を示す。
  - 書き出し（「じゃあ、」など）はモデルに作らせず、ARGOSが付ける（`AckOpenerPicker`。文字起こしのクライアントが1つ持ち、発話をまたいで直前の書き出しを覚える）。2026-11-22 の初版（書き出しもモデルに作らせ、例8組）は、p50 が 95ms→141ms と約45ms遅くなった。内訳は入力の増加（+193トークン、約+23ms）と出力の増加（+3トークン、約+28ms）がほぼ半々で、出力1トークンは入力の約75トークン分重い。さらに、リクエストごとに独立しているため「毎回同じにしない」という指示が効かず、書き出しが「じゃあ」に偏り（206件中122件）、「じゃあ、やってみるね。」が94件（46%）になった。
  - ARGOSは、取りかかる言い方（「調べる」「やってみる」「見てみる」「考える」「探してみる」「確認してみる」＋「ね」）だけの返事に、「えっと、」「じゃあ、」「うん、」「よし、」または書き出しなしのうち、直前と違うものをランダムに付ける。あいさつ、stt-gateway の固定の文言、すでに書き出しのある返事、それ以外の返事には付けない。
  - `examples`：種類ごとに1組の5組（「拡大表示ってどうやって実装してるの」→「調べるね。」、「近くのガソリンスタンド探してくれる」→「やってみるね。」、「なんか画面が固まってるんだけど」→「見てみるね。」、「ミニゲームとか作ったら面白いかな」→「考えるね。」、「お疲れさま、今日はもういいよ」→「お疲れさま！」）。初版では「やってみるね」の例が2組あり、質問にも「やってみるね」と返しがちだった（質問94件中38件）ため1組にし、質問の例は「どうやって〜の」の聞き方にした。
  - 初版の効果（e4b、206件）：取りかかる系の返事は104件→203件、固定の文言への差し替えと聞き返しは0件のまま。
  - `fallback_text`：「えっと、ちょっと待ってね。」（LLMが時間切れなどのとき stt-gateway が返す）。
  - 「聞き手」「答えを知らない」「日本語で」は外さない。外すと、小型のLLMが質問に答えて事実でない内容を言い切ったり、日本語以外で返したりする（stt-gateway の変更履歴 2026-11-15）。
  - 2026-11-15 に実機の発話7件（`gemma4:e2b`）で、「わかった」「なるほどね」のような話を終える言い方を禁じる版と、「見てみるね」「考えるね」のように、これからすることで終えるよう指示する版を試した。どちらも当時の推奨より悪く、7件中4〜6件が「わかった」「なるほどね」になった（小型のLLMは、禁止として書いた言葉に引っ張られる）。2026-11-22 の版は、後で別の担当が答えることと話の種類ごとの言い方を例とともに示す点が異なり、e4b では上記のとおり改善した。
- 音声で話す指示（「ARGOS から届く依頼の回答は読み上げられることが多いので、要点だけを短く話し、細かい内容は画面に出す。ARGOS が先に短い返事をしていることがあるので、受け止めや相槌から始めず本題から話す」）は、依頼の文には付けず、エージェントの起動時に渡す（`services/agent/voice_hint.py`）。
  - 依頼の文に毎回付けると、会話の履歴が汚れ、コンテキストも使い、tmux の画面にもそのまま出るため。システム指示は、長い会話が要約されても残る。
  - Claude（CLI）: 呼び出しのたびに `--append-system-prompt` で渡す。tmux の常駐は、起動時の `--append-system-prompt` に足す。
  - Codex: `-c developer_instructions=…` で渡す（CLI は呼び出しのたび、tmux の常駐は起動時）。Codex は会話を始めたときの指示を続きの会話でも使い、あとから付けた指示は効かない。そのため、すでに続いている会話には、次に新しく会話を始めたときから効く。
  - Antigravity: システム指示を渡す引数がないため、指示を書いたカスタムエージェント（`~/.gemini/config/agents/argos-voice/agent.md`、ARGOS が書き出す）を `--agent argos-voice` で選ぶ（CLI・常駐・tmux）。定義には、使えるツール（`tools`。コマンドの実行、ファイルの読み書き、Web検索など）を必ず並べる。省くと agy が読み取り中心の数個だけに絞り、スキルを実行できなくなるため。エージェントも会話を始めたときに決まるため、続いている会話には次の新しい会話から効く。スロットの `extra_args` で `--agent` を指定していれば、ARGOS からは付けない。
  - Hermes: 指示を渡す引数を確かめていないため、依頼の末尾に指示を付ける。
  - どのエージェントも、指示は会話ごとに決まり、ターンごとに付け外しできない（2026-12-28 に Claude・Codex・Antigravity で確かめた）。そのため、文字で送ったターンにも同じ指示が効き、短めに答える。
  - 「本題から話す」を入れるのは、最初の返事（stt-gateway の `ack`）を読み上げたあと、本回答が「うん、〜なんだね」と同じ受け止めを繰り返し、返事が2回続くのを防ぐため。同じ7件を Codex で比べると、指示なしでは受け止めから始まることが多く、指示ありでは7件中5件で受け止めから始まらなくなった。指示に返事の言葉そのものは書かない。書いた版では、7件中2件で、エージェントがその言葉の良し悪しを語り始めた。

- 文字起こし結果をエージェントへ渡す処理で、進捗音声の開始メッセージに `ack` を使う。`transcript` の後、`STT_GATEWAY_ACK_TIMEOUT_SECONDS`（既定1.5秒）まで待つ。来なければ、従来どおり相槌 API（`POST /select`）または候補から選ぶ。
- `ARGOS_AGENT_PROGRESS_VOICE=false` のときは、`ack` も読み上げない。

faster-whisper は `ARGOS_WHISPER_MODEL_SIZE`、`ARGOS_WHISPER_DEVICE`、`ARGOS_WHISPER_COMPUTE_TYPE` で調整する。既定モデルは `small`。faster-whisper を使う環境では `uv sync --extra whisper` を実行する。

### tts-filter

`POST /normalize` に JSON を送信する。

ヘッダー:

- `Authorization: Bearer <TTS_FILTER_BEARER_TOKEN>`
- `Content-Type: application/json`

リクエスト:

```json
{"text": "README.md と LLM"}
```

レスポンス:

```json
{"normalized": "リードミー エムディー と エルエルエム"}
```

ARGOS本体は読み上げ文をローカル補正せず、tts-filter へそのまま渡す。読み上げ辞書や読み間違い補正は tts-filter 側で管理する。tts-filter に接続できない場合は、元のテキストをそのまま返す。
`argos-install --apply` または `--update` は、ARGOS本体の `config.yaml` と `services/tts-filter/.env` の `TTS_FILTER_BEARER_TOKEN` を同じ値に揃える。両方が未設定または `change-me` の場合はランダムなトークンを生成する。Bearerトークンを含む設定ファイルは、インストーラーが所有者のみ読み書き可能（600）へ権限を絞る。

### VOICEVOX

VOICEVOX Engine は次の順で呼び出す。

1. `POST /audio_query?text=<text>&speaker=<speaker>`
2. `POST /synthesis?speaker=<speaker>`

`audio_query` の JSON に `outputSamplingRate` と `VOICEVOX_SPEED_SCALE` で指定した `speedScale` を設定してから `synthesis` に渡す。

`VOICEVOX_BEARER_TOKEN` が設定されている場合は、`audio_query` と `synthesis` の両方へ `Authorization: Bearer <token>` を付ける。未設定の場合は認証ヘッダーを送らない。

`VOICEVOX_ACCEPT_OPUS=true` のときは、`synthesis` のリクエストに `Accept: audio/opus` を付ける。素の VOICEVOX Engine は Opus 非対応のため、これは Opus 対応ラッパーを前提とする（ラッパーが `Accept` を見て Ogg Opus を返す）。レスポンスの `Content-Type` に `opus` を含む場合は ffmpeg で WAV へデコードしてから再生へ渡す。WAV が返った場合はそのまま再生するため、既定（`false`）や非対応エンジンでもフォールバックが効く。

`VOICEVOX_URL` が空の場合は VOICEVOX を使わず、Kokoro TTS で日本語音声を生成する。`VOICEVOX_URL` が設定済みでも、`audio_query` または `synthesis` でエラーが起きた場合はダッシュボードに `VOICEVOX` エラーを通知し、その発話を Kokoro TTS で読み上げる。Kokoro が未導入（`uv sync --extra kokoro` をしていない）なら、試さずに飛ばし、VOICEVOX の失敗（または未設定）と、ローカルも未導入であることをまとめた1つのエラー（`音声合成` エラー）にする。この場合は声を作れないので、下の「通知の読み上げ」の保存音声か警告音で知らせる。

Kokoro TTS は `ARGOS_KOKORO_VOICE`、`ARGOS_KOKORO_SPEED`、`ARGOS_KOKORO_REPO_ID`、`ARGOS_KOKORO_SAMPLE_RATE` で調整する。Kokoro を使う環境では `uv sync --extra kokoro` を実行し、必要に応じて `uv run python -m unidic download` で日本語辞書を用意する。

### TTSキャッシュ

ARGOS は短い読み上げ文の合成結果をWAVファイルとしてローカルにキャッシュする。既定では30文字以下を `cache/tts` に保存し、同じテキストとVOICEVOX話者IDの組み合わせを再利用する。上限容量は `ARGOS_TTS_CACHE_MAX_SIZE_MB` で制御し、超過時は最終アクセス時刻が古いファイルから削除する。

設定は `ARGOS_TTS_CACHE_ENABLED`、`ARGOS_TTS_CACHE_MAX_CHARS`、`ARGOS_TTS_CACHE_MAX_SIZE_MB`、`ARGOS_TTS_CACHE_DIR` で変更できる。VOICEVOX失敗時にKokoroへフォールバックした音声も、同じキーでキャッシュする。

### ST7789 LCD

`ARGOS_LCD_ENABLED=true` の場合、ARGOS は読み上げる文を ST7789 LCD にも表示する。物理解像度は既定で 76x284 とし、横向き表示になるよう描画内容を90度回転して転送する。日本語フォントは IPA Gothic、IPA P Gothic、IPAex Gothic の順に探し、`ARGOS_LCD_FONT_PATH` が指定されている場合はそれを優先する。IPA系フォントが見つからない場合、LCD表示だけを無効化する。夜間でも明るくなりすぎないよう、ST7789 の色反転を無効にして黒背景に白文字で表示する。

HDMIダッシュボードは、現在の状態、現在のエージェントスロット名、provider、Wi-Fi接続状態、会話履歴、通知を表示する。PTT短押しで録音を破棄した場合や、PTTダブルクリックでスロットを切り替えた場合は、認証状態に応じて表示を待機中またはロック中へ戻し、録音中表示を残さない。本人確認が必要なロック中にPTTを押した場合は、通常の録音中ではなく「本人確認録音中」と表示し、PTT解放後は「本人確認中」と表示する。これにより、発話が本人確認用であることと、PTT入力が認識されたことを画面上でも示す。

USB・Bluetoothのキー入力は`ptt.devices`の製品ID別プロファイルを`ProfileInput`が監視する。`media_knob`・`media_ptt`の既定割り当てへ、キーごとの操作・音量幅・連打抑止を上書きできる。同製品2台の識別は対象外。複合機器の関連eventノードをまとめて扱い、旧BluetoothのMAC指定と重なる場合は新設定が優先される。旧USBノブ設定も内部で共通プロファイルへ変換する。GPIOは従来の入力を維持する。新設定はlabwcへ全キーボード共通の抑止を追加せず、必要ならeventノード単位の独占を明示指定する。詳細・制限は`docs/input_devices.md`。

旧USBメディアノブ設定（`ptt.knob_device`）は共通入力の`media_knob`プロファイルへ変換する。既定の`KEY_MUTE`は押下ごとに録音開始／停止・送信を切り替え、0.3秒以内の重複を抑止する。音量は±5、スロット切替は回転が0.8秒止まるまで次を抑止する。音量の保存は最後の操作から1秒後にまとめ、終了時も保存待ちを反映する。押し込みと解放をまとめて送る機器では長押しPTTを使わず、切替式を選ぶ。入力の監視は共通の`ProfileInput`だけが行う。

Bluetoothメディアボタンの入力デバイスを開けた状態を接続、読み取り終了を切断として扱い、変化が0.7秒続いた場合だけ接続は上昇、切断は下降する短い2音を出す。起動から3秒以内と前回通知から1.5秒以内の変化は無音とし、未設定時は監視も通知もしない。再生は既存AudioPlayerへ渡し、ミュート・録音・他アプリ優先中は省く。Bluetoothスピーカー自体の切断を知らせるものではない。

ダッシュボードのBluetooth機器種別表示は接続音とは独立している。ダッシュボード稼働中は5秒ごとに `bluetoothctl devices Connected` と各機器の `Icon` を取得し、キーボード・マウス・ヘッドホン・スピーカー・その他へ分類する。同種は1個にまとめ、接続機器がない場合は表示を消す。機器名やMACアドレスはダッシュボード状態へ渡さない。これはBlueZの接続状態を示すだけで、音声出力先や入力デバイスの利用可否は保証しない。

設定モーダルは画面の高さを超えないよう上限を設け、見出しと「閉じる」を固定したまま、項目の部分だけを縦にスクロールする（縦幅の狭い画面でも、下の項目まで操作できるようにする）。設定モーダルの画面レイアウト選択は通常、SP、Gridに対応する。Gridを選択すると次回のルート表示を`/grid`へ遷移させる。Grid画面の設定ボタンは設定画面を開き、設定画面の戻るリンクからGridへ復帰できる。

### LLM エージェント

ARGOS 本体は `AgentClient` インターフェース越しにLLMエージェントへ発話を送る。`codex`、`antigravity`、`hermes`、`claude`をローカルproviderとして利用できる。別のARGOSへ接続するスロットは内部的に`remote` providerとして扱う。未対応のプロバイダーが指定された場合は起動時にエラーにする。

ローカルスロットは共通項目として`command`と`extra_args`を任意指定できる。指定時はprovider全体の実行コマンド・追加引数より優先し、未指定時は従来のprovider設定へフォールバックする。これにより同じprovider内で通常CLIと互換ゲートウェイ用ラッパーを併用する。ラッパー固有の環境変数やクレデンシャルはARGOS設定へ展開せず、ラッパーが`~/.config/`配下から読み込む。

Codex、Antigravity、Hermes、将来の別エージェントはこの層の実装として追加する。常駐プロセスが必要なエージェントは、今後 `AgentClient` の実装内でプロセス維持や別通信方式を扱い、ARGOS 本体のSTT、TTS、認証、ダッシュボード処理からは隠蔽する。

`ARGOS_AGENT_RUNNER_URL` が設定されている場合、ARGOS 本体は Codex、Antigravity、Hermes を直接起動せず、Agent Runner HTTP APIへジョブを作成する。Runnerは `argos-agent-runner` コマンドで別プロセスとして起動し、`ARGOS_AGENT_RUNNER_HOST`、`ARGOS_AGENT_RUNNER_PORT` で待ち受ける。更新系APIは `ARGOS_AGENT_RUNNER_TOKEN` によるBearer認証に対応する。

Agent Runner はジョブごとに `ARGOS_AGENT_RUNNER_STATE_DIR/jobs/<job_id>/` を作成し、`job.json`、`prompt.txt`、`output.txt`、`result.txt`、`error.txt` を保存する。ジョブ状態は `queued`、`running`、`completed`、`delivered`、`failed`、`failed_delivered`、`cancelled` を使い、処理完了とARGOS本体への配信済み状態を分ける。`job.json` の `response_target` は応答先を表し、既定の `local` と遠隔端末向けの `terminal` を使う。これにより、ARGOS本体が再起動してもRunner側の実行結果を後から確認でき、配信済み結果を起動のたびに繰り返し読み上げる事故を避ける。旧ジョブに同項目がない場合は `local` として扱う。

`output.txt` は実行中も逐次flushされ、`GET /api/jobs/<job_id>` のレスポンスに `output` フィールドとして含まれる。ARGOS本体側の `RunnerAgentClient.ask_stream` は0.2秒ごとにポーリングし、前回までに受け取った `output` との差分だけを読み上げ用チャンクとして返す。これにより、Runner経由でもCLI側のトークン単位ストリーミングをほぼそのまま中継できる。

同一スロット（同じ会話セッション）で現在のRunnerプロセスが `running`/`queued` 状態のジョブを実行中の場合、`AgentRunner.start_job` は新規ジョブを作らず `409 Conflict` を返す。既存ジョブを返してしまうと、新しいユーザー発話が古いジョブに吸収されて失われるため、競合として明示的に失敗させる。ARGOS本体からのHTTPリクエストが一時的なタイムアウトで失敗しても、Runner側のジョブ自体はバックグラウンドスレッドで動き続けているため、同じ会話セッションへ`claude --resume`等のCLIプロセスを複数同時に走らせない。

ARGOS本体へ届け終わったジョブ（`delivered_to_argos` が真で、`queued`/`running` 以外）の記録は、どこからも読まれない（会話の履歴はARGOS本体が別に保存する）ため、届けてから `runner.job_retention_days`（`ARGOS_AGENT_RUNNER_JOB_RETENTION_DAYS`、既定7日、0以下なら消さない）たったら、ジョブのディレクトリごと消す（`AgentJobStore.prune_delivered`）。Runnerの起動時に1回と、そのあと1時間ごとに行う。実行中・未配信のジョブと、状態を読めないディレクトリには触らない。消さないと、ジョブを探すたびに全件を読むため、記録が増えるほど遅くなり、依頼内容と返事もたまり続ける。

Runner起動時に状態ディレクトリへ `running`/`queued` のジョブが残っている場合、それらは前回Runnerプロセスの再起動や異常終了で実行スレッドを失った中断ジョブとして `failed` に更新する。これにより、古い `running` 状態が永続化されたまま新しい発話を塞ぎ続ける事故を避ける。また `RunnerAgentClient` のポーリングは、Raspberry Pi側の一時的な負荷などでHTTPリクエストが失敗しても連続10回までは諦めずに再試行し、ジョブ自体が生きていれば応答取得失敗として扱わない。

ローカルAgent Runnerの完了待ちは時間上限を設けず、ジョブ状態が完了・失敗になるまで継続する。別ARGOSへTerminal APIで接続する場合だけ、`remote_argos.timeout_seconds`をSSEの無通信読取タイムアウトとして使う。既定は1800秒とし、0以下なら読取タイムアウトを設けない。接続確立は設定値にかかわらず5秒で打ち切る。

初期版のRunnerクライアントは、ジョブ完了までポーリングして最終結果をARGOS本体へ返す。ARGOS本体は起動中、Runnerの未配信完了ジョブを定期的に確認し、見つけた結果を該当スロットの会話履歴へ追加し、通知を出してから配信済みにする。通常の応答処理と未配信回収が同じ完了ジョブを同時に反映しないよう、Runnerはジョブ作成元を `delivery_owner` として保存し、期限付きの配信権を管理する。通常処理のポーリングで期限を更新し、未配信回収は `POST /api/jobs/claim` により期限切れジョブをRunner上で原子的に取得した場合だけ反映する。ARGOSが異常終了した場合も期限後には別インスタンスが回収できる。回収した結果が現在スロットなら自動で読み上げ、別スロットなら未読表示にしてスロット切替時に読み上げる。ただし `response_target=terminal` のジョブは、端末接続が途中で切れても完成回答を確認できるよう母艦の会話履歴と通知へ反映する一方、母艦TTSへは流さない。共通システムプロンプトを付与するラッパーは、Runnerの未配信回収APIを実クライアントへ透過的に委譲し、本体再起動後の結果回収を妨げない。通常のTTSキャンセルやスロット切替ではRunnerジョブを停止しない。明示的なジョブキャンセルAPIは今後の拡張点とする。セッションリセットは `POST /api/slots/reset` で現在スロットの保存済みセッションIDをRunner側から削除する。

進捗音声のため別スレッドで応答を読むWeb音声ターンでは、Runner完了だけでは配信済みにせず、SSEの`done`イベントをブラウザへ書き込んだ後に配信済みとする。書き込み前に接続が切れたジョブは未配信回収の対象に残す。切断前までの表示が完成結果の接頭辞なら、回収時に既存メッセージを補完して重複表示を避ける。

### 高速振り分けとツール置き場

地図を出す・拡大するのような、ツールで片付く発話のたびにエージェント（Claude、Codex、agy）がスキルを読んで実行すると、数十秒かかる。そこで、文字起こしの後に、ローカルの軽量LLMとベクトル検索で「どのツールで片付くか」を判断し、片付く発話はエージェントを呼ばずにARGOSがその場で実行する（`argos.router`）。

- 判断は次の順に進める。どこかで決まらなければ、その時点でエージェントへ渡す。全体の待ち時間は `router.timeout_seconds`（既定1.5秒）までで、段階ごとではなく合計にかかる。
  1. **候補を絞る**（`tool_index.py`）：発話を埋め込みモデル（`router.embedding_model`、既定 `embeddinggemma`）でベクトルにし、ツールの説明と `examples` の文に近い順に `router.candidate_limit` 個（既定5）のツールを選ぶ。ツールが増えても、LLM に見せる量が変わらない。
  2. **1つ選ぶ**：候補の説明・引数・選択肢を並べ、最も近いツール（なければ `none`）と引数を `router.model`（既定 `gemma4:e4b`）に答えさせる。引数はツールの定義で検証する。
  3. **今頼まれているかを確かめる**：選んだツールの説明と引数だけを見せ、発話との関係を `request_now`・`negated`（否定）・`report_or_opinion`（報告・感想）・`about_feature`（機能の質問・開発の依頼）・`multiple`（複数の依頼）・`unclear`（対象が分からない）・`different`（別の依頼）から選ばせる。`request_now` のときだけ実行する。ほかのツールを見せないので、ツールの顔ぶれが判断に影響しない。
- 近さの点数では足切りしない。頼んでいない発話（「掃除ロボットは動かさなくていいよ」）が、正しい依頼より高い点になることがあり、境目を決められないため。
- LLM への質問は、`router.url`（`ARGOS_ROUTER_URL`）の ollama の `/api/chat` に、`format` の JSON Schema で答えの形を決めて送る（`route_questions.py`。`think: false`、`temperature: 0`、`num_predict: 96`、`keep_alive: 30m`）。通信失敗、JSON/応答構造の不正、出力打切り、未知のツール名、引数不足・検証失敗はエージェントへ渡す。理由は「振り分け」のログの最後に符号で残る（頼まれていないと判断したときは `negated:ツール名` の形）。全体にかかる発話の完全一致や固定語句の拒否ルールは使わず（ツールごとの条件は `only_when` で定義に書く）、直前の会話・表示状態も渡さない。
- 索引：
  - ARGOS の起動時に裏のスレッドで作る。発話のたびに定義の変更を確かめ、変わっていれば裏で作り直す。作り終わるまでは前の索引を使い、まだ1つもなければエージェントへ渡す（`index_not_ready`）。消えたツールは、作り直しを待たずに候補から外す。
  - ベクトルは文ごとに `~/.local/state/argos/router-vectors.npz` に保存し、増えた文・変わった文だけを作る（1文約0.1秒）。埋め込みモデルを変えたら全部作り直す。
  - 埋め込みモデルは、`router.model` を GPU から追い出さない小さなものを使う。追い出すと、発話のたびに LLM の読み込み直しが起きるため。`embeddinggemma` はほぼ通常のメモリに載り（約0.7GB、GPU は約0.1GB）、`gemma4:e4b` と同時に使える。文の前に付ける推奨の前置き（`task: ...`）は、付けても候補の順位が良くならないため付けない。
  - 埋め込みモデルは24時間メモリに残す。発話のベクトル化に失敗したときは、次の発話に間に合うよう、裏で読み込ませる。
- 検証：`uv run python scripts/evaluate_router.py` で、架空のツールを足した顔ぶれごとに、頼む発話と頼んでいない発話を実際の ollama で振り分け、余計な実行の数と時間を出す（ツールは実行しない）。指示文・モデル・候補の数を変えたときに、特定のツールに頼らず判断できるかを確かめるために使う。2026-12-29 の結果は、2つの顔ぶれの43件で一致43件・余計な実行0件、中央値約0.5秒・最大約1.0秒。小規模な試験であり、誤爆がないことは保証しない。
- 動かし方は `router.mode`（`ARGOS_ROUTER_MODE`）：
  - `shadow`（既定）：判断を別スレッドで行い、ログ（「振り分け（様子見）」）に残すだけ。発話は必ずエージェントへ渡し、待たせない。実際の発話での誤爆の割合を確かめるために使う。
  - `active`：ツールで片付いたら、エージェントを呼ばずに実行し、ツールの `reply` を読み上げてダッシュボードに出す。stt-gateway の最初の返事は使わず接続を閉じる。
- 有効にするのは `router.enabled: true`（`ARGOS_ROUTER_ENABLED`、既定 false）のときだけ。`dry_run` では作らない。ollama は認証なしでLANに公開されている前提のため、信頼できるLAN内のホストだけを指定する。
- 母艦のマイク・端末の声・端末の文字のどれからの話しかけも、同じ判断を通す（`FastRoute.answer`）。母艦では返事を読み上げ、端末では話しかけた端末に文と声で返して母艦では鳴らさない。ツールで片付いたときは、待ちの声かけを出さない。
  - 相手のエージェントを選んで送った発話は通さない。`POST /api/terminal/turn` で `name`・`provider` を指定した発話（タイル画面、ほかの ARGOS からの依頼）がこれに当たる。
  - ダッシュボードの声は、録音中にスロットが切り替わっても元のスロットへ返せるよう `name`・`provider` を付けるので、`input_mode=assist` を添えて ARGOS への話しかけだと伝える。`/api/terminal/stream` と、「アルゴス」と呼ばれて始まった発話は、スロットの指定があっても ARGOS への話しかけとして扱う。
- ツールで片付かなかったとき（判断できない、`safety` が `display` でないツール、実行の失敗）は、**元の発話をそのままエージェントへ渡す**。エージェントは振り分けがあることを知らないため、振り分けについての補足は付けない。エージェントは同じツールを `argos-tool` で使える（下記）。
  - `safety: confirm`（誤ると取り返しがつかないもの）は、確認の流れを作るまで高速振り分けでは実行せず、エージェントへ渡す。
- ARGOSだけで済ませた会話は、エージェントの会話履歴に残らない。そこで、次にエージェントへ頼むとき、依頼の前に時刻付きの会話履歴として付ける（新しいものから `router.history_limit` 件、既定5、0なら付けない）。付けたら消し、次の依頼へは持ち越さない。
  - 形：`（前の会話：\n- 11月22日 9:41（5分前） 利用者「地図拡大して」 ARGOS「地図を拡大したよ。」\n）\n` に続けて元の依頼。何分前かがあると、前の話の続きかどうかをエージェントが判断しやすい。現在時刻は付けない。

ツール置き場：

天気予報は `dashboard-overlay` の `weather_forecast` を使う。雨雲の実況・短時間予測を出す `rain_radar` と分離し、それぞれの説明にも区別を記す。`place`（任意の地名）と `period`（today/tomorrow/week、既定today）を受け、現在地または国土地理院の住所検索で得た座標からOpen-Meteoの7日間の日別予報を取得する（[API仕様](https://open-meteo.com/en/docs)）。天気コード・最高最低気温・時間別降水確率の1日最大値をMarkdown表で中央に表示し、取得日時・日本時間・出典を付ける。欠測は「—」。地名省略時に現在地を取得できなければ、雨雲レーダーの `default_location()` を共用し、環境変数 `ARGOS_DASHBOARD_RAIN_RADAR_DEFAULT` → 設定 `dashboard.rain_radar_default` → 東京の順で取得する（`ARGOS_CONFIG_FILE` も共通）。設定地点名を画面・返事に使い、現在地と偽らない。明示地名の検索失敗は代替せずエージェントへ渡す。接続先は固定HTTPS、API取得8秒、ツール全体20秒。ダッシュボードへの表示は既存Bearer認証を使う。キャッシュ・自動更新なし。Open-Meteo無料APIの非商用条件に留意し、商用配布時は契約・提供元を見直す。

- ツールは、標準スキル（`skills/`）と個人スキル（`~/.config/argos/skills/`）の各フォルダの `router.yaml` と、個人ツールの置き場 `~/.config/argos/router-tools/*.yaml` に書く。この順に読み、同じ名前のツールは先に読んだ方を使って、後の方は重複の誤りとして読み飛ばす（個人の定義が知らないうちに標準を置き換えないため）。
- 標準のツールを自分の実装に置き換えたいときは、`extensions.overrides`（`ARGOS_EXTENSIONS_OVERRIDES`、セミコロン区切り）にツール名を書く。書いた名前に限り、2つ目に読んだ定義（個人スキルか個人ツール）を使う。置き換えは1回だけで、3つ目の同じ名前は重複の誤りにする。書いた名前を置き換える定義がなければ標準のまま使い、どこにもない名前とあわせて理由を記録する。`argos-tool list` は、置き換えたツールに定義ファイルの場所を添え、置き換えなかった名前を読み飛ばしとして出す。ARGOS 本体（高速振り分け）と `argos-tool` は同じ設定を読む（`argos.config.extensions`）。`router.tool_dirs`（`ARGOS_ROUTER_TOOL_DIRS`、セミコロン区切り）を指定すれば、既定の場所の代わりに使う。1つのフォルダで、エージェント向けの `SKILL.md` と、高速振り分け向けの `router.yaml` を並べる。
- 個人スキルは、利用者が自分の機能を足すための置き場で、ARGOS のリポジトリの外にあるので更新しても消えない。置き場の場所は固定で、設定では変えない（ツールの登録とエージェントへの指示が同じ場所を見るようにするため。`argos.config.extensions`）。
- 発話のたびに定義ファイルの一覧・更新時刻・大きさを確かめ、変わっていたら読み直す。ツールを足しても ARGOS の再起動は要らない。
- 書き間違いのあるファイルは、そのファイルだけ読み飛ばし、理由をログと `argos-tool list` に出す。同じ名前のツールは、先に読んだほうを使う。
- 定義はコマンドを実行する設定なので、ARGOSを動かすユーザーが持ち主で、グループ・他人が書き込めないファイルだけを読む。
- 書き方（`tools:` の配列）：

  | 項目 | 内容 |
  |---|---|
  | `name` | 英小文字・数字・`_`（48文字まで）。LLMの tools にそのまま渡す |
  | `description` | 何をするツールか。短く書く（LLMが読む） |
  | `params` | 引数。`type` は `string`（`max_length`、既定40・最大200）、`integer`（`minimum`・`maximum`）、`enum`（`choices` か `choices_from`。必須の引数なら `spoken_as` も書ける）。`required`（既定 true）、`description` |
  | `command` | 実行するコマンドの配列。シェルは通さない。`{引数名}` と、`{python}`（ARGOSの仮想環境のPython）、`{skill_dir}`（定義ファイルのフォルダ）、`{argos_root}` を置き換える。値のない任意引数を含む要素は省く |
  | `reply` | 成功したときに読み上げる文。`{引数名}` を置き換える。`{by: <enum引数>, <値>: <文>, default: <文>}` で値ごとに変えられる。`{stdout}` はコマンドの標準出力の最後の空でない行（残り時間など毎回変わる返事に使う。`reply` の中だけで使える） |
  | `safety` | `display`（表示の操作や照会など、高速振り分けがその場で実行してよいもの）、`agent`（既定。エージェントだけが実行する）、`confirm`（エージェントが利用者に確かめてから実行する）。書いていないツールは、発話の取り違えで勝手に動かないよう、高速振り分けでは実行しない。確認の要否はここだけで決め、スキルの `SKILL.md` には書かない（2か所に書くと食い違うため。エージェントは `argos-tool list` の表示に従って確かめる） |
  | `timeout_seconds` | 0より大きく120以下（既定15） |
  | `undo` | 元に戻すコマンド（任意）。`argos-tool run --undo` で使う |
  | `env`・`cwd` | 追加の環境変数（文字列）と、作業フォルダ（既定は定義ファイルのフォルダ） |
  | `examples` | 発話の例（5個まで）。候補を絞る検索の手がかりにする。実際の言い方に近い例があると、候補に残りやすい |
  | `only_when` | 正規表現の配列（任意）。すべてが発話のどこかに合うときだけ、高速振り分けの候補にする（大文字・小文字は区別しない）。会話の言葉と紛らわしいツールに書く。合わなければエージェントへ渡す（ほかに候補がなければ `no_candidates`）。`argos-tool` での実行には影響しない |

- 発話に出てきた選択肢だけを選ばせる（`spoken_as`）：`{choice}` を選択肢に置き換えた正規表現が発話に合うものだけを、LLM に渡す（例 `'{choice}に'`）。1つも合わなければ、高速振り分けの候補にしない。LLM は、一覧にない名前を聞くと似た名前を選ぶことがあるため、送り先のように取り違えると困る引数に書く。`argos-tool` での実行には影響しない。
- 選択肢の取り出し（`choices_from`。`dynamic_choices.py`）：スロット名のように端末ごとに違う値を、定義へ書き写さずに使う。配列の要素に `is_private: true` があれば、選択肢にしない。

  ```yaml
  params:
    name:
      type: enum
      choices_from: {config: "agent.slots[].name"}     # config.yaml の項目。[] は配列の要素を順に見る
    list_name:
      type: enum
      choices_from:
        command: ["{python}", "{skill_dir}/scripts/lists.py"]   # 標準出力の1行が1つの選択肢
        refresh_seconds: 600                                     # 取り直す間隔（既定600、10以上）
  ```

  - 取り出した値だけを受け付け、一覧にない値は実行前に弾く。選択肢は、そのツールが候補に残ったときだけ LLM に渡す。検索の手がかりとして、索引にも1つずつ入れる。
  - `config` は起動時の設定の値を使う。設定を変えたら ARGOS を再起動する（本体のスロットなども起動時の設定で動くため）。`token`・`key`・`password`・`secret`・`credential`・`auth` を含む項目は取り出せない。
  - `command` は、発話を待たせないよう裏で動かし（打ち切り15秒）、終わるまでは前の値を使う。失敗したら前の値を残し、60秒後に取り直す。`argos-tool` ではその場で動かす。
  - 選択肢がまだないツールは、高速振り分けの候補にしない。選択肢は50個まで、1つ40文字まで。

- 実行は `subprocess.run`（シェルなし）で、終了コード0を成功とする。引数は型・長さ・範囲・選択肢を検証し、知らない引数と制御文字ははじく。`uv run` は起動に約1秒かかるため使わず、`{python}` で直接動かす。
- 同梱の定義：`argos-screen-layout`（`screen_layout`）、`dashboard-overlay`（`dashboard_clear`・`rain_radar`）、`timer`（`timer_start`・`timer_list`・`timer_cancel`）、`current-location`（`current_location`）、`current-time`（`current_time`）、`argos-slot`（`slot_select`・`slot_move`）、`chat-message`（`chat_send`。家族のチャットへの送信。宛先はチャットブリッジ `services/chat-bridge` から引く）。

会話スロットの切り替え（`skills/argos-slot`）：

- `slot_select` は名前（`config.yaml` の `agent.slots[].name`）で、`slot_move` は次・前で切り替える。どちらも `POST /api/terminal/slots/...` に `unread=keep` を付けて呼ぶ。
- 切り替えを頼む言い方だけを候補にする（`only_when`）。`slot_select` は「〜に切り替えて」「〜にして」などで終わる発話、`slot_move` はスロットなど相手を指す言葉と動かす言葉の両方がある発話。
- 高速振り分けは、ツールの実行の前後で今のスロットを比べ、変わっていたら次のように答える。
  - 返事は、頼んだ発話と同じ、元のスロットの履歴に残す。ふつうの応答のように、離れたスロットの未読・応答完了の通知には回さない。
  - 端末では、`transcript` → `slot`（切り替え後の一覧と `current`）→ `text`・`audio`（返事）→ 切り替え先の未読応答の `text`・`audio` → `done`（返事と未読応答）を返す。画面は声をスロットごとに溜めて鳴らすので、`slot` を受けたら、続く声を切り替え先のものとして扱う。
  - 母艦では、返事を読み上げたあとに、切り替え先の未読応答を読み始める。

タイマー（`skills/timer`）：

- タイマーの管理はツール置き場のツールとして作り、本体の通知APIを使う。`scripts/argos_timer.py` の `start`（`--hours`・`--minutes`・`--seconds`・`--label`）・`list`・`cancel`（`--label`、なければ全部）・`fire`（`--id`）。
- 時間を数えるのは systemd のユーザータイマー（`systemd-run --user --on-active=<秒>s --timer-property=AccuracySec=1s`、ユニット名 `argos-timer-<id>`）。タイマーごとに使い捨てのユニットを作るので、同時にいくつでも動き（同時に10個まで）、ARGOSを再起動しても消えない。常駐する見張り役は作らない。時間になると systemd が `fire` を呼ぶ。
- 状態（id・名前・長さ・終わる時刻、画面に出しているか）は `~/.local/state/argos-timer/timers.json` に、ファイルロックをかけて保存する。終わる時刻を過ぎたものは読むときに外す。
- 名前がなければ「タイマー1」から空いている番号、同じ名前があれば「パスタ2」のように番号を付ける（20文字まで）。`cancel --label` は完全一致、なければ前方一致の1つだけを止める（「パスタ」で「パスタ2」まで止めない）。
- 画面：動いているタイマーを、ダッシュボードの右側に `/static/timers.html?t=<JSON>`（名前 `l`・終わる時刻のミリ秒 `e`・長さの秒 `s` の配列）で出す。ページは終わる順にリングを並べ、ブラウザの中で残り時間を数える（サーバーへは問い合わせない）。色は残り30秒で琥珀、10秒で赤、0で点滅。始める・止める・終わるたびに出し直し、2回目以降は `replace_top` で差し替える。全部なくなったら閉じる。1つ用の既存の `timer.html` とは別のページ。
- 時間になったら、通知イベント（題名「〇〇のタイマーが終わったよ」、本文「3分たちました。」、`priority: high`、`sound: "alarm"`・`speak: true`）を1回送る。実測では、終わる時刻から通知が届くまで約0.9秒。外部通知の処理で、再生中の音声が終わるのを待って専用音を鳴らし、そのあとに終了を1回読み上げる。汎用の通知読み上げは重ねない。
- ダッシュボードの場所とトークンは、スキル共通の設定（`project_environment()`）から読む。systemd から呼ばれるときは ARGOS の環境変数がないが、`config.yaml` から得られる。

`argos-tool`（エージェント向け）：

- 高速振り分けと同じツール置き場を、同じ検証・同じ実行で使うコマンド。呼ばれるたびに定義を読む。
- ツールを動かす前に、スキル共通の設定（`project_environment()`）を環境変数にしてツールへ渡す。読めなければ、ファイルの場所を添えた誤り（終了コード2）にする。
  - `argos-tool list`（`--json`）：使えるツール・引数・確認が要るか・読み飛ばした定義。
  - `argos-tool run <名前> --args '<JSON>'`（`--undo`）：結果を `{"ok", "reply", "returncode", "stdout", "stderr"}` のJSONで返す。終了コードは成功0、ツールの失敗1、定義・引数の誤り2。
- エージェントには `skills/argos-tools/SKILL.md` で、「ツールで片付きそうなら、まず `argos-tool list` を見て `argos-tool run` で実行する。確認が要るツールは利用者に確かめる」と伝える。

### スロットタイル画面

`GET /grid` は、`config.yaml` の `agent.slots` に登録された `type: local` のスロットをすべて自動タイル配置する。各タイルはスロット名、provider、モデル、処理状態、会話履歴、テキスト入力、音声入力を表示する。タイル領域はブラウザの表示高をすべて使用し、余剰高は各行へ均等に配分する。スロット数が多く最小タイル高を確保できない場合だけ、タイル領域全体をスクロールする。タイル内の会話履歴は個別にスクロールする。タイルは全体をフォーカス可能にし、会話履歴や余白のクリックでもフォーカスを移す。入力欄やボタンをクリックした場合は操作対象のフォーカスを維持する。PCではタイルのダブルクリック、タッチ端末ではヘッダーのボタンでタイルを最大化し、Escキーまたは同じ操作で解除する。フォーカス中は既存ダッシュボードの黄色を薄く背景へ重ね、実行中は既存の水色枠を使う。フォーカス外で回答が完了した場合は既存の未読色で「回答完了」を点滅表示し、タイル操作時に解除する。スロットの追加・編集、リモートスロット表示は初期版の対象外とする。

会話履歴はメッセージ間と履歴コンテナの上下余白を小さくし、複数の発話を一覧しやすい密度で表示する。本文の前後にある空白行は表示時に除去し、本文内部の改行は保持する。入力送信直後は対象タイルを実行中とし、状態通知後はダッシュボードと同じ状態ラベルを表示する。

タイル画面は既存の `GET /api/terminal/slots`、`GET /api/terminal/history`、`GET /api/stream`、`POST /api/terminal/turn` を利用する。スロット一覧には後方互換な追加項目として `type` を返す。

`POST /api/terminal/turn` は任意のクエリパラメーター `name` と `provider` を受け付ける。両方を指定した場合、現在の選択状態を変更せず対象スロットへ入力する。`input_mode=assist` を添えると、ARGOS への話しかけとして先に高速振り分けを通し、片付かなければそのスロットへ入力する。両方を省略した場合は現在スロットへ入力し、片方だけ指定した場合は `400 Bad Request` を返す。リクエスト本文、Bearer認証、SSE応答形式は変更しない。

タイルまたはタイル内の入力操作部以外へフォーカスがある状態では、スペースキーまたはF13からF24として認識されるUSBペダルを押している間だけ対象タイルの音声を録音し、解放時に送信する。入力欄やボタンでは通常のキー操作を優先する。録音はGrid全体で1つに限定し、別タイルへの同時録音を行わない。

音声入力の応答では音声チャンクも要求する。対象タイルにフォーカスがない間はブラウザ内に一時保留し、フォーカスされた時点で順番に再生する。ヘッダーのミュートは `POST /api/control` の `mute` / `unmute` を使い、通常・SP・GridとARGOS本体で状態を共有する。SSEでミュート状態を受け取った各画面は再生中と保留中のブラウザ音声を破棄する。ブラウザ再生は通常画面とGridで同じ世代管理付きプレーヤーを使い、16bit PCM WAVをRIFFチャンクから検証・変換する。PCM形式以外はWeb Audio APIの標準デコーダへフォールバックし、どちらでも再生できない場合は画面にエラーを表示する。

明示スロット処理は共有の選択インデックスを書き換えず、スロットに対応するエージェントクライアントまたはRunnerジョブを直接選ぶ。これにより別スロットの並行実行時に送信先が入れ替わる競合を防ぐ。同一スロットへの重複依頼は既存のRunner競合制御で拒否する。別スロットの同時完了によるJSON更新競合を防ぐため、システム指示の注入状態と会話引き継ぎメモリはプロセス内ロックで直列化して保存する。

Gridヘッダーの「Usage」ボタンは、登録済みローカルスロットごとの利用枠をダイアログで一覧表示する。利用枠の取得は既存の`agent.usage_commands`を使い、スロットの`usage_provider`に対応するプロバイダ情報を表示する。取得結果は既存の`GET /api/state`の`agent_usage.providers`を利用し、新しいAPIは追加しない。未取得、取得エラー、5時間・週間の残量、リセット時刻を一覧内に表示する。

Gridのターン応答はSSEの`text`差分、音声、`done`イベントを受信し、イベント境界がネットワークチャンクの途中に分割されても末尾まで処理する。完了後はスロット履歴を再取得して最終表示を確定する。

### リモートARGOSスロット

`config.yaml`の`agent.slots`配列へローカルとリモートを任意の順番で記載できる。リモートスロットは接続先の`POST /api/terminal/slots/select`で対象スロットを選び、`POST /api/terminal/turn`へテキストを送り、UTF-8のSSE応答差分を通常のエージェント応答として扱う。受信側も文字コードをUTF-8へ固定し、接続先がcharsetを返さない旧バージョンでも日本語を正しく復元する。`token`は接続先の`ARGOS_DASHBOARD_TOKEN`と一致させる。待機時間は`remote_argos.timeout_seconds`で指定し、既定は1800秒、0以下は無制限とする。

切替時には`GET /api/terminal/history`から接続先の会話履歴を取得し、接続元のリモートスロット表示へ反映する。接続先の現在スロットも共有するため、リモート選択は接続先ダッシュボードのアクティブスロットにも反映される。

GPS、マイク、PTT、音声再生、車両制御は接続元ARGOSのローカル機能として動作する。GPSを会話していない間も接続先へ毎秒転送することはせず、車載ダッシュボードの地図更新はローカルで完結させる。

### Codex CLI

初回発話:

```bash
codex exec --skip-git-repo-check -C <cwd> -s <sandbox> -o <output> -
```

同一スロットの継続発話:

```bash
codex exec resume --all --skip-git-repo-check -o <output> <session_id> -
```

ARGOS は Codex CLI の `thread.started` イベントの `thread_id` をセッションIDとして読み取り、`CODEX_HOME` 直下の `argos-sessions.json` にスロットごとに保存する（旧バージョンの `session_meta.payload.id` 形式にも互換対応する）。Codex CLI の標準出力からセッションIDを取得できない場合は、`CODEX_HOME/sessions` の直近セッションファイルから同じ `cwd` のセッションIDを補完して保存する。サービス再起動後は保存済みのセッションIDを指定して `codex exec resume` を実行する。保存済みIDがない実行中プロセス内の継続発話では、従来どおり `--last --all` を使う。

起動時と Codex CLI 実行時には、スロット名、セッション保存先、`CODEX_HOME`、実行コマンド、保存済みセッションIDの有無をログに出す。Codex CLI から新しいセッションIDを受け取った場合、またはセッションファイルから補完した場合も、保存先と合わせてログに出す。

Codex が質問を返した場合は、その応答を読み上げる。次回の PTT 入力は同じスロットの継続発話として送られるため、音声で回答できる。

`codex exec` には対話版の `-a/--ask-for-approval` は渡さない。初回のみ `-C` を指定し、サンドボックスを使う場合は `-s` も指定する。継続時は `codex exec resume` の対応オプションだけを使う。`/reset` ではメモリ上の継続状態と保存済みセッションIDの両方を削除する。

GPIO や SPI などのホストデバイス操作が必要な場合は、`ARGOS_CODEX_BYPASS_SANDBOX=true` で Codex CLI に `--dangerously-bypass-approvals-and-sandbox` を渡す。この設定では `-s` を渡さず、Codex CLI 側のサンドボックスと承認確認を使わない。

ARGOS は `--json` を強制して Codex CLI の JSONL イベントを読み取る。`item.completed`（`item.type == "agent_message"`）から応答テキストを抽出する（旧バージョンの `event_msg`/`response_item` 形式にも互換対応する）。

CodexのWeb検索回答に含まれる私用領域文字の引用マーカーは、応答ストリームから除去する。引用された参照IDはCodexセッションJSONLの`web_search_end.results`へ照合し、取得できたタイトルとHTTP(S) URLを回答末尾の出典一覧として追加する。ダッシュボードはHTTP(S)のURLを安全なリンクとして描画する。回答本文と出典一覧は履歴へ残すが、TTSには本文だけを渡し、内部引用タグ、出典一覧、URLは読み上げない（読み上げ本文の取り出しは後述の「会話本文のリッチ表示」を参照）。

`ARGOS_CODEX_STREAM_MODE` で読み上げ方式を切り替えられる。

- `stream`（既定）: 上記の差分を逐次読み上げる。完了後に `-o` で受け取った最終出力は、途中経過を一切取得できなかった場合のフォールバックとしてのみ使う。
- `final`: 途中経過は読み上げず、完了後に `-o` で受け取った最終出力をまとめて1回だけ読み上げる。

Codex の最終出力は途中経過の単純な続きではなく、応答全体を再構成したまとめになることがある。`stream` モードで両方読み上げると同じ内容を2回話すことになるため、用途に応じて `final` へ切り替えられるようにしている。この設定は Codex 専用で、Claude CLI には影響しない。Claude CLI は通常 `--include-partial-messages` によるトークン単位の差分を使い、差分本文が一件も得られなかった場合だけ完了イベントの `result` 本文へフォールバックする。

### Claude CLI

初回発話:

```bash
claude -p --output-format stream-json --verbose --permission-mode dontAsk --session-id <session_id> -- "プロンプト"
```

同一スロットの継続発話:

```bash
claude -p --output-format stream-json --verbose --permission-mode dontAsk --resume <session_id> -- "プロンプト"
```

ARGOS は、最初の開始時またはリセット時に新規の UUID を生成して `--session-id` で起動し、セッションIDをスロットごとに保存する。2回目以降の会話継続時は `--resume <session_id>` を指定して以前の履歴を再開する。
発話本文の直前にはClaude CLIが対応するオプション終端の`--`を置き、`--meeting`などハイフンで始まる本文を未知のオプションとして誤認しないようにする。Codexは本文を標準入力、Antigravityは`--print`の値、Hermesは`-q`の値として渡すため、この位置引数用の終端はClaudeだけに付ける。
`claude` の実行時は、 `stdin=subprocess.DEVNULL` を指定して完全に非対話（non-interactive）として認識させることで、信頼確認ダイアログなどでブロッキングするのを防ぐ。
ARGOS は、`--include-partial-messages` を付けた NDJSON ストリームの `stream_event` から `text_delta` を抽出してアプリへ渡す。`text_delta` が一件もなかった場合は、完了を示す `type == "result"` イベントの `result` 本文を最終応答として渡す。

### HDMI ダッシュボード

`ARGOS_DASHBOARD_ENABLED=true` の場合、ARGOS はHTTPまたはHTTPSサーバーを起動する。ダッシュボード画面は1920x440の横長HDMI画面を基本とし、ARGOS状態、会話履歴、外部通知を3列で表示する。800x600程度の画面では左側操作を圧縮した3列表示を維持し、さらに狭い場合だけ通知欄を下へ回り込ませる。また、画面の高さが極端に低い場合（高さ500px以下）は、会話履歴の文字サイズを維持したまま左側操作パネルの余白（マージンやパディング）を自動で縮小し、スロットボタンや操作パネルが画面下に見切れるのを防ぐ仕様とする。

表示状態は `DashboardState`（`argos.services.dashboard.state`）がスレッドセーフに保持し、`GET /api/state` と `/api/stream` でそのまま JSON として画面へ送る。中身は部品ごとのクラス（会話の履歴 `ConversationLog`・スロットの並び `SlotRoster`・通知 `NotificationBoard`・重ね表示 `OverlayStacks`・購読者への知らせ `ChangeFeed`）が持つ。部品は自分ではロックを持たず、`DashboardState` のロックの中だけで使う。1つのロックで全体の写し（`snapshot`）の食い違いを防ぐため。状態の形（会話・通知・スロット・重ね表示など）は `dashboard_models.py` に TypedDict で定義する。画面が読むキーの名前と有無を、型の定義がそのまま表すようにするため。保存済みの履歴や Wi-Fi の読み取り結果など、外から届いた値は `dashboard_conversions.py` の変換関数を通して、この形に直してから持つ。エージェントの利用枠と重ね表示の `options` は、送り手ごとに中身が違うため、JSON として正しい値（`JsonObject`）とだけ定める。

ダッシュボードの HTTP サーバーは、`server.py`（起動・停止・TLS）、`request_handler.py`（パスの表による振り分け）、`request_base.py`（認証と本文の送り方の共通部分）と、受け持ちごとの受け口（`page_routes.py` 画面・静的ファイル・状態・現在地・カメラ、`upload_routes.py` 通知の画像、`settings_routes.py` 設定・音声機器・操作・外部表示イベント、`terminal_routes.py` と `terminal_turn_routes.py` 端末 API）に分ける。受け口はパスの表（`GET_ROUTES` など）で選ぶ。完全一致を先に、なければ前方一致（`/static/`・`/uploads/`・進み具合の音声）で探し、どれもなければ 404 を返す。サーバーの設定は `server_config.py` の型（`DashboardServerConfig` と、画面の表示 `DashboardView`・現在地の取り方 `LocationSource`・アップロード `UploadStore`）で受け取り、ARGOS 本体の口（操作・外部表示イベント・端末 API）は `DashboardHandlers` で受け取る。端末 API の口は `terminal_gateway.py` の `TerminalGateway`（Protocol）で、サーバーが呼ぶメソッドをすべて定める。口がない（`None`）ときだけ、端末 API は 503 を返す。外部表示イベントの中身の確かめと反映は `event_payloads.py` の純粋な関数で行う。

`dashboard.ssl: true` の場合はHTTPSサーバーとして起動する。証明書と秘密鍵は `dashboard.ssl_cert_path` と `dashboard.ssl_key_path` で指定し、既定は `~/.config/argos/tls/dashboard.crt` と `dashboard.key` とする。両方が未作成ならopensslで自己署名証明書を生成して再利用し、保存ディレクトリは700、秘密鍵は600、証明書は644とする。片方だけ存在する場合は不整合として起動を中止し、既存ファイルを上書きしない。自己署名証明書のため、リモートブラウザでは初回に利用者が証明書を信頼する必要がある。ローカルキオスクはHTTPS設定を読み、localhostに限って自己署名警告を通過する。

既存の `/` は車載・固定ディスプレイ向け表示として維持する。`/sp` はスマートフォン・タブレット向け表示を提供し、状態欄と通知欄を左右のドロワーとして開閉する。SP表示ではツールバー左上のメニューボタン（`☰`）を押すことで、左側のステータスパネルを常時固定表示するモード（`sp-left-pinned`）と非表示モードを直接切り替えることができる。左枠固定時は中央の会話領域の幅と位置が自動調整され、背景バックドロップを非表示にしてスムーズに操作できる。固定状態はブラウザの `localStorage`（`argos-sp-left-pinned`）に保持される。SP表示では、新しい通知が届いたとき通知欄（右ドロワー）を自動で開いて、`dashboard.sp_notice_seconds`（`ARGOS_DASHBOARD_SP_NOTICE_SECONDS`、既定8秒、0以下で無効）たつと閉じる（`static/sp_notice_popup.js` の `NoticePopup`）。対象は、`source` が `ARGOS` 以外の通知と、`priority` が `high` の通知で、ARGOS自身の通常の通知（`source: ARGOS`、優先度 `normal`）は、バッジだけで自動では開かない。ページを開いた時点の通知は既存のものとして扱い、開かない。利用者が通知欄を操作（ベル・背景の押下、通知欄への接触・スクロール）したら、自動では閉じない。自動で開いた通知は既読にする。バッジは、未確認があるあいだ、大きく赤く表示して拡大縮小する（`prefers-reduced-motion` では止める）。

また、設定画面（⚙️ 設定）および環境変数 `ARGOS_DASHBOARD_DEFAULT_LAYOUT`（`standard` または `sp`、既定は `standard`）によって、ダッシュボードの初期表示レイアウト（通常 ⇔ SP）を選択・切り替えることができる。ブラウザの設定で変更したデフォルトレイアウトは `localStorage` および Cookie（`argos_layout`）に保存され、トップページ（`/`）アクセス時にも選択したデフォルトレイアウトで表示される。キオスクの起動時も最後の手動選択（通常・SP・グリッド）を復元する。表示の優先順位は、明示的な`layout`指定、保存済みCookie、自動配置の初回候補`startup_layout`、サーバー既定値の順とする。`dashboard-layout`ファイルの値は初回候補としてだけ渡し、過去の分割用SP設定で手動選択を上書きしない。`ARGOS_DASHBOARD_KIOSK_LAYOUT`および`window_layout.dashboard_layout`の固定指定は引き続き明示的な`layout`として扱う。

SP表示ではページ全体を固定ビューポートに収め、本文スクロールを禁止する。スクロール対象は会話履歴、状態ドロワー、通知ドロワーに限定する。`VisualViewport` の高さと上端位置を反映し、iOSのソフトウェアキーボード開閉時にも入力欄を表示領域内へ維持する。通知到着時はドロワーを自動表示せず、通知ボタンの未確認件数だけを更新してテキスト入力を妨げない。通知ドロワーを開いた時点で確認済みにし、最新確認時刻をブラウザの `localStorage` に保存する。通知履歴は削除せず、確認状態は端末ごとに独立させる。ダッシュボードHTMLはブラウザへキャッシュさせず、更新後の操作UIを再読み込み時に反映する。

待ち受けアドレスは `ARGOS_DASHBOARD_HOST` で指定する。kioskブラウザは同一機からアクセスするため既定は `127.0.0.1`（localhostのみ）とし、状態・会話履歴・カメラ画像などGET系APIを認証なしでLANへ露出しない。LAN内の別端末から表示させる場合だけ `0.0.0.0` などへ明示的に広げる。

LANへ広げる場合は `ARGOS_DASHBOARD_VIEW_KEY` に閲覧用アクセスキーを設定する。キー設定時は、画面(`/`)、静的ファイル(`/static/*`)、状態(`/api/state`)、位置情報(`/api/location`)、SSE(`/api/stream`)、カメラ画像、アップロード画像の閲覧に認証を必須とする。認証は `?key=<値>` クエリ、発行済みCookie（`argos_view_key`、HttpOnly）、または `ARGOS_DASHBOARD_TOKEN` のBearerヘッダーのいずれかで通す。正しいキー付きで画面を開いた端末にはCookieを配り、以降はキーなしURLで再読込できる。`/api/health` は死活監視用に常時開放する。キー未設定時は従来通り閲覧制限なし（後方互換）。kiosk起動スクリプトは `ARGOS_DASHBOARD_VIEW_KEY` が設定されていれば起動URLへ自動で付与する。ダッシュボードHTMLには更新用Bearerトークンが埋め込まれるため、閲覧認証を通過した端末は更新系APIも利用できる点に注意する（端末別権限分離は分散ARGOS設計で扱う）。

画面更新には Server-Sent Events を使う。外部サービスは `POST /api/events` へ表示イベントを送信する。更新系APIは `ARGOS_DASHBOARD_TOKEN` によるBearer認証を必須とする。通知ではテキスト、画像URL、リンクURLを扱える。インストーラーはARGOS本体の `config.yaml` と `services/argos-reminder/.env` の `ARGOS_DASHBOARD_TOKEN` を同じ値に揃え、リマインダー通知が401で失敗しないようにする。将来、GPS検索、メール、Slack、車両情報などを別サービスとして追加するときは、このAPIへ表示イベントを送る。
通知イベントでは `sound` と `speak` の真偽値を受け付ける。`sound=true` の場合はARGOS本体が通知音を鳴らし、`speak=true` の場合は通知タイトルと本文を読み上げる。どちらかが指定された通知では画面を起こす。通知音と読み上げはHTTP応答を待たせないよう、ARGOS本体側の別スレッドで処理する。

通知イベントには表示位置を指定する `display` を追加する。既定の `toast` は従来どおり右カラムの通知欄に積む。`center` を指定すると、右カラムの通知履歴に加えて画面中央へ大きなアラート（`center_alert`）を重ねて表示する。中央アラートは「ご飯だよ〜」のような全員へ強く見せたい一斉連絡を想定し、画像・大きなタイトル・本文をまとめて中央に出す。`duration_seconds` に正の秒数を指定すると、その秒数の経過後に中央アラートを自動で閉じる。0または未指定の場合は画面タップで閉じるまで残す。中央アラートは画面タップ、`duration_seconds` の経過、または `type:"clear_center_alert"` イベントで消去し、消去時はサーバー状態(`center_alert`)もクリアして再描画で復活しないようにする。中央アラートは iframe オーバーレイのスタックとは独立した専用レイヤで、`snapshot()` の `center_alert` を通じてSSEで配信する。

通知画像は外部URL参照(`image_url`)に加えて、ARGOS本体へアップロードして配信できる。`POST /api/uploads` はBearer認証必須で、`Content-Type` に画像MIME（`image/png`、`image/jpeg`、`image/webp`、`image/gif`）を指定した生ボディを受け取り、`ARGOS_DASHBOARD_UPLOAD_DIR`（既定 `/tmp/argos/uploads`）へ `<UUID>.<拡張子>` として保存し、`{"url": "/uploads/<name>"}` を返す。受信サイズは `ARGOS_DASHBOARD_UPLOAD_MAX_BYTES`（既定5MB）を上限とし、保存件数は `ARGOS_DASHBOARD_UPLOAD_KEEP`（既定50件）を超えた古い画像から削除する。`GET /uploads/<name>` は保存済み画像を配信し、パストラバーサルを防ぐためファイル名にディレクトリ区切りや `..` を含むリクエストは拒否する。送信側は「画像をアップロードして得たURLを通知の `image_url` に入れて `/api/events` へ送る」2段構成で画像付き通知を出す。将来、1リクエストで完結させるための `image_data`(base64) 埋め込みは拡張点として残す。

複数端末への一斉通知は、当面は送信側が各端末の `/api/events` を順に叩くファンアウト方式とし、ARGOS本体には配信・中継機構を持たせない。通知イベントの任意項目 `target`（宛先ラベル）は将来の一斉通知向けに受理して無視するだけとし、バリデーションで弾かない。端末レジストリ（ホスト名・部屋・人）、死活監視、自動登録、宛先グループ、ブロードキャストAPIは今後の拡張点として別途設計する。
ARGOS 起動時はステータスを `booting` にして、HDMIダッシュボードへスプラッシュアニメーションを表示する。起動音はVOICEVOXに依存しない合成WAVを生成し、既存の音声出力先へ再生する。

ダッシュボードは選択中スロットが実行中なら、サーバーから一時的に `ready` が届いても「考え中」と表示する。`speaking` が届いた場合も処理中のまま「待機中」に置き換えず、読み上げ状態を残す。PTT解放直後から回答完了まで、未完了の対話を待機中に見せないためである。

状態の表示名は `src/argos/services/dashboard/status_labels.py` の表だけで決める（`ready`=待機中、`listening`=録音中、`transcribing`=文字起こし中、`thinking`=考え中、`speaking`=読み上げ中など）。本体の状態はこの表の表示名で配信し、ダッシュボード・Gridはページを返すときに同じ表を埋め込む。Web から話しかけたターンは音声をブラウザで鳴らすため、ブラウザは自分の送信・再生の状態（録音中・送信後の処理中・再生中）を同じ状態の種類（`listening`・`thinking`・`speaking`）に対応させ、表から表示名を引いて本体の状態より優先して表示する。これにより、本体の画面と Web の画面で同じ場面に同じ表示名が出る。

エージェントの応答を文ごとに読み上げる間は、1文を読み終えて次の文が0.5秒届かなければ「考え中」に戻し、次の文の読み上げを始めたら「読み上げ中」にする。エージェントが少しずつ返す間、まだ考えていることを示すためである。0.5秒の猶予は、文と文の短い切れ目で表示がちらつかないようにするため。本体は読み上げワーカーが次の文を待つ時間で、ブラウザは再生が止まってからの時間で判定する。
画面は会話、状態、通知を分けて差分描画する。会話ストリーミング中も通知画像のDOMを維持し、不要な再取得とちらつきを防ぐ。
動作状態は文字だけでなく画面外周の発光枠でも示す。`listening` と `auth_listening` は黄色の明滅枠、`transcribing` は赤橙の流れる枠、`thinking` と `authenticating` は水色の流れる枠、`speaking` は青の枠、`locked`、`alert`、`error` は赤系の枠を表示する。枠はCSS疑似要素で描画し、タッチ操作やオーバーレイ操作を妨げない。枠色はPiSugarモバイル端末（argos-terminal）のLED色と揃えてあり、`transcribing`＝赤橙・`speaking`＝青は端末側と一致する（端末は `thinking` も赤橙で扱う点だけ異なる）。
中央の会話欄には保持している会話履歴を表示し、タッチ操作による縦スクロールを有効にする。会話本文はMarkdownとして描画し、図・表・画像も表示する（次の「会話本文のリッチ表示」）。会話欄・入力欄・開いたスロット一覧・設定画面・重ね表示以外の場所で回したホイールは、既定動作を止めて会話欄の縦スクロールへ付け替える（`wheel_redirect.js`。Ctrl併用の拡大操作と横スクロールは対象外、会話欄が非表示なら付け替えない）。会話履歴は現在のエージェントスロットごとに分けて保持し、スロット切替と同時に中央の会話欄もそのスロットの履歴へ切り替える。左側パネルの `CURRENT SLOT` 表示は外観を維持した選択ボタンとし、タップすると直下へスクロール可能なスロット一覧を重ねて表示する。一覧では現在スロット、処理中スロット、未読応答があるスロットを見分けられるようにする。現在表示していないスロットの応答は中央の会話履歴へ保存するが読み上げず、応答完了時に未読表示と通知を出す。PTTダブルクリックでそのスロットへ切り替えたときに未読応答を別スレッドで読み上げ、未読表示を解除する。未読応答の読み上げも通常応答と同じく句読点単位で分割し、シングルタップで現在の読み上げだけを止められるようにする。末尾を表示している場合のみ、新しい会話へ自動追従する。右側の通知欄も保持している通知を新しい順に全件表示し、タッチ操作による縦スクロールを有効にする。
#### 会話本文のリッチ表示

会話の1件ごとに、話した時刻を小さく出す（今日は「9:41」、それより前は「11/21 22:10」。`created_at` を使う）。前の会話から30分以上空いたら、その前に「── 2時間ぶり ──」の区切りを入れる（60分未満は「〇分ぶり」、48時間以上は「〇日ぶり」）。どこからが新しい話かを分かりやすくするため。

エージェント（Claude、Codex、agyなど）の回答とユーザーの発話は、標準ダッシュボードとタイルレイアウト（Grid）の両方で、同じ部品を使ってMarkdownとして描画する。

| 書き方 | 画面での表示 |
|---|---|
| 見出し、強調、箇条書き、引用、区切り線、インラインコード、コードブロック | Markdownの見た目で表示する。シンタックスハイライトはしない |
| 表 | 罫線つきの表。幅が足りなければ表の中で横スクロールする |
| `![説明](URL)` | 画像。`http(s)://` と、`/uploads/` などダッシュボード自身のパスを表示できる |
| ` ```mermaid ` のコードブロック | mermaidの図（フローチャート、シーケンス図など） |
| ` ```svg ` のコードブロック、または行頭から書いた `<svg>…</svg>` | SVG画像 |
| `http(s)://` で始まるURL | 別タブで開くリンク |

部品の分担は次のとおりとする。

- `message_text.js`（`ArgosMessageText`）：本文をHTML文字列へ変換する。DOMに触れないためNode.jsで単体テストできる。Markdownの解釈は自作せず、同梱した markdown-it に任せる。コードブロックの言語名ごとに描画器を登録する仕組み（`registerFenceRenderer`）を持ち、`mermaid` と `svg` はこの仕組みで実装している。今後グラフや数式などを増やすときも、描画器を1つ登録すればよい。
- `message_view.js`（`ArgosMessageView`）：会話欄のDOMを受け持つ。メッセージ単位の差分更新（`sync`）、mermaidの図の描画、タップでの拡大表示を行う。
- `message_view.css`：本文の見た目。両画面で共用する。
- `vendor/markdown-it.min.js`、`vendor/mermaid.min.js`：同梱ライブラリ（いずれもMITライセンス、ライセンス文を同じ場所に置く）。CDNは使わず、オフラインの車内でも表示できる。mermaidは約5.5MBあるため、ページでは読み込まず、最初の図が出たときにだけ読み込む。

安全のための決まりは次のとおりとする。

- 本文中の生のHTMLは実行せず、文字として表示する（markdown-itの `html: false`）。`javascript:` などの危険なリンク先はリンクにしない。
- SVGは `<img>` のdata URLとして表示する。この方法では、SVGの中のスクリプトや外部ファイルの読み込みは動かない。
- mermaidは `securityLevel: strict` で描画し、図の中のHTMLやクリック動作を無効にする。
- 自動リンクは `http(s)://` で始まるものだけにする（`main.py` のようなファイル名をリンクにしない）。

描画の決まりは次のとおりとする。

- 会話欄は、メッセージID（無ければ並び順）をキーにして、内容が変わったメッセージの要素だけを作り直す。ストリーミング中に伸びていく回答が、他のメッセージの画像や図を描き直させない。
- 描いた図は、ソースをキーにして最大100件まで覚えておく。ストリーミングで同じメッセージを作り直すときは、覚えた結果をその場で入れ、ちらつかせない。
- ストリーミング中で、まだ閉じていない `mermaid` と `svg` のコードブロックは、完成するまで薄いコード表示のままにする。閉じた時点で図に変える。
- 描画できなかったmermaidの図は、ソースのコードを残して「図を描画できなかったよ」と添える。
- 図・表・画像はタップすると画面全体に拡大表示し、もう一度のタップかEscキーで閉じる。
- 図や画像が後から入って会話欄が伸びた場合も、末尾を表示している間は自動追従する。
- 寸法は文字サイズ（em）と画面比（vw、vh）だけで決め、画面の大きさを決め打ちしない。縦440pxの車載ディスプレイ、フルHDや4KのPCブラウザ、スマートフォンで同じ部品を使う。

読み上げは、画面と同じ本文から地の文だけを取り出して行う（`response_text.py` の `SpeechStreamFilter`）。

- 読み上げないもの：コードブロック（mermaidの図、SVGを含む）、行頭から書いたSVG、表、区切り線、画像、URL、内部引用タグ、出典一覧。
- 記号を外して読むもの：見出し、箇条書き（チェックボックスを含む）、引用、強調、インラインコード、リンク（表示文字だけを読む）。
- 応答はどこで分割されて届くか分からないため、行頭だけでは図や表の始まりか決められない間と、リンクやURLが書きかけの間は、続きが届くまで読み上げへ回さない。それ以外は、行が終わる前でも句読点や空白まで届いた分を先に読み上げへ回し、最初の一言を遅らせない。
- 母艦での読み上げ、遠隔端末向けの音声合成、未読応答の読み上げのすべてで同じ取り出し方を使う。

エージェントには、既定のシステム指示で「画面はMarkdown、mermaidの図、SVG、画像を表示できること」「目で見た方が伝わる内容は図や表を積極的に使うこと」「図・表・コードは読み上げられないので、要点は必ず地の文で短く話すこと」を伝える。

`dashboard.screensaver_seconds`（内部設定名 `ARGOS_DASHBOARD_SCREENSAVER_SECONDS`）で指定した秒数だけ操作がない場合、通常・SP・Grid画面は待機画面を表示する。0以下なら無効。`dashboard.idle_url`（`ARGOS_DASHBOARD_IDLE_URL`）にHTTP(S)のWebアプリを指定すると全画面iframeで表示し、空なら黒画面にする。天気・監視・カレンダーなどのデータ取得は外部アプリの責務とする。バックライトやHDMI出力は消さない。

待機画面のタイマー・iframe・ブラウザ専用設定UIは `idle_screen.js` に集約する。URLのブラウザ専用設定はlocalStorageの `argos-dashboard-idle-url` に保存し、本体設定より優先する。キーなしは共通URL、空文字は黒画面を意味する。通常・SP・Gridおよび本体設定ページへ共通URLと待機時間をJSONとして埋め込み、script終了文字列を作らないよう `<` をエスケープする。

車載のAndroidアプリ（argos-android）のWebViewで開かれたときは、待機画面をアプリに任せる。アプリは圏外でも出せる車向けの待機画面を持ち、待機中の通信を増やさないため。アプリはARGOSの場所のページにだけ `ArgosHost` を渡し、ページとアプリは次のJSON文字列（`type` で区別）をやりとりする。

| 向き | `type` | ほかの項目 | 意味 |
|---|---|---|---|
| ページ → アプリ | `hello` | `version`（今は 1） | 待機画面の判定をアプリに任せる。`ArgosHost` があれば読み込み時に送る |
| アプリ → ページ | `config` | `idle_seconds`（1以上の整数） | 待機に入るまでの秒数。受けた後はページの待機画面を出さず、表示中なら閉じる |
| ページ → アプリ | `idle` | なし | 動きがない状態が `idle_seconds` 続いた（通常の待機画面と同じ判定） |
| ページ → アプリ | `active` | なし | `idle` を送った後に動きがあった（操作・新しい表示や通知・録音や処理や読み上げ） |
| アプリ → ページ | `resumed` | なし | アプリが自分の理由（画面のタッチ・PTT）で待機画面を閉じた。ページは `active` を返さず待ち時間を数え直す |
| ページ → アプリ | `mute` | `muted`（真偽値） | ダッシュボードのミュートが変わった。最初の状態を受け取ったときと、変わったときだけ送る。アプリは true の間、自分で鳴らす返事の声を止める。ミュートボタンを押したときは母艦の返事を待たずに true を送り、失敗したら母艦の状態に戻す。解除は母艦が受け付けてから送る |
| アプリ → ページ | `ptt` | `recording`（真偽値） | アプリの PTT の録音が始まった（true）・終わった（false）。true の間、ページは母艦の状態を待たずに「録音中」の状態枠を出す。ブラウザ自身の録音・処理・再生の状態があればそちらを優先する |

`mute` を先に送るのは、車の回線では母艦の返事が遅れ、その間もアプリが声を鳴らし続けてしまうため。

`ptt` を受けるのは、母艦の「録音中」がアプリの新しい接続と stt-gateway の準備の後に回線越しに届くため、押してから枠が出るまで遅れて見えるから。枠はページ自身の CSS で描くので、後から母艦の「録音中」が届いても同じ枠が続く。

`config` を受けるまでは、ページは通常どおり自分の待機画面を使う。`ArgosHost` がないブラウザ（家のキオスクなど）では何も送らない。形の不正な知らせ・知らない `type` は無視し、アプリへ送れなかったときも会話画面はそのまま使える。

iframeは待機中だけ生成し、復帰時に破棄する。sandboxはスクリプトと元のオリジンを許可し、親画面への移動・ポップアップ・フォーム送信を許可しない。Referrerは送信しない。フォーカス移動とポインター入力はiframeへ渡さず、復帰操作は親画面が受ける。認証付きURL・HTTP(S)以外のURLと、HTTPS親画面からHTTPへの埋め込みは受け付けない。表示先は信頼できるWebアプリに限定する。

タッチ、ポインター、キー、ホイール操作、録音・応答処理、音声再生、PTTのdisplay_activity更新、新しい通知で待機表示を解除する。初回状態や定期的なSSE更新だけでは解除しない。録音・応答処理・再生・中央通知・設定表示中などは待機へ移行しない。マイクOFF中のPTTは、録音や本人確認を開始せず表示だけを解除する。

URL指定時は読み込み中に時計を表示し、iframeのloadイベントで表示を切り替える。errorイベントまたは15秒の読み込みタイムアウトでiframeを破棄し時計を維持する。CSP・X-Frame-OptionsやHTTPエラーがloadとして通知されるケースは自動検知できないため、表示先の埋め込み許可は運用側で確認する。
左側のブランド領域には読み上げミュートボタンを表示する。ボタンはARGOSロゴ直下の操作行に置き、狭い画面でも折り返して見切れないようにする。通常時の文言は「ミュート」とし、薄いグレーで表示する。ミュート中は文言を「ミュート中」に変え、黄色の枠で強調する。操作は `POST /api/control` で受け付け、`mute`、`unmute`、`toggle_mute` をサポートする。このAPIも `ARGOS_DASHBOARD_TOKEN` によるBearer認証を必須とする。インストーラーは `config.yaml` の `dashboard.token` が空の場合、`--apply` または `--update` 実行時にランダムなトークンを自動生成する。ミュートON時は再生中の音声を停止し、読み上げ待ちの残りの文も読まずに捨てる。ミュート中に届いた応答は画面にだけ表示して読み上げず、応答が終わればすぐ待機中に戻す（解除を待つと応答が終わらず、状態が「考え中」のまま残るため）。解除しても、ミュート中の応答はさかのぼって読み上げない。音声コマンドによるミュート切替は行わない。ミュート状態はボタン表示で示し、録音中、考え中、読み上げ中などの動作ステータスは上書きしない。変更したミュート状態は `ARGOS_AUDIO_STATE_PATH` のJSONへ保存し、ARGOS再起動後に復元する。
同じ領域にマイクOFFボタンを表示する。操作は `enable_microphone`、`disable_microphone`、`toggle_microphone` で受け付ける。マイクOFF中はPTT押下とウェイクワード検知による録音を行わず、進行中の録音があれば破棄する。ただしマイクOFF中でもPTT押下でスクリーンセーバー（黒表示）だけは解除する。これは読み上げミュートとは独立した一時停止で、再起動後の永続化はしない。
左側パネルにはフォントサイズ切替ボタンを表示し、ダッシュボードの主要テキストを `小`、`中`、`大`、`特大` から選べるようにする。選択値はキオスクブラウザのローカルストレージへ保存し、画面再読み込み後も維持する。未保存時は `ARGOS_DASHBOARD_DEFAULT_FONT_SIZE` を初期値にする。切替対象は会話欄、通知欄、現在スロット、状態表示、スロットチップなどの可読性に関わるテキストとする。
左側パネルの `CURRENT SLOT` にはセッションリセットボタンを表示する。誤操作防止のため、1回目のタップで確認表示に切り替え、5秒以内にもう一度タップした場合だけ `POST /api/control` に `{"action":"reset_agent_session"}` を送る。この操作は現在スロットのエージェントセッションIDだけを削除し、ダッシュボードに残っている会話履歴や通知は削除しない。リセット後の次回エージェント呼び出しは新規セッションとして開始し、完了時に通常どおり新しいセッションIDを保存する。
左側パネルの左端には読み上げ音量の縦スライダーを表示する。スライダーは `POST /api/control` に `{"action":"set_volume","volume":0..100}` を送信し、ARGOS本体の `AudioPlayer` が16bit PCM WAVを小分けに再生しながらソフトウェア音量を反映する。これにより `plughw` 直指定でALSAミキサーを通らない出力でも、再生中の次の小さい再生ブロックから読み上げ音量を変更できる。ALSAミキサー操作は `AUDIO_OUTPUT_CARD` が設定されている場合はそのカード、未設定の場合はデフォルトミキサーへベストエフォートで送る。起動時は `ARGOS_AUDIO_STATE_PATH` の保存済み音量を優先し、保存済み音量がない場合だけ `AUDIO_OUTPUT_VOLUME` を初期値として使う。保存値が壊れている場合は無視する。
左側パネルには、時刻、状態、カレントスロットの順で縦並びに表示し、現在スロットのproviderに対応する利用枠取得コマンドが設定されている場合だけ、その真下にLLMエージェント利用枠を表示する。リモートスロットでは `remote_provider` に対応するローカル利用枠を表示するため、接続先でも同じアカウントを使う構成を前提とする。設定名は `ARGOS_AGENT_USAGE_COMMAND_<PROVIDER>` とし、例として `ARGOS_AGENT_USAGE_COMMAND_CODEX`、`ARGOS_AGENT_USAGE_COMMAND_ANTIGRAVITY`、`ARGOS_AGENT_USAGE_COMMAND_CLAUDE` を使える。コマンドは標準出力へJSONを返し、`{"5hour":{"remain_percentage":95.18,"use_percentage":4.82,"reset_at":"06/16 10:01"},"weekly":{"remain_percentage":34.57,"use_percentage":65.43,"reset_at":"06/19 06:59"},"other":{"text":"878 credits"}}` の形式を受け付ける。`other`は任意であり、CodexのステータスにCredits欄がない場合も5時間枠と週次枠だけで取得を完了する。5時間枠と週の枠については、使用パーセンテージに応じたプログレスバーで表示する。`ARGOS_AGENT_USAGE_REFRESH_SECONDS` 間隔で現在providerだけを取得し、コマンド失敗時はエラーを表示する。取得処理は表示専用で、エージェント実行やリミット制御は行わない。

左側パネルのARGOSロゴ横にはWi-Fi状態をバーアイコンで表示する。ARGOS本体は `/proc/net/wireless` から電波品質を読み、`iwgetid` でSSIDを取得する。更新間隔は `ARGOS_WIFI_STATUS_REFRESH_SECONDS` で指定し、未接続または取得不能の場合はWi-Fi表示自体を出さない。

左側パネルの日付行には現在地に基づく天気と気温を表示する。天気アイコンは端末フォントに依存する絵文字を使わず、CSSで描画する簡易アイコンを使う。
文字起こし、LLMエージェント、TTSフィルター、VOICEVOX、音声再生で内部エラーが起きた場合は、通知欄へ優先度 `high` の通知を追加する。直前と同一のエラーは重複追加しない。また、LLMエージェントからの応答取得でエラーが発生した際は、リミット制限エラー（`rate limit`、`quota`、`limit`など）であれば「リミット制限に達しました。」、その他の一般エラーであれば「エージェントの応答取得に失敗しました。」と音声で読み上げて報告する。

キオスク表示は `argos-dashboard-kiosk.service` をユーザーsystemdへインストールして常駐させる。Chromiumが異常終了した場合は自動再起動する。キオスク画面では管理ポリシーで翻訳UI、Googleサインイン、同期UI、パスワード保存を無効化し、ダッシュボード上のマウスカーソルを非表示にする。タッチディスプレイでブラウザ標準のスワイプスクロールを利用できるよう、Chromiumには`--touch-events=enabled`を渡す。起動時は `xset` と `gsettings` を使い、UbuntuとRaspberry Pi OSの両方でスクリーンセーバー、DPMS、ロック画面を可能な範囲で無効化する。
Chromiumは接続待ち画面 `scripts/kiosk-splash.html` をsnapからアクセス可能な `~/snap/chromium/common/argos-dashboard-kiosk/` へコピーし、 `#target=<エンコード済みダッシュボードURL>` 付きで開く。配置先は起動スクリプトから動的に解決し、`/opt/argos`以外へインストールした端末でも別コピーを作らず利用できる。転送先はローカルファイル名として解釈されないURLフラグメントへ渡し、認証キーを含む場合もFile not foundを防ぐ。接続待ち画面は旧版の `?target=` も受け付ける。`/api/health` へ2秒間隔で疎通確認（`no-cors` のため401でも到達扱い）を行い、母艦へ到達できたら `target` のURLへ自動遷移する。これにより起動直後やネットワーク未接続時にChromiumのオフラインエラー画面（操作手段のないキオスクでは復帰不能）が表示されるのを防ぐ。同ファイルはリモートキオスク端末（ginger等）へも配布して同じ方式で使う。
接続待ち画面と後述の再接続オーバーレイは、端末ローカルの状態サーバ（argos-terminal内蔵、`http://127.0.0.1:8899/status`）が存在すればWi-Fi・Tailscale・母艦それぞれの接続状態を○×で表示する（無い環境では欄ごと非表示）。
ダッシュボード自身にも接続断オーバーレイを内蔵する。SSE（`/api/stream`）が切断されて8秒以上復帰しない場合、全画面の「再接続中」表示に切り替え、以後3秒間隔で `/api/health` を確認して届き次第自動リロードで復帰する。これによりキオスク端末は表示中に母艦や経路が落ちてもオフラインエラー画面で詰まらず、自動で接続待ち状態→復帰まで遷移する。
タッチパネルはlabwcでHDMI画面へ割り当て、`mouseEmulation=no` にしてタッチ操作によるマウスカーソル表示を抑止する。

カメラ静止画は `/tmp/argos/camera-latest.jpg` に保存する。ダッシュボードHTTPサーバーは `/camera/latest.jpg` で最新画像を配信する。

#### マルチパネル・ダッシュボードとスロット管理

ダッシュボード画面の右側2カラム（中央カラムと右カラム）は、それぞれ独立した「表示スロット（`center`スロットと `right`スロット）」として構成され、任意のコンテンツ（会話、通知、地図、画像など）を動的にマウント・表示できる。

1. **基本（デフォルト）コンテンツとスタック管理**
   - 各スロットは表示スタック（Stack）を持ち、コンテンツを積み重ねて表示・管理する。
   - スロットの最下層（インデックス0）には、システムが常に更新し続けるデフォルトのコンテンツが固定され、削除（Pop）できない。
     - **中央スロット (`center`)**: 既定値は `conversation` (会話履歴)
     - **右スロット (`right`)**: 既定値は `notifications` (通知履歴)
   - 一時的なコンテンツ（地図、画像、Markdown等）を表示する際は、指定スロットのスタックの最前面（末尾）にコンテンツを積み上げる（Push）。
   - 一時コンテンツを「閉じる」と、最前面のコンテンツが取り除かれ（Pop）、自動的に下層にあるコンテンツ（会話や通知）が再表示される。

2. **スロット操作イベント**
   `POST /api/events` やコントロールAPIから、表示を動的に制御する。
   - **表示イベント (`type: "overlay"`)**:
     - `target_slot`: 表示先スロット（`center` または `right`。省略時は `right`）。
     - `overlay_type`: コンテンツ種別（`map`、`markdown`、`image`、`html` など）。
     - `title`: タイトル。
     - `url`: コンテンツURL。
     - `content` / `options` (任意): コンテンツデータやオプション。
     - `replace_top` (任意): `true` の場合、対象スロットに一時コンテンツが既にあれば最前面を差し替え、スタックを増やさない。ナビ地図のズーム変更など、同じ表示を更新する操作で使う。
   - **消去イベント (`type: "clear_overlay"`)**:
     - `target_slot`: 消去対象スロット（`center` または `right`、あるいは `all`）。指定されたスロットのスタックから一時コンテンツを Pop し、非表示（デフォルトコンテンツへの復帰）にする。
     - `all_layers`: 真なら、重なっている一時コンテンツを1つずつではなくすべて消し、既定の表示へ戻す（「全部消して」）。`send_overlay.py --type clear --target-slot all` はこれを付けて送る。既定は偽（一番上の1つだけ消す）。
   - **入れ替えイベント (`type: "swap_slots"`)**:
     - `center` と `right` のスロット表示スタックを丸ごと（または最前面のコンテンツ同士を）左右で入れ替える。

3. **差分更新によるチラつき防止**
   - ダッシュボードのデータ更新時において、各表示コンポーネントは状態（URLやコンテンツ種別など）に変更がない限り、DOMの再生成（`innerHTML` の書き換えや iframe の再読み込みなど）を行わない。
   - 地図（`map.html`）とナビ地図（`nav.html`）は親画面からリロードされず、iframe内部で2秒ごとに `/api/location` を呼び出す自律的な現在地部分更新を維持する。

4. **雨雲レーダー表示（`rain_radar.html`）**
   - `/static/rain_radar.html` は、Leaflet 上に気象庁「高解像度降水ナウキャスト」（`targetTimes_N1.json` の直近実況と `targetTimes_N2.json` の最大60分先予測、5分刻み）を重ねて表示する。ベース地図のペインのみダーク反転フィルターを掛け、雨雲タイル自体は元の降水強度色（弱〜猛烈）のまま透過表示する。
   - 位置指定がない場合は `/api/location` を参照し、現在地が取得できない環境では、`dashboard.rain_radar_default`（`ARGOS_DASHBOARD_RAIN_RADAR_DEFAULT`、「緯度,経度,表示名」）の地点を表示する。設定がない、または読めないときは、既存の地図と同じ東京（`35.6895, 139.6917`）にする。利用者の地域をソースに書かないため、地点は設定で決める。`show_rain_radar.py` が地点を決めてURLの `lat`・`lng`・`label` で渡す。設定はスキル共通の設定（`project_environment()`）から読む。下部コントロールバーはどの解像度でも収まるレスポンシブ配置とし、5分刻みのスライダー操作と自動再生の切り替えに対応する。

5. **現在地取得API (`GET /api/location`)**
   - 既定ではローカルのgpsdを優先し、使えない場合だけGPSデバイスから短時間だけNMEAを読み、現在地をJSONで返す。
   - `ARGOS_LOCATION_PROVIDER=remote` の場合は `ARGOS_REMOTE_LOCATION_URL` から現在地JSONを取得する。
   - リモート現在地JSONは、緯度経度を直下に持つ形式と、`point` オブジェクト配下に持つ形式を扱える。
   - `ARGOS_REMOTE_LOCATION_TIMEOUT_SECONDS` でリモート現在地APIのタイムアウト秒数を指定する。
   - 閲覧キーを設定しているときは、スキルのスクリプトもこのAPIへ `ARGOS_DASHBOARD_TOKEN` のBearerヘッダーを付けて問い合わせる（`dashboard-overlay` の `fetch_current_location` など）。エージェントが現在地を知りたいときは、`current-location` スキルの `current_location` ツールを使う。返事は「現在地は緯度 35.07717、経度 136.99986（12/21 08:21 更新、取得元 remote）」の1行で、座標は小数5桁、更新時刻は日本時間。取れないときは終了コード1で理由を標準エラーに出す（HTTPの失敗はステータスコード、つながらないときは接続先、未取得は「まだ分からない」）。
   - 地図で `follow=1` を指定した場合、`map.html` はこのAPIを2秒ごとに呼び出して現在地マーカーを更新し、ズームレベルが変わる必要がある場合や現在地が画面外にはみ出そうになった時、または目的地の接近や離脱（最接近地点から一定距離離れて目的地ピンが削除された時）による表示の切り替え時のみ、表示範囲を自動調整する。接近しきい値 `near_threshold` や離脱しきい値 `far_offset` をクエリパラメータでカスタマイズできる。
   - ナビ地図（`nav.html`）はこのAPIを2秒ごとに呼び出し、現在地を常に画面中央へ追従させる。`orientation=north` では北を上に固定し、`orientation=heading` では取得できた進行方向を上にする。進行方向が取得できない場合は北上表示に近い挙動へフォールバックする。

6. **説明付き詳細設定画面 (`GET /settings`)**
   - ダッシュボードの「設定」から「本体設定を開く」を選ぶと、`config.yaml`に存在する全項目をカテゴリー別カード形式で変更できる。
   - 各項目には名前だけでなく、用途、変更時の影響や注意を表示する。設定名と説明の全文検索、カテゴリー単位の折りたたみに対応する。
   - トークン、閲覧キー、キーワードハッシュなどの機密値はブラウザへ返さず、「設定済み」とだけ表示する。空欄のまま保存した場合は既存値を維持する。
   - `GET /api/config` と `PUT /api/config` はダッシュボードのBearer認証を必須とする。APIは現在のYAMLに存在する項目だけを更新し、任意の新規YAMLパスは受け付けない。
   - 保存時は既存の設定構造と画面対象外の項目を維持し、`config.yaml.backup-<日時>`へ保存前の内容を退避してから原子的に置き換える。控えは新しいものから5件（`MAX_CONFIG_BACKUPS`）だけ残し、古いものは退避のたびに消す（消せないものは残し、保存は失敗させない）。控えはgitの管理対象外（`.gitignore` の `config.yaml.backup-*`）。
   - 設定は保存だけでは実行中プロセスへ反映されない。画面にはARGOSの再起動が必要であることを表示する。
   - 設定画面の「戻る」はダッシュボードへ遷移した印をクエリで渡す。ダッシュボードはこの場合だけ初回スプラッシュを省略し、単なる画面遷移が本体再起動に見えないようにする。通常起動時や表示復帰時のスプラッシュは維持する。
   - `PUT /api/config` の応答には、今の設定から変わった項目（`changed`）と、エージェントランナーの再起動も必要か（`runner_restart_required`）を含める。エージェントランナーも起動時に `config.yaml` を読むため、`agent.`・`agents.`・`runner.`・`environment.` で始まる項目が変わったら `true` にし、保存時の案内にランナーの再起動が必要なことを加える。
   - 設定画面の「ARGOSを再起動」は、確認のため2回押したとき（1回目から5秒以内）に `POST /api/control`（`action: restart_argos`、Bearer認証）を送る。ARGOS本体は応答を返してから0.5秒後に、終了シグナルを受けたときと同じ手順で部品を止め、`main` が終了コード75で終わる。`argos.service` は `Restart=on-failure` なので、systemdが起動し直す。エージェントランナーなど、別のサービスは止めない。dry-runでは受け付けない。画面は3秒待ってから2秒おきに `GET /api/config` を確かめ、応答が戻ったら再起動の完了を表示する（90秒戻らなければエラーを表示する）。
   - `GET /api/config/audio-devices` は`arecord -l`と`aplay -l`から接続中のマイク・スピーカーを名前付き候補として返す。設定画面では`audio.input_devices`、`audio.device`、`audio.output_device`を候補選択できる。
   - `POST /api/config/test-microphone` は選択マイクを1秒録音してRMS入力レベルを返す。`POST /api/config/test-speaker` は選択スピーカーへ短い確認音を再生する。どちらもBearer認証を必須とし、ユーザーが確認ボタンを押した場合だけ実行する。
   - タッチ操作をマウスドラッグとして通知するディスプレイ向けに、設定カードや説明文を上下へドラッグするとページをスクロールする。入力欄、選択欄、ボタン、リンク、スイッチ、カテゴリー見出しは対象外とし、各部品の通常操作を優先する。説明文や見出しは常時文字選択を無効にし、入力欄とテキストエリアだけ文字選択を許可する。指を離した後は移動速度を上限付きで引き継ぎ、フレームごとに減速する短い慣性スクロールを行う。次のドラッグ開始時には慣性を即停止する。

ダッシュボードは `/static/*` へのGETリクエストを受け取った際、パッケージ内の `static` ディレクトリに配備された静的アセットを適切なMIMEタイプで返す。
- `map.html` (地図): Leaflet.js を使用して、クエリパラメータで指定された座標をダークモード風の地図へ表示する。現在地は青い円形マーカー、目的地は赤いピンで表示する。地図の左下には距離の凡例（メートル法のスケールバー）を常時表示する。`points`（4番目のパラメータ）または `color` パラメータで各マーカーに色（例: `#ff9900` などのカラーコードやカラー名）を指定でき、目的地と経由地を異なる色で表示できる。`label_mode=permanent|hover|popup` でラベルを常時表示、ホバー時表示、タップ時のみ表示から選べる。`follow=1` が有効な場合は現在地に追従し、通常時は全マーカーを収める広域表示とし、特定の目的地に接近しきい値（`near_threshold`、デフォルト2km）以内に近づいた時はその目的地と現在地の拡大表示（ズームイン）にし、最接近地点から離脱しきい値（`far_offset`、デフォルト500m）以上離れた時は、その目的地ピンを地図から自動削除した上で、再び全体表示（ズームアウト）に自動調整する。
- `nav.html` (ナビ地図): Leaflet.js を使用して、現在地を中心へ追従するカーナビ風の地図を表示する。`zoom`、`orientation=north|heading`、`interval` をクエリパラメータで指定できる。通常地図とは別の一時コンテンツとして扱い、中央スロットに `nav.html`、右スロットに `map.html` を同時表示できる。スキルからのナビ表示は `replace_top=true` を指定し、ズーム変更のたびに閉じる回数が増えないよう最前面を差し替える。
- `reader.html` (Markdown): marked.js を使用し、`postMessage` やクエリで受け取ったMarkdownテキストを綺麗にレンダリングする。
- `viewer.html` (画像): クエリで指定された画像URLをアスペクト比維持で表示し、ズームイン・アウト・リセット機能を提供する。

`scripts/show-ttyd-tmux-overlay.py` は `config.yaml` を読み、`tmux` セッションを作成し、`ttyd` で `tmux attach-session` を `127.0.0.1` に公開してから、`overlay_type="terminal"` の表示イベントをダッシュボードへ送る。表示自体は既存の iframe overlay を使う。ダッシュボードHTTPS時は混在コンテンツを避けるため、同じ証明書と秘密鍵でttydもHTTPS起動する。ttyd はブラウザからシェルを操作できるため、既定はローカルホスト公開とし、LANやインターネットへ直接公開しない。

ダッシュボード各スロットの「閉じる」ボタンをクリックすると、フロントエンド側から自動的に `clear_overlay` イベントが送信され、そのスロットがクリアされる。

#### PiSugar モバイル端末（Terminal API）

Raspberry Pi Zero 2 W に PiSugar HAT（LCD・PTTボタン・スピーカー）を載せた `argos-terminal`（別リポジトリ）を、ARGOS母艦の「遠隔ヘッド」として使うためのAPI。母艦の目の前にいなくても、Tailscale等のVPN越しにPTTで話しかけ、応答テキストと音声を端末で受け取る。端末側はSTT・エージェント・TTSを一切持たず、録音WAVの送信・テキスト表示・音声再生・スロット切替だけを担う薄いクライアントとする。

端末からの操作もダッシュボードのリモート操作として扱い、発話・応答・スロット変更はすべて `DashboardState` に記録して既存の `/api/stream` でブラウザにもライブ表示・履歴として残す。これにより後から追跡できる。端末APIはHDMIダッシュボードと同じHTTPサーバー（`ARGOS_DASHBOARD_PORT`、既定8765）上に同居し、認証は同じ `ARGOS_DASHBOARD_TOKEN` を使う。遠隔利用時は `ARGOS_DASHBOARD_HOST` をTailscaleアドレスや `0.0.0.0` へ広げて到達可能にする。端末専用の認証スコープ分離は今後の拡張点とする。

端末APIは以下のエンドポイントを提供する。いずれも `ARGOS_DASHBOARD_TOKEN` によるBearer認証を必須とする。

- `POST /api/terminal/turn`：入力を母艦のエージェントへ渡し、そのターンの結果を **Server-Sent Events** でストリーム返却する。`Content-Type: audio/wav` はSTT→エージェント→TTS、`audio/ogg`（または `audio/opus`）はWAVへデコード後に同じ処理を行う。`Content-Type: text/plain; charset=utf-8` はSTTを省略して本文を直接エージェントへ渡す。`Accept: text/event-stream` を指定するとTTSを省略して文字イベントだけを返す。Accept未指定または `*/*` は後方互換のため音声イベントも返す。受信サイズ上限は `ARGOS_DASHBOARD_UPLOAD_MAX_BYTES` を流用する。未対応の入力形式は415、Opusのデコード失敗は400を返す。イベント種別は次のとおり。
  - `transcript`：STTの文字起こし結果。`{"text": "..."}`。空文字（認識失敗）の場合は `error` を返してターンを終える。
  - `progress`：処理開始時と最初の回答差分が遅い場合の短い声かけ。`{"text": "ちょっと待ってて。", "format": "wav", "url": "/api/terminal/progress-audio/<SHA-256>.wav"}`。音声本体をSSEへ重複送信せず、ブラウザはURLから取得する。
  - `text`：エージェント応答の差分。`{"delta": "..."}`。端末はLCDへ逐次追記する。
  - `audio`：応答を句読点で分割し文単位でTTS合成したWAV。`{"seq": 0, "format": "wav", "data": "<base64>"}`。端末は `seq` 順にキュー再生する。テキスト差分が先行し音声が遅れて届くため、LCD表示が音声より先行する。リクエストヘッダー `X-Argos-Audio: opus` を付けると、各チャンクをOgg Opusへ変換して `{"format": "opus", ...}` で返す（変換失敗時はWAVのまま返すフォールバック付き）。
  - `done`：ターン完了。`{"text": "<応答全文>"}`。途中でスロットが切り替わり、応答を未読に回したときは `"deferred": true` を付ける（下の段落）。
  - `error`：処理失敗。`{"message": "..."}`。スロットが処理中なら `"code": "busy"`、`input_mode=relay` でロック中なら `"code": "locked"` を付ける。
  - クエリ `input_mode=relay` は、チャットなど、ARGOS の前にいない人からの相談に使う。スロットの指定と文字の入力が必要。本人確認の合言葉として照合せず、状態枠・画面の消灯・高速振り分けに触れず、音声を作らず、相談と答えをログに出さない。
- `GET /api/terminal/stream`（WebSocket）：押している間の音声を受け取りながら stt-gateway の `/stream` へ流し、話している最中の相槌・文字起こし・最初の返事と、その後のエージェントの返事を返す。今は argos-android の PTT だけが使う。Web の🎤ボタンとページの PTT キーは、これまでどおり `POST /api/terminal/turn` を使う。詳しくは下の「端末からのストリーミング」。
- `GET /api/terminal/slots`：エージェントスロット一覧と現在スロットを返す。`is_private` のスロットは一覧に出さず、履歴と選択でも、ないものとして扱う。`{"slots": [{"name": ..., "provider": ..., "active": bool}], "current": {"name": ..., "provider": ...}}`。
- `GET /api/terminal/history?name=<name>&provider=<provider>`：指定スロットの会話履歴を返す。ARGOS間のリモートスロット切替時に使用する。
- `GET /api/terminal/progress-audio/<SHA-256>.wav`：`progress`イベントが参照する短いWAVを返す。Bearer認証を必須とし、`Cache-Control: private, max-age=31536000, immutable`と内容ハッシュのETagを付ける。同じ文言と話者から同じ音声が生成された場合は同じURLになり、ブラウザごとの初回取得後は再送しない。サーバーは直近64音声だけをメモリ参照用に保持し、TTS合成結果自体は既存のディスクキャッシュを使う。
- `POST /api/terminal/slots/next`：`ptt_cycle`がtrueの次のエージェントスロットへ巡回切替し、切替後の現在スロットを返す。全スロットがfalseの場合だけ全件を対象とする。端末のPTTダブルクリックに対応する。
- `POST /api/terminal/slots/previous`：`slots/next`と同じ対象を逆順にたどり、前のエージェントスロットへ切り替えて切替後の現在スロットを返す。端末のメディアボタンの曲戻しに対応する。`slots/next`と同じく母艦側では切替を案内しない。
  - `slots/next`・`slots/previous`の応答は、`Accept`に`text/event-stream`を含むときだけSSEにする。含まないときは、従来どおり切替後のスロット一覧をJSONで返し、切替先の未読応答は母艦で読み上げる。
  - SSEのイベントは順に、`slot`（`{"text": "<スロット名>に切り替えました", "slots": [...], "current": {...}}`）、`audio`（案内の音声）、未読応答があれば`text`（全文）と文ごとの`audio`、最後に`done`（`{"text": "<未読応答の全文。なければ空>"}`）。未読応答は母艦で読まず、取り出した時点で未読表示を消す。音声の形式と`Accept`による音声の省略は`/api/terminal/turn`と同じ（`X-Argos-Audio: opus`でOgg Opus、テキスト系だけを求めたら`audio`を送らない）。途中で失敗したら`error`を送る。
  - クエリ `unread=keep` を付けると、切り替えるだけで、未読応答をどこでも鳴らさず未読のまま残す（JSONの応答のとき。`slots/select` も同じ）。切り替えたあとの読み上げを呼び出し元が進めるときに使う。
- `POST /api/terminal/slots/select`：`{"name": "...", "provider": "..."}` で指定したスロットへ切り替える。母艦のスロット状態を共有するため、切替はダッシュボードや目の前の端末にも一貫して反映される。
  - 未読応答は、切り替えた画面だけで鳴らす。母艦のスピーカーや通知の受け口（ほかの ARGOS など）では鳴らさない。選んだ利用者がその画面の前にいるため。
  - 本文に `"receive_unread": true` を付けたとき（ダッシュボード左側の `CURRENT SLOT` 一覧）は、SSEで返す。イベントは順に、`slot`（`{"text": "", "slots": [...], "current": {...}}`）、未読応答があれば `text`（全文）と文ごとの `audio`、最後に `done`。切替の案内は付けない（利用者は画面で選び先を見ている）。音声の形式と `Accept` による音声の省略は `slots/next` と同じ。画面は受け取った音声を、選んだスロットの音声として自分で鳴らす。
  - 付けないとき（リモートスロットとして使うほかの ARGOS）は、切替後のスロット一覧をJSONで返す。未読応答はどこでも鳴らさない。選んだ側は履歴で応答を見るため、未読表示は消す。
  - どちらも、母艦がミュート中なら音声を作らず、本文だけを返す。

ヘッダー `X-Argos-Notice-Listener: 1` を付けた要求（スマホのアプリ）は、ダッシュボードのミュートに従う。アプリは自分で声を鳴らすため、母艦のミュートだけでは止まらないから。ほかの端末やブラウザの動きは変えない（ブラウザのダッシュボードは、ミュートを受けて自分で再生を止める）。

- `POST /api/terminal/turn`・`slots/next`・`slots/previous`・`slots/select`：ミュート中に受けた要求は、テキスト系だけを求めたときと同じく声を作らず、本文だけを返す。
- 応答の途中でミュートになったら、そこから先の `audio`・`backchannel`・`progress` を送らない。`text` と `done` は最後まで送るので、本文は欠けない。ミュートで声を止めた応答は、未読には回さない。
- `GET /api/terminal/stream`：ミュート中は、相槌（`backchannel`）・`progress`・`audio` を送らない。声の合成は止めず、送る直前に外す。

端末ターンはローカル録音と同じ本人確認ゲートを通す。母艦がロック中（本人確認が有効かつ未認証）の場合、端末の発話はLLMエージェントへ渡さず本人確認用として扱う。音声キーワードが一致すれば母艦と共有の認証状態を解除し、`text` で「本人確認しました。」を返して `done` で終える。解除できなければ `error` で本人確認を促す。顔認証は母艦のカメラに依存するため、遠隔端末からの実質的な解除手段は音声キーワードになる。認証状態は母艦と端末で共有するため、どちらで解除しても両方が解除される。本人確認が無効な場合はこのゲートを素通りする。

母艦は端末ターンを現在スロットのエージェントセッションで実行するため、目の前の端末・ダッシュボード・PiZero端末は同じ会話コンテキストを共有する。端末ターンがRunnerジョブを作成する場合は `response_target=terminal` を保存する。合成音声は母艦のスピーカーでは再生せず、SSEの `audio` イベントとして端末へ返す（`text` はブラウザ用に `DashboardState` にも積む）。処理の進行に合わせて母艦ダッシュボードの状態枠も更新する（文字起こし中=`transcribing`→考え中=`thinking`→読み上げ中=`speaking`、完了で待機へ戻す）。端末APIは `ARGOS_DASHBOARD_ENABLED=true` のときだけ有効になる。

スロットを指定しない端末ターン（現在スロットへの発話）で、応答を待つ間や応答の途中に利用者が別のスロットへ切り替えたら、母艦のPTTと同じく、元のスロットの応答をその端末で鳴らさない。待機の進捗音声を送らず、応答の合成をやめ、残りの応答は `text` だけで返す。応答全文は元のスロットの未読応答（`_pending_slot_speech`）にして未読表示と「応答完了」の通知を出し、`done` に `"deferred": true` を付ける。そのスロットへ戻したときに、切替の案内に続けて読み上げる。スロットを指定した端末ターン（グリッドの画面など）は、選択中のスロットと関係なく最後まで鳴らす。

ダッシュボードの会話欄下部からテキストを送信できる。ブラウザは `text/plain` と `Accept: text/event-stream` を使うため、STTとTTSを実行せず、同じスロット・同じ会話コンテキストへ文字で質問し文字で回答を表示する。

`conversation_history.enabled`がtrueの場合、回答完了時に全スロットの表示履歴を`conversation_history.path`へJSON保存し、起動時に復元する。復元して画面に出すのは、`agent.slots`に今あるスロットの履歴だけ。設定から外したスロットの履歴は画面に出さず、保存ファイルには残し続ける（そのスロットを設定へ戻すと履歴も戻る）。ストリーミング差分ごとには書き込まず、`conversation_history.max_messages`をスロットごとの保持上限とする。リモート履歴は保存済み履歴へ重複排除して追加し、接続先再起動後の空履歴でローカル保存を消さない。Raspberry Piなど書き込みを抑えたい端末ではfalseのまま利用できる。

`conversation_memory.enabled`がtrueの場合、設定画面から現在履歴の引き継ぎを開始できる。現在セッションへ要約を依頼し、要約を`conversation_memory.path`へ保存してからセッションをリセットする。保存した要約は次回プロンプトへ一度だけ付与し、応答完了後に削除する。要約生成に失敗した場合はセッションをリセットしない。
ダッシュボードでは入力欄横のマイクボタンをタップして録音を開始し、再度タップして停止・送信できる。また、キーボードやUSBペダル等の長押し操作（Push-To-Talk: PTT）に対応し、`Space` キーや `F13`〜`F24` キーを押し続けている間録音を行い、キーを離した時点で録音停止・自動送信する。キー押下直後は物理PTTと同じく画面状態を「録音中」へ変更し、ブラウザのマイク許可待ちや早いキー解放でも録音停止を取りこぼさない。PTT押下時は物理PTT・キーボードともに進行中の読み上げをキャンセルする。ブラウザPTTでは回答ごとの再生世代を無効化し、その回答について既に再生中の音声と後から届く未再生音声を破棄する。一方、SSEは切断せずテキスト差分と完了イベントを最後まで受信するため、画面の回答は欠けない。読み上げ中は画面状態を「読み上げ中」とし、サーバーの待機状態とは別にブラウザの録音・処理・再生状態を優先表示する。操作ボタンの可否も同じブラウザ状態から算出し、表示だけ待機中へ戻る競合を防ぐ。テキスト入力欄（`<input>`、`<textarea>` 等）にカーソル/フォーカスがある場合は通常の文字入力（スペース等）を優先し、PTT動作を抑止する。Safariの `audio/mp4`、Chrome系の `audio/webm`、Opus音声は母艦でffmpegを使ってWAVへ変換し、既存のSTTへ渡す。応答は端末ターンAPIのSSEからWAVチャンクを受信し、Web Audio APIで順次再生する。マイク許可と録音にはHTTPSのセキュアコンテキストを必要とする。
テキスト送信中の操作制限はスロット単位で管理する。処理中に別の空きスロットへ切り替えた場合、そのスロットでは続けてテキストを入力・送信できる。元スロットの回答が裏で完了した場合は未読にしてスロット表示を強調し、完了通知を追加する。スロット切替時は旧スロットの一過性状態を無効化し、選択先が空いていれば待機表示へ戻す。
送信が母艦へ届かなかった場合は、入力欄の上に理由を表示する。通信自体に失敗したときは「母艦に繋がらないみたい」と表示し、母艦がエラーを返したときは応答の `error` 本文をそのまま見せる。表示は次の送信まで残し、入力した本文は失われないよう入力欄へ戻して再送できるようにする。母艦へ届いた後の進行状況とエラーは、音声ターンと同じく状態枠と通知欄へ反映されるため、リモートで開いている別のダッシュボードからも追跡できる。この画面表示は、端末（`argos-terminal`）が送信失敗時にLCDへ「母艦に繋がらないみたい」を出しLEDをエラー色にするのと同じ役割を担う。

Codex CLI が最終回答前に `item.completed`（`agent_message`）イベントを出す場合、`ARGOS_CODEX_STREAM_MODE=stream`（既定）であればARGOSはその差分を順次処理する。途中イベントを一切取得できない場合や `final` モードの場合は、完了後の出力を句読点単位で分割して読み上げる。

エージェント呼び出し直後は、ARGOS が短い進捗メッセージを読み上げる（provider共通）。stt-gateway のストリーミング（`STT_GATEWAY_STREAM=true`）で受け取った最初の返事（`ack`）があれば、それを開始メッセージにする（「stt-gateway」の「ストリーミング」を参照）。最初の返事がないときは、発話の語尾を規則ファイル `src/argos/services/acknowledgement/rules.yml`（語尾の一覧と一言の組）と照らし、合った一言を読み上げる（「〜調べて」なら「すぐ調べるね。」）。上から順に照らし、最初に合った規則を使う。どれにも合わないとき、ファイルがないとき、書き方が壊れているときは、候補からランダムに選ぶ（壊れているときはファイルの場所を警告に記録する）。規則ファイルは発話のたびに読み直すため、書き換えは ARGOS を再起動しなくても次の発話から効く。応答本文が届く前に待機時間が長くなった場合は、`ARGOS_AGENT_PROGRESS_FIRST_DELAY_SECONDS` 後から `ARGOS_AGENT_PROGRESS_INTERVAL_SECONDS` 間隔で追加の待機メッセージを読み上げる。進捗音声の有効/無効は `ARGOS_AGENT_PROGRESS_VOICE` で切り替える。読み上げるフレーズは `ARGOS_AGENT_PROGRESS_START_PHRASES` と `ARGOS_AGENT_PROGRESS_WAIT_PHRASES`（セミコロン/改行区切り）で上書きでき、未設定なら組み込みの既定フレーズを使う。これらの設定は旧 `ARGOS_CODEX_PROGRESS_*` 名も後方互換で読み込む（新名が優先）。メッセージはAI名を出さず、「確認するね」や「もう少し待ってね」のように音声で聞きやすい短い言い方を複数候補からランダムに選ぶ。Web音声ターンではエージェント差分の読取だけを別スレッドで行い、最初の差分を待つ間もSSE接続へ`progress`イベントを返す。応答本文の差分が届いた時点で進捗メッセージは停止し、進捗メッセージの再生完了を待ってから通常の応答読み上げに切り替える。

### 発話時の挨拶

ARGOS は最初の発話処理時と正常終了時に最終利用時刻を `ARGOS_GREETING_STATE_PATH` のJSONへ保存する。発話処理時は前回利用時刻と現在時刻から挨拶を選ぶ。起動しただけでは挨拶しない。

- 前回利用から10分未満: 挨拶なし
- 同日で10分以上3時間未満: `おかえり。`
- 同日で3時間以上: `久しぶり。お疲れさま。`
- 初回または日付変更後: 時間帯に応じて `おはよう。`、`こんにちは。`、`こんばんは。`

### 本人確認

`ARGOS_AUTH_ENABLED=true` の場合、ARGOS は本人確認が済むまで発話をCodexへ送らない。ロック中の発話は本人確認だけに使い、顔認証・音声キーワードのどちらで解除できても、その発話自体はCodexへ送らない（用件は解除後に改めて話す）。`ARGOS_AUTH_KEYWORD_HASH` と一致した場合にロックを解除する。Codexへ発話を送るのは、その発話の開始時点で既に認証済みだった場合だけとする。

音声キーワードはPBKDF2ハッシュとして保存する。ハッシュ作成は `uv run scripts/hash-auth-keyword.py` を使う。`ARGOS_AUTH_KEYWORD_HASH` はセミコロン、カンマ、改行区切りの複数ハッシュを受け付け、STTが `唐揚げ` を `からあげ` のように表記ゆれさせる場合も、許可したい表記のハッシュを追加できる。認証済みの有効期限は `ARGOS_AUTH_TRUST_SECONDS` で指定し、既定は30分とする。待機中に有効期限が切れた場合は、HDMIダッシュボードの状態表示を自動で `ロック中` へ戻す。連続失敗が `ARGOS_AUTH_FAILURE_THRESHOLD` に達した場合は警戒通知を出す。

`ARGOS_AUTH_FACE_ENABLED=true` の場合、起動時とロック中の発話時にカメラ照合を試す。照合に成功した場合は音声キーワード解除と同じく認証済み状態へ遷移する。ただしその発話は本人確認のためのものとみなし、Codexへは送らない（用件は解除後に改めて話す）。照合に失敗した場合は、同じ発話を音声キーワードとして検証する。ロック中の発話が空文字（PTT短押しなど）だった場合は、顔認証だけを試し、音声キーワード照合は行わない（無言で失敗回数を増やさない）。

顔検出確認は `uv run scripts/check-face-detection.py` で行う。撮影画像は `/tmp/argos/camera-latest.jpg` にもコピーする。顔サンプル登録は `uv run scripts/enroll-face-auth.py --count 5` で行う。撮影は `ARGOS_AUTH_FACE_CAPTURE_COMMAND` を使い、登録サンプルは `ARGOS_AUTH_FACE_SAMPLES_DIR` に保存する。登録時は顔が1つだけ検出された画像から、顔領域だけの指紋を保存する。顔検出にはOpenCVを使う。インストーラーはARGOS本体を `uv sync --extra face` で同期し、OpenCVを標準導入する。OpenCVが未導入、顔が検出できない、または複数の顔が検出された場合は顔認証を失敗扱いにして音声キーワードへフォールバックする。現段階の顔照合はローカル顔画像指紋の簡易比較で、しきい値は `ARGOS_AUTH_FACE_THRESHOLD`、必要一致数は `ARGOS_AUTH_FACE_MIN_MATCHES` で調整する。

顔認証に失敗し、撮影画像が残っている場合は、画像を `/tmp/argos/camera-latest.jpg` へコピーし、ダッシュボードの通知に `/camera/latest.jpg` として表示する。

`ARGOS_AUTH_FACE_DETECTOR_MODEL_PATH` と `ARGOS_AUTH_FACE_RECOGNIZER_MODEL_PATH` の両方が存在する場合は、OpenCV YuNet で顔検出し、SFace の128次元特徴量で照合する。モデルは `uv run scripts/download-face-models.py` で `~/.local/share/argos/face-models/` に取得する。SFace照合はコサイン類似度を使い、しきい値は `ARGOS_AUTH_FACE_SFACE_THRESHOLD` で指定する。モデルがない場合は従来の明暗指紋方式へフォールバックする。
撮影画像の向きは `ARGOS_AUTH_FACE_IMAGE_ROTATION` で補正する。指定できる値は `0`、`90`、`180`、`270` とする。

起動後に未認証の場合は、まず「本人確認をしてください。」と案内する。`ARGOS_AUTH_WARNING_DELAY_SECONDS` の秒数が過ぎても未認証なら、警告音と本人確認案内を `ARGOS_AUTH_WARNING_INTERVAL_SECONDS` 間隔で繰り返す。`ARGOS_AUTH_ALERT_DELAY_SECONDS` を超えたら、ダッシュボード状態を `alert`、表示名を `警戒中` にして「警戒モードに入りました。本人確認してください。」と案内する。本人確認に成功したら警告音タイマーを停止する。本人確認の連続失敗がしきい値に達した場合も同じく警戒状態へ切り替える。
PTT録音中は本人確認の繰り返し案内と警告音を再生しない。これにより、案内音声がマイクへ回り込んで音声キーワード認識を妨げることを避ける。ただし、本人確認でロック中の状態でPTTボタンが押された（録音開始した）場合は、認証実績の有無にかかわらず、ボタンを押した瞬間に非同期で短い警告チャイム（警告音）を再生し、ユーザーにロック中であることを即座に通知する。

本人確認の連続失敗がしきい値に達した場合は、ダッシュボードへ警戒通知を出し、`ARGOS_AUTH_ALERT_COMMAND` が設定されていれば外部コマンドを実行する。コマンドには `{source}`、`{message}`、`{image_path}` を埋め込める。Slack、SMS、電話などはこのコマンド先のスクリプトで実装する。

## 状態遷移

- `IDLE`: 待機
- `LISTENING`: PTT 押下中、録音中
- `BUSY`: STT、Codex、TTS の処理中

短押し1回は録音を破棄する。短押し2回は録音として扱わず、Codex スロット切替に使う。短押しとダブルクリックの判定時間は `ptt.double_click_max_press_seconds`（1回の押下の長さの上限、既定0.35秒）と `ptt.double_click_max_gap_seconds`（1回目を離してから2回目を離すまでの上限。ロック中は2回目を押すまで。既定0.5秒）で決め、GPIO・Bluetoothメディアボタン・製品ID別の入力機器のすべてに同じ値を使う。反応の遅いBluetoothボタンでも2回押しを取りこぼさないよう、設定で延ばせるようにしている。間隔の上限は、1回押しを確定する（録音を破棄する、ロック中の短押し録音を本人確認へ渡す）までの待ち時間でもあるため、延ばすとその分だけ確定が遅れる。0以下の値は起動時に設定エラーとする。ただし本人確認でロック中の場合は、短いキーワード発話を取りこぼさないよう、短押しでも録音として扱う。この場合は短押しキャンセルやダブルクリック切替より本人確認録音を優先する。

`BUSY` 中にPTTを押した場合は、再生中の音声をキャンセルしてすぐ `LISTENING` に遷移する。短押しで離した場合は録音を破棄し、TTSキャンセルだけの操作として扱う。TTSキャンセル後も実行中エージェントの応答取得とダッシュボードへの保存は継続するため、スロット切替で裏に回った応答も未読として残る。ユーザがそのまま押し続けると録音を継続し、PTT解放時に通常どおり文字起こしとCodex実行へ進む。

前回のSTT、Codex、TTS処理が終了したときは、状態がまだ `BUSY` の場合だけ `IDLE` に戻す。処理終了と同じタイミングで次のPTT録音が始まって `LISTENING` になっている場合は、その状態を維持して解放イベントで録音を停止できるようにする。

録音WAVは `/tmp/argos/utterance-*.wav` のユニークな一時ファイル名で作成する。固定名を使わないことで、前回録音のSTT処理中に次の録音が始まっても、次の録音開始処理が前回録音ファイルを削除しないようにする。STTゲートウェイへ送るmultipartファイル名も実際の録音ファイル名に合わせる。録音をキャンセルした場合はその録音ファイルを削除し、STT処理に渡した録音ファイルも処理終了時に削除する。異常終了などで残った古い録音一時ファイルはARGOS起動時に削除する。
短い本人確認キーワードはSTT側で空文字になりやすいため、録音停止後にWAVヘッダーを修復し、前後へ短い無音を追加してから文字起こしへ渡す。

`ARGOS_PTT_GPIO` が空欄の場合、GPIO PTT入力は初期化しない。UbuntuなどGPIOがない環境ではこの設定にして起動できるようにする。値がある場合、GPIO入力は gpiozero のコールバックに処理を直接ぶら下げず、ポーリングした押下/解放エッジをキューに積み、別スレッドで順番にアプリへ渡す。これにより、録音開始やキャンセル処理中でも物理解放イベントを取り逃がしにくくする。

GPIO入力は起動直後の本人確認案内を読み上げる前に初期化する。これにより「本人確認してください」の読み上げ中にPTTを押した場合も、読み上げを止めて録音を開始できる。

## systemd ユニット

`systemd/argos.service` は Raspberry Pi 上で ARGOS を常駐させるための配布用ユニットテンプレートである。`scripts/install-systemd-services.sh` が `@PROJECT_DIR@`、`@ARGOS_USER@`、`@ARGOS_GROUP@`、`@USER_HOME@` を置換して `/etc/systemd/system` へ配置する。既定の本番配置先は `/opt/argos` とする。開発環境では `ARGOS_PROJECT_DIR=/home/<user>/argos` のように指定して同じテンプレートを使う。

- `User`、`Group` は `ARGOS_SERVICE_USER` と `ARGOS_SERVICE_GROUP` で指定し、未指定時は `argos` とする
- systemdユニットを有効化する前に、指定したサービスユーザーとグループをOS側に作成する
- `WorkingDirectory=/opt/argos` を本番の既定作業ディレクトリにする
- ARGOS本体、Agent Runner、キオスクのsystemdユニットはルート`.env`を読まず、`WorkingDirectory`の`config.yaml`を共通設定として直接読み込む
- `ExecStart=/opt/argos/.venv/bin/argos` でプロジェクトの仮想環境内コマンドを起動する
- `PATH` にサービスユーザーの `.local/bin` と `.cargo/bin` を含め、Codex CLI を解決できるようにする
- `network-online.target`、`tailscale-online.target`、`sound.target` の後に起動する
- ホスト固有のautosshなどへ依存する場合は、ソースのユニットではなく実機側のsystemd drop-inで `After` と `Wants` を追加する
- 異常終了時は `Restart=on-failure` で再起動する

`systemd/argos-agent-runner.service` は Agent Runner をARGOS本体とは別に常駐させるための配布用ユニットテンプレートである。

- `User`、`Group`、`WorkingDirectory` は ARGOS本体のユニットと同じ置換値を使う
- `ExecStart=/opt/argos/.venv/bin/argos-agent-runner` でRunnerを起動する
- 異常終了時は `Restart=on-failure` で再起動する

Runnerを使う場合は、`argos-agent-runner.service` を有効化したうえで、ARGOS本体側に `ARGOS_AGENT_RUNNER_URL=http://127.0.0.1:28765` と `ARGOS_AGENT_RUNNER_TOKEN` を設定する。Runnerを使わない場合、ARGOS本体は従来どおり直接エージェントCLIを起動する。

`ARGOS_AGENT_RUNNER_TOKEN` が空の場合、Runner APIは認証なしで全リクエストを受け付けてしまうため、インストーラーは `--apply` または `--update` 実行時に空ならランダムなトークンを自動生成する。ARGOS本体とRunnerは同じ `config.yaml` を読むため、生成されたトークンは自動的に両者で共有される。Bearer認証の比較は `hmac.compare_digest` による定数時間比較で行う。また、Runner APIのリクエスト本文は1MiBを上限とし、サイズ超過や不正JSONは400で拒否する。

実運用前に `uv sync` で `.venv/bin/argos` を作成し、`config.yaml` を実機向けに設定する。GPIO や音声デバイスへのアクセスで権限エラーが出る場合は、サービスユーザーを Raspberry Pi 側の `gpio` や `audio` グループに追加してから再ログインする。

## 音声入力の設定

`AUDIO_DEVICE` は `cat /proc/asound/cards` に表示されるカード名に合わせる。複数のマイク候補を使う場合は `AUDIO_INPUT_DEVICES` にセミコロン区切りで指定する。互換のため `ARGOS_INPUT_DEVICES` と `ARGOS_AUDIO_INPUT_DEVICES` も読み込む。ARGOS は録音開始時に `/proc/asound/cards` を見て、`CARD=...` が接続済みの候補を選ぶ。候補が見つからない場合は `arecord -l` から録音可能デバイスを検出してフォールバックし、それも失敗した場合は先頭候補を使う。

例:

```text
2 [H2]: USB-Audio - HyperX SoloCast 2
```

この場合の設定:

```text
AUDIO_DEVICE=plughw:CARD=H2,DEV=0
AUDIO_INPUT_DEVICES=plughw:CARD=H2,DEV=0;plughw:CARD=Microphone,DEV=0
```

`arecord -l` が空でも、`/proc/asound/cards` に USB マイクが見えていればカード名指定で録音できる場合がある。
ウェイクワード有効時はARGOSがマイク入力を1本だけ開き、PTT録音とウェイクワード監視へ内部配信する。`dsnoop` が実機側で48kHzを返す場合は、`ARGOS_WAKEWORD_CAPTURE_SAMPLE_RATE=48000` を指定し、ARGOS内部で16kHzへ変換する。

## ウェイクワード

ウェイクワードは `ARGOS_WAKEWORD_ENABLED=true` の場合だけ有効になる。既定では無効で、PTT操作には影響しない。

`ARGOS_LISTEN_MODE` は音声受付の開始方式を指定する。既定の `wakeword` はLiveKitモデルで呼びかけを検知する。`vad` は物理ミュート付きマイク向けで、ミュート解除後にSilero VADが `ARGOS_WAKEWORD_VAD_THRESHOLD` 以上の発話を `ARGOS_WAKEWORD_VAD_START_SECONDS` 継続して検出すると録音を開始する。録音後は呼びかけ必須判定と先頭呼びかけ除去を行わず、通常のSTT、本人確認、エージェント処理へ渡す。どちらも既存の共有マイク入力と発話終了判定を使う。

検知後の録音は無音またはVADの発話終了で止める。終了を検出できない場合の安全上限は`wakeword.record_max_seconds`で指定し、既定は60秒とする。

- `ARGOS_WAKEWORD_MODEL_DIR` にLiveKit形式の `argos.onnx`、`melspectrogram.onnx`、`embedding_model.onnx` を置く
- スコアは、新しく入った音声の分だけ計算して出す（`argos.services.wakeword.streaming_scorer`）。80ms（1280サンプル）ごとに、直前の480サンプルを前置きにしてメル特徴量8フレームを計算し、8フレームたまるごとに音声埋め込みを1つ足す。直近の音声埋め込み16個（約2秒分）がそろったら、`ARGOS_WAKEWORD_INTERVAL_SECONDS`（既定0.05秒）ごとに分類器でスコアを出す。音声は80msごとに届くので、既定では届くたびに採点する。分類器は音声埋め込み16個を受け取るだけで軽く、採点を細かくすると、呼びかけを言い終えてから検知するまでの遅れが縮むため。直近2秒を毎回すべて計算し直すと、前回と同じ計算を8割ほど繰り返し、Raspberry Pi 5でもCPUを1コア半ほど使い続けるため。判定に使う音声の長さ（約2秒）はモデルの入力の形で決まるので、設定では変えない
- ウェイクワードと VAD の ONNX Runtime は、計算用スレッド1本で動かす（`argos.services.wakeword.onnx_session`）。既定ではコアの数だけ計算用スレッドができ、仕事を待つ間も回り続ける（スピン待ち）ため、80msごとに小さな計算を呼ぶだけで CPU を1コア以上使い続ける。1本でも1回の計算は数msで、並列にするより速い
- 検知して録音した後や、アプリ側で検知を無視した後、継続受付の窓を開いたときは、特徴量の履歴を捨てる。約2秒分の音声がたまるまでスコアは0になる
- `ARGOS_WAKEWORD_EMBEDDING_HEF`が指定されている場合は、音声埋め込みモデルをHailoRT経由でHailo-8へオフロードする。メル特徴量生成と最終分類はONNX Runtimeを継続し、HEF設定が空なら全段をCPUで実行する
- しきい値は `ARGOS_WAKEWORD_THRESHOLD` を最優先に使う。`argos_eval.json` の `optimal_threshold` や `threshold` は学習時の参考値で、常時監視では自動採用しない
- 入力デバイスは通常録音と同じ `AUDIO_INPUT_DEVICES` または `AUDIO_DEVICE` を使う
- `ARGOS_WAKEWORD_CAPTURE_SAMPLE_RATE` でraw入力の実サンプルレートを指定できる。`dsnoop` が16kHz指定でも48kHzを返す環境では `48000` を指定し、ARGOS内部で16kHzへ変換してモデルとVADへ渡す
- ウェイクワード有効時は共有マイク入力を使い、PTT録音とウェイクワード監視が別々に `arecord` を起動しない
- 推論窓は無音で前詰めして、起動直後でも `ARGOS_WAKEWORD_MIN_ACTUAL_SECONDS` 秒ぶんの実音声が入った時点から判定する
- 検知後は同じ音声ストリームから発話をWAV化し、既存のSTT、本人確認、エージェント処理へ渡す
- ウェイクワード経由のSTT結果は、先頭に混ざった `アルゴス`、`アルコス`、`argos` などの呼びかけだけを除去してから本人確認と通常会話へ渡す。文中の同語は削除しない。呼びかけの表記ゆれは `ARGOS_WAKEWORD_ALIASES`（カンマ/全角読点/改行区切り）で上書きでき、別名のアシスタントにも転用できる。未設定なら組み込みの既定（アルゴス等）を使う
- ウェイクワードは `ready` または `locked` の時だけ受け付ける。考え中、文字起こし中、録音中、読み上げ中の検知は処理中タスクやTTSをキャンセルせず無視する
- ウェイクワード検知後の録音中にPTTを押した場合は、別録音を開始せず、そのウェイクワード発話をPTT解放まで継続する
- 読み上げ中は自己音声による誤検知を避けるため、ウェイクワード検知を無視する
- 読み上げ終了後も `ARGOS_WAKEWORD_TTS_COOLDOWN_SECONDS` 秒間はウェイクワード検知を無視し、検知バッファをクリアする。これはウェイクワードだけの自己音声対策で、PTT録音には影響しない
- バージイン: `ARGOS_WAKEWORD_BARGEIN_ENABLED=true` の場合、読み上げ中（`speaking`）でもウェイクワードで割り込みを許し、進行中のTTSをキャンセルして録音へ切り替える。追いかけ受付とTTS直後クールダウンの制約もバージイン時は無視する。PTTのボタン割り込みに相当する手段をウェイクワードonly運用に与えるための機能。既定は無効
  - 前提: 自己音声（スピーカー→マイクのエコー）で自分の「アルゴス」に反応してしまうため、マイク入力を音響エコーキャンセル(AEC)済みの仮想ソースに差し替えることが必須。実機検証ではPipeWire `module-echo-cancel`（WebRTC AEC3）でエコーを閾値下(約0.05)まで抑制でき、ユーザ発話（ダブルトーク）は残ることを確認済み。線形AEC（speexdsp）は不十分
  - 二重防御: AECで消し切れない残響対策として、ARGOS自身がウェイクワードを含むチャンクを読み上げている最中（`SpeechController.is_speaking_wakeword()`）はバージインを抑止する
  - ALSA直の橋渡し: ARGOSはTTSを`aplay`、ウェイクワード/STTを`arecord`で鳴らし、どちらもALSAを直接叩く（PipeWireを経由しない）。PipeWireのノード名`ec-source`/`ec-sink`（ハイフン）はそのままでは`aplay`/`arecord`が開けないため、ALSA↔PipeWireを橋渡しするALSA PCM`ec_source`/`ec_sink`（アンダースコア、`type pipewire`）を`/etc/asound.conf`に定義し、`config.yaml`にはこの**ALSA名**を指定する。橋渡しには`pipewire-alsa`パッケージが要る。（`~/.asoundrc`はRaspberry Pi OS等で再起動時に消えることがあるため、システムの`/etc/asound.conf`に置く）
  - 音切れ対策: エコーキャンセルを挟むとHDMI出力で2種のプチプチが出る。(a) 無音時にHDMIがアイドルでサスペンド↔再開を繰り返す音、(b) Pi 5でDMA headroomが小さく再生が間に合わずxrunする音。`scripts/setup-echo-cancel.sh`はWirePlumberのドロップインで`alsa_output`に`session.suspend-timeout-seconds = 0`（サスペンド無効化）と`api.alsa.headroom = 8192`（DMAバッファ余裕）を設定する。HDMI→UVCキャプチャへ直接出力するこの実機では、`~/.config/wireplumber/wireplumber.conf.d/51-argos-hdmi-stability.conf`でHDMI出力ノードのサスペンドだけを無効化する。バッファ増量の効果は確認できなかったため適用しない。既存の`setup-echo-cancel.sh`を適用するときは設定が重複しないよう、この実機用ドロップインを見直す
  - 音量: ARGOSのTTSは従来`aplay`でHDMIへ直出し＝PipeWire音量をバイパスして大音量だったが、`ec_sink`経由にするとTTS音量がPipeWireの既定sink音量に従う。そのため既定sink音量を100%に固定し、音量調整はARGOS内部のvolume設定で行う
  - 導入手順: `scripts/setup-echo-cancel.sh` が (1) PipeWire永続ドロップイン（既定入出力に追従する`ec-source`/`ec-sink`ノード）、(2) `/etc/asound.conf`のブリッジPCM`ec_source`/`ec_sink`（sudo要）、(3) WirePlumberドロップイン（サスペンド無効化＋HDMI headroom増）、(4) 既定sink音量100%固定 を書き込む。`default`は変更しないため通常運用には影響しない。依存が不足していれば案内して中断し、`--install-deps`で`pipewire-alsa`と`libspa-0.2-modules`をapt導入できる。反映（`systemctl --user restart pipewire pipewire-pulse wireplumber`）後は`aplay -D ec_sink ...`で疎通確認してから、`config.yaml`の`audio.output_device: ec_sink`、`audio.input_devices: [ec_source]`、`wakeword.bargein_enabled: true`を設定する。デバイス名は環境で変わるためPipeWireの既定デバイスに紐付けて移植性を確保しており、Raspberry Pi OS / Ubuntu 共通。これらの設定はファイルとして永続するため再起動後も有効。車載やデスクトップUbuntuなど環境が変わる場合は同条件でエコー抑制を再計測する
  - 元に戻す: `scripts/setup-echo-cancel.sh --revert` でPipeWireドロップイン、`/etc/asound.conf`のARGOSブロック、WirePlumberドロップインを削除する（`default`や既存`config.yaml`、既定sink音量には触れない）。反映は `systemctl --user restart pipewire pipewire-pulse wireplumber`。`config.yaml`側で入出力デバイスや`wakeword.bargein_enabled`を変更していた場合はそちらも戻す
- 通知の読み上げ: 運転中など画面を見られないときのため、通知を声でも知らせる（`notice.speak`、`ARGOS_NOTICE_SPEAK`、既定は有効。dry-runでは無効）。`DashboardState.add_notification_listener` に登録した `NoticeSpeaker`（`argos.core.notice_speaker`）が、追加された通知を順番に読み上げる。
  - 明示的な音声指定: `/api/events` の通知に `speak` がある場合は、状態に `sender_speaks: true` を付け、汎用の通知読み上げを省く。`speak: true` は外部通知の処理だけが題名と本文を1回読み、`speak: false` は読まない。どちらも画面の通知は残す。`speak` 省略時は従来の読み上げ基準を使う。
  - 通知音: `sound: "alarm"` は短い電子音4回を3組（約2.64秒）鳴らすタイマー専用音。`sound: true` は従来どおり起動ジングルを使う。音量はARGOSの音量設定に従い、`speak: true` なら通知音のあとに読み上げる。
  - 対象: ダッシュボードのSP表示で通知欄を自動で開く対象と同じ基準（`argos.services.notice_speech.should_speak`）。外部の通知と優先度が高い通知が対象で、ARGOS自身の通常の通知（`source: ARGOS`、優先度 `normal`）は読まない。ただし、別のスロットで応答が終わった通知（`source: ARGOS`、題名が「応答完了」で終わるもの。「Claude 応答完了」「Codex 端末応答完了」など）は、そのスロットの応答が切り替えるまで声に出ないため、読み上げ・通知欄の自動表示の対象にする。読み上げは「<スロット名>の応答が終わったよ。」で、通知ごとに別のkeyにするので、続けて届いても抑制しない。
  - 内容: 外部の通知は「<発信元>から通知だよ。<題名>。<本文>」の形で、URLと改行を除き、本文は `notice.speak_max_chars`（既定60文字）で切る。内部エラーは、生のエラー文を読まず、決まった言葉（`ERROR_PHRASES`: `音声合成`=「声を作れなかったよ。」、`音声認識`・`文字起こし`=「音声を認識できなかったよ。」、`音声再生`=「音声を再生できなかったよ。」）だけを読む。VOICEVOX・stt-gatewayの失敗（代替で続く）と、エージェントの失敗（別に読み上げる）は、二重に知らせないため読まない。
  - 重ならない・待つ条件: 通知の声は、いまの会話の邪魔にならないよう、次の間は待つ。
    - 通常の通知・エラー: ARGOSの発話中・再生中（話す処理自身の数え上げ `SpeechController.is_active()` と `AudioPlayer.is_playing`）、または状態が「読み上げ中」「録音中」「本人確認録音中」「本人確認中」「文字起こし中」「継続受付中」（応答のあとにマイクが開いている時間。通知の声が利用者の発話と間違えて認識されないようにするため）のあいだ待つ。最大30秒で、超えたら読み上げる。音声を作っている間に始まった発話や録音も、待つ。
    - 別スロットの完了通知（`response:` のkey）: いまの会話が終わるまで待つ。上の状態に加えて「考え中」（エージェントが作業中の無音の時間）も待つ。待つ上限は10分（`idle_wait_seconds`）で、超えたら割り込まずに読み上げをやめる（通知欄には残る）。長く待たされる間も、ほかの通知（順番待ちの後ろ）は、その後ろで待つ。待ち終わったとき（音声を作る前と、作ったあとの2回）に、そのスロットがまだ未読か（今のスロットでなく、`DashboardState.has_unread_slot` が真か）を確かめ、待っている間に利用者が切り替えて応答を聞いた場合や、今のスロットの応答だった場合は、読まずにやめる（`SpeechPlan.slot` に題名から取り出したスロット名を持つ。「端末応答完了」は「端末」を除く）。
    - 「ARGOSが話している最中か」は、画面の状態表示（別のスロットの処理が「待機中」に戻すことがある）ではなく、応答・状態案内を読み上げている間の数え上げで判断するため、応答の文と文のすき間に割り込まない。
    - ミュート中は読まない。待っている間にミュート・ロック（通知の中身の場合）・停止になったら、やめる。ロック中（本人確認前）は、通知の中身を読まず、決まった言葉のエラーだけ読む。
    - 同じ内容は `notice.speak_interval_seconds`（既定60秒）以内に続けて読まない（完了通知は、通知ごとに別のkeyで、抑制しない）。順番待ちは最大5件で、あふれたら古いものを捨てる。
    - 応答・状態案内・通知の音声が、同時に再生されて混ざらないよう、`AudioPlayer.play_wav` は再生中なら終わるまで待ってから再生する（順番待ちの間に `cancel()` されたものは再生しない）。`play_wav` は最後まで再生できたらTrue、中断されたらFalseを返す。ナビなど他アプリの音声が鳴っている間は、`audio.yield_to_apps` の仕組みで待つ。
  - 中断とやり直し: 利用者がPTT・ウェイクワードで話し始めると、再生中の音声は中断される（利用者が優先）。中断された通知は、静かになってから、読み上げ直す（最大2回）。
  - 自分の声への対策: 通知の声も、応答の読み上げと同じく、ウェイクワードを含む文の間は割り込みを抑止し（`_speaking_wakeword`）、終了後は一定時間、反応を抑える（`_mark_tts_finished` のクールダウン）。
  - 音声合成が使えないとき: エラーの決まった言葉は、音声合成が使えるうちに、話者ごとに作って `notice.phrase_dir`（既定 `~/.local/state/argos/notice-phrases`）へ保存しておく（音声合成が使えない間は、5分おきに再挑戦する）。使えないときは、その保存音声を再生する。保存もなければ、下がる2音の警告音（`build_error_tone`）で知らせる。この保存先は、一般の音声キャッシュ（`tts_cache`。総量が上限を超えたら古い順に削除する）とは別で、上限や有効期限による自動削除がなく、利用者がディレクトリを消さない限り残る。エラーが長く起きなくても消えない。再生できない音声（壊れたファイル、WAVでないデータ、フレームが0のもの）は、保存もせず、保存済みでも未保存として扱い、音声合成が使えるときに作り直して置き換える。通常の通知も、声を作れなければ警告音にする。読み上げ用の合成の失敗は、エラー通知にしない（通知が通知を呼ぶ循環を防ぐ）。
- Androidのアプリ通知: Waydroid上のアプリ（既定はSlack）の通知を、ARGOSの外部通知として通知欄へ出し、上の通知の読み上げで知らせる（`notice.android`、`ARGOS_NOTICE_ANDROID_*`、既定は無効。dry-runでは無効）。見張りスレッド `AndroidNoticeWatcher`（`argos.core.android_notice_watcher`）が、`notice.android.interval_seconds`（既定5秒）ごとに `sudo -n lxc-attach ... -- /system/bin/dumpsys notification --noredact` を実行して、表示中の通知（`Notification List:` の段落だけ）を読む（`argos.services.android_notice.parser`）。Waydroidが止まっているなど取得に失敗したときは、何もせず次の確認を待つ。sudoの記録によるjournalへの書き込みは、インストーラーが置く `/etc/sudoers.d/argos-lxc-attach` で抑える（`docs/bundled_installer.md` 参照）。
  - アプリ専用の処理は持たない: Androidの標準の通知項目だけを使う。題名 `android.title`、本文 `android.text`／`android.bigText`、会話名 `android.conversationTitle`（Slackのチャンネル名、LINEのグループ名など。ない場合は題名）、メッセージ一覧 `android.messages`（送信者・本文・時刻）、自分の名前 `android.selfDisplayName`。メッセージ一覧があるアプリはメッセージ1件ずつ、ない普通の通知は本文を1件のメッセージとして扱う。自分が送ったメッセージは除く。
  - 対象: `notice.android.apps`（`package` と、読み上げ・表示に使う `name` の配列。省略時は `com.Slack`／`Slack`）のアプリだけ。常駐する通知（`FLAG_ONGOING_EVENT`・`FLAG_FOREGROUND_SERVICE`）と、メッセージ一覧のないまとめ表示の通知（`FLAG_GROUP_SUMMARY`）は扱わない。
  - 新着の判定: 起動して最初に取得できた時点の通知は、既に届いていたものとして知らせない。メッセージは（パッケージ、時刻、本文）で識別し、1回だけ知らせる（まとめ表示と個別の通知に同じメッセージが載っていても1回）。覚えておく数は2000件までで、古いものから忘れる。
  - ミュート: `notice.android.mute` の条件（`app`・`conversation`・`sender`・`text`）に当てはまるメッセージは、通知欄にも出さない。指定した項目がすべて当てはまれば対象で、`app` はパッケージ名か `name` と完全一致、ほかは大文字小文字を区別しない部分一致。条件のない要素は設定エラーにする。
  - 通知の内容: 1回の確認で見つかった新しいメッセージを、アプリと会話ごとに1件の通知にまとめる。`source` はアプリの `name`、題名は「<会話名>: <送信者>」（送信者が会話名と同じなら会話名だけ）、本文は元の本文（送信者が複数なら「<送信者>: <本文>」の行）。読み上げ用に、`speech_title`（会話名の先頭の `#` を除き、「<会話名>、<送信者>から」）と `speech_text` を付ける。
  - 要約: 読み上げる本文（URLと改行を除いたもの）が `notice.android.summarize_min_chars`（既定40文字）を超えたら、`notice.android.ollama_url` のOllama（`/api/chat`、`notice.android.ollama_model`、既定 `gemma4:e4b`、`think: false`）で40文字以内の1文に要約し、`speech_text` にする。通知の中身を外部のサービスへ送らないよう、LAN内のOllamaだけを使う。URLが空、失敗、`notice.android.summary_timeout_seconds`（既定15秒）の時間切れのときは、元の本文を `speech_text` にする（読み上げ時に `notice.speak_max_chars` で切る）。画面の通知欄には、要約ではなく元の本文を出す。
  - 読み上げ: `build_plan` は `speech_title`・`speech_text` があれば題名・本文より優先し、「<アプリ名>から通知だよ。<会話名>、<送信者>から。<要約>。」と読む。同じ会話の別のメッセージを抑制しないよう、keyに `speech_text` も含める。待つ条件、ミュート中・ロック中の扱いは、通常の通知と同じ。
- 他アプリの音声への譲り合い: `audio.yield_to_apps`（`AUDIO_YIELD_TO_APPS`、カンマ区切り）にアプリ名（PipeWireの`application.name`。例: Waydroid）を指定すると、そのアプリの再生ストリーム（`Stream/Output/Audio`）が動いている間、ARGOSの発話を一時停止する。PipeWireのイベント（`pw-dump -m`）を監視スレッド（`argos.hardware.audio_priority.PriorityStreamWatcher`）で読み、動き始めたら`AudioPlayer.hold()`（再生中の`aplay`へSIGSTOPし、次の音声の再生は再開まで待つ）、止まって`AUDIO_YIELD_RELEASE_SECONDS`（既定0.6秒）たったら`AudioPlayer.release()`（SIGCONTで続きから再生）を呼ぶ。他アプリが止まらなくても、保留は`AUDIO_YIELD_MAX_HOLD_SECONDS`（既定20秒）で打ち切る。既定は空で監視しない。`pw-dump`がない環境やdry-runでは監視を組み込まない。保留中の`cancel()`は、停止中のプロセスへ先にSIGCONTを送ってから終了する。
- 応答の読み上げが終わったら、`ARGOS_WAKEWORD_FOLLOWUP_SECONDS`（既定3秒、0で無効）だけ「追いかけ受付窓」を開き、ウェイクワードを言い直さなくても続けて話せるようにする。窓の中で発話（RMSが `SILENCE_RMS_THRESHOLD` 以上）を検知したら、ウェイクワード無しでそのまま録音・処理する。窓を開いてから0.3秒（`FOLLOWUP_SETTLE_SECONDS`）は、読み上げの残響を利用者の発話と取り違えないよう、発話として数えない。窓の締め切りはこの0.3秒の後から数える。録音の前置き（発話の頭を欠かないために付ける直前の音声）には、窓を開いた後の音声だけを使い、窓を開く前に溜まった音声（ARGOS自身の読み上げを含む）は使わない。追いかけ受付の録音は呼びかけを含まないため、下の「呼びかけの確かめ」の確認1と呼びかけの除去は行わない。`wakeword.verify` が `intent` のときは、確認2の代わりに「会話の続きか」を判定する。画面の会話の履歴から直前の利用者の依頼とARGOSの応答（先頭200文字）を取り出し、会話の履歴としてOllamaに渡して、直後の発話がその続き（追加の質問、言い直し、お礼、取り消しなど）か、家族どうしの会話やテレビの音声かを答えさせる（`{"continues": boolean}`）。続きでなければ黙って破棄し、候補にもしない。直前のやりとりが無いとき、判定に失敗したときは受け付ける。確認2の問い方（「アルゴス」が呼びかけか話題か）は、「アルゴス」を含まない続きの発話（「明日の天気は?」）を見分けられないため、別の問い方にしている
- 追いかけ受付は本人確認済みのときだけ開く。ロック中は従来どおりウェイクワードと本人確認を求める。窓を開いている間はダッシュボード状態を `followup`（継続受付中）にして画面を起こしたままにし、無音のまま窓が締め切られたら待機表示へ戻す。窓の中で発話に応答したら、その応答のあとに再び窓を開き、会話が続く限り連続で受け付ける。PTT押下時は窓を閉じる。自己音声対策のクールダウンは追いかけ受付には適用しない
- 呼びかけの確かめ: ウェイクワードのモデルだけでは、テレビや会話の中の似た音、話題に出しただけの「アルゴス」を見分けられない。そこでモデルの検知は「仮受付」とし、発話の文字起こしで確かめてから応答する。`wakeword.verify`（`ARGOS_WAKEWORD_VERIFY`）で確かめ方を選ぶ。
  - `off`（既定）: 確かめない。検知した発話は、先頭の呼びかけを除いてそのまま処理する。
  - `wakeword`: 確認1だけを行う。
  - `intent`: 確認1と確認2を行う。
  - 仮受付: 検知した時点の表示は今の「録音中」（枠の黄色）のままとする。確かめが済むまで、相槌は鳴らさない（stt-gatewayの `/stream` は話している最中の文字起こしを返さないため、相槌を鳴らすかどうかを録音中に決められない）。最初の返事（ack）は録音中に用意させ、確かめを通ったときだけ使う。
  - 確認1（呼びかけの有無）: 文字起こしの**どこかに**呼びかけ（`wakeword.aliases`）があるかを見る。「ねぇ、アルゴス」「そうだ、アルゴス」のように前に言葉が付いても通す。全角・半角（半角カナの濁点を含む）、大文字・小文字、ひらがな・カタカナの違いと伸ばす音（ー）はそろえて照合する。表記で見つからないときは、音が近い箇所も呼びかけとみなす（「アルゴス」に対する「マルボス」）。別名と、モーラの数・各モーラの母音・最後のモーラが同じで、子音だけが違うものを近い音とする（小さい字は前の音にまとめ、「っ」「ん」は同じ音どうしだけを一致とする。母音はかなの文字名から読む）。条件は別名のかな表記から作るので、名前を変えても追随する。かなにできない別名（ARGOS）と、4モーラ未満の別名（母音の並びが同じ言葉が多すぎる）には使わない。近い音で当たったときは、その箇所を別名に置き換えた文字起こしを確認2とエージェントに渡す。1文字違いまで許す照合はしない（「アルゴリズム」の「アルゴリ」が当たるため。近い音の照合では母音が違うので当たらない）。文の途中の呼びかけで、直後に区切り（読点・空白など）が無いもの（「…アルゴスの設定」）は文の一部とみなし、全文を残す。検知の前の `wakeword.pre_roll_seconds` 秒を録音に含めているので、呼びかけ自体も文字起こしに入る。
  - 確認2（ARGOSへの話しかけか）: 文字起こしの全文を、LAN内のOllama（`wakeword.intent_ollama_url`、`wakeword.intent_model`、既定 `gemma4:e4b`、`think: false`、`temperature: 0`）に渡し、発話の聞き手がARGOSか（依頼・質問・呼びかけか）、人どうしの会話でARGOSを話題にしているだけか（またはテレビなどの音声か）を判定させる。問い方は「話し手が、アルゴス本人・家族など人・放送のどれに向かって話しているか」とし、答えはJSONスキーマで `{"listener": "argos" | "person" | "media"}` に縛る（構造化出力）。`argos` のときだけ話しかけとする。名前の使われ方（呼びかけか話題か）を問うと、句読点の無い長い発話や短い依頼（「アルゴス中央の画面を消して」）の呼びかけを話題と答えやすいため。判定の良し悪しは、実際に反応した発話に正解を付けた評価（argos-wakeword-trainer の `addressing evaluate`）で、呼びかけの取りこぼしを第一に見て決める。指示文には判定の基準だけを書き、例文は入れない（例文の言い回しに判定が引きずられるため）。判定を変えるときは `scripts/addressing/evaluate.py` で例文の集まり（呼びかけか話題か: `scripts/addressing/cases.jsonl`、会話の続きか: `scripts/addressing/followup_cases.jsonl`）全体の正解率を測って決める。モデルを読み込んだままにするよう `keep_alive` を指定する。
  - 確認2が使えないとき: Ollamaの失敗や、`wakeword.intent_timeout_seconds`（既定1.5秒）の時間切れでは、確認1の結果だけで決める。確認2が止まっても、呼びかけには応答できるようにするため。
  - 確かめを通ったら: 文字起こしから呼びかけの部分（前に付いた「ねぇ」などと、呼びかけ直後の読点・空白）を除き、本人確認とエージェントへ渡す。呼びかけしか残らないときは、今と同じく「呼びかけ以外の音声を認識できませんでした」とする。
  - 確かめで落ちたら: 何も読み上げず、通知も出さずに待機表示へ戻す。確認1で落ちた発話は、下の誤検知の候補として保存する（理由は `wakeword_missing`）。確認2で落ちた発話（話題に出しただけ）は、音としては本物の呼びかけなので、誤検知ではなく下の正例の候補として保存する。
  - 録音中にPTTを押したとき: 利用者が自分から話すと決めた合図なので、相槌を鳴らし、呼びかけを確かめずに処理する（`off` と同じく、先頭の呼びかけだけを除く）。
  - 判定の記録: 確かめの結果と破棄の理由をログ（INFO）に出す。ウェイクワードのスコアは検知時のログに出る。文字起こしの本文はログに出さない。
- 通常のウェイクワード録音が、STT結果なし、呼びかけなし、話しかけでない、呼びかけのみのいずれかで破棄された場合、`ARGOS_WAKEWORD_FALSE_POSITIVE_CAPTURE=true` なら録音と判定情報JSONを `ARGOS_WAKEWORD_FALSE_POSITIVE_DIR/hard_negative/` へ保存する。既定保存先はtmpfs上の `/tmp/argos/wakeword-candidates` とし、追いかけ受付、本人確認ロック中の無言録音、正常に処理した発話は保存しない。判定情報JSONに文字起こしの本文は入れない（家族や仕事の会話が入るため。学習には音声だけを使う）
- 正例の候補: `wakeword.verify` が `wakeword` か `intent` で、確認1を通った発話（確認2の結果は問わない）は、検知直前の `wakeword.pre_roll_seconds` 秒の音声を正例の候補として `ARGOS_WAKEWORD_FALSE_POSITIVE_DIR/positive/` へ保存する（`wakeword.positive_capture`、既定は有効）。合成音声ではなく家族の本物の声で学習し直すため。判定情報JSONには、ウェイクワードのスコアと確認1・確認2の結果だけを入れ、文字起こしの本文は入れない。追いかけ受付の発話は呼びかけを含まないため保存しない
- 保存した候補は、argos-wakeword-trainer の `daily` が回収し（回収したものは端末から消える）、stt-gatewayで文字起こしして振り分けてから学習に使う。誤検知の候補のうち呼びかけを含むものは負例にせず、要確認として隔離する
- 短い発話の先頭を取りこぼさないよう、`ARGOS_WAKEWORD_PRE_ROLL_SECONDS` 秒ぶんの検知直前音声もWAV先頭へ含める
- 発話録音は既定でSilero VADを使う。`ARGOS_WAKEWORD_ENDPOINT_MODE=vad` の場合、`ARGOS_WAKEWORD_VAD_THRESHOLD` 以上を発話、`ARGOS_WAKEWORD_VAD_MIN_SILENCE_SECONDS` 継続を終了候補として扱う。`ARGOS_WAKEWORD_RECORD_MIN_SECONDS` は検知した位置から数える
- `ARGOS_WAKEWORD_ENDPOINT_MODE=rms` の場合、`ARGOS_WAKEWORD_RECORD_MIN_SECONDS` 以上録音した後、`SILENCE_RMS_THRESHOLD` 未満の状態が `ARGOS_WAKEWORD_RECORD_SILENCE_SECONDS` 続いたら終了する
- ウェイクワードを検知したあとの録音では、検知のあとにまだ話していなければ、`ARGOS_WAKEWORD_LISTEN_WAIT_SECONDS`（既定3秒）までは無音でも終えない（VAD・RMSとも）。検知は呼びかけを言い終えてから遅れて届くため、前置きに入った呼びかけの後の無音で終わりを決めると、画面が録音中に変わってすぐ、話し始める前に録音が閉じてしまうため。検知のあとに話し始めれば、待つ長さを待たずに、話し終えてからの無音で終える。追いかけ受付と常時受付は、話し始めた音で録音を始めるので待たない
- 最大録音秒数は `ARGOS_WAKEWORD_RECORD_MAX_SECONDS` で制限する
- `ARGOS_WAKEWORD_SCORE_LOG_PATH` を指定すると、調査用に1秒ごとの最大スコアと検知有無を指定ファイルへ追記する。SDカード摩耗を避ける場合は `/tmp/argos/wakeword-score.log` のようにtmpfs配下を指定する

ウェイクワード無効時は従来どおり、PTT録音の開始時だけ `arecord` を起動する。

PTT録音とウェイクワード後録音は、RMS音量だけでは破棄しない。車内では無発話時と小声発話時のRMS差が小さいため、録音後はSTTへ渡し、文字起こし結果が空の場合だけ通知する。ただし本人確認でロック中に文字起こしが空になった場合（PTT短押しなど）は通知せず、顔認証だけを試してロック解除を試みる。

## 読み上げ分割

Codex 応答は `TextChunker` で区切り文字ごとに分割する。既定の区切り文字は次の通り。

- `。`
- `！`
- `？`
- `!`
- `?`
- 改行

`.` は `README.md` や `systemd.service` などを途中で分割しないよう、既定では区切り文字に含めない。

区切り文字は `ARGOS_TTS_DELIMITERS` で変更できる。例えば読点やコンマでも分割する場合は次のように設定する。

```text
ARGOS_TTS_DELIMITERS=。！？!?、，
```

改行は `ARGOS_TTS_DELIMITERS` の値に関係なく常に区切りとして扱う。

分割済みチャンクは TTS キューに投入する。VOICEVOX 合成と再生はワーカースレッドで順番に行い、Codex の JSONL 読み取りを再生待ちで止めない。キャンセル世代が変わった場合、ワーカーは未処理キューを破棄し、古いチャンクを再生しない。

## エージェントスロット

`ARGOS_AGENT_SLOT_N` で複数のスロットを定義する。

書式:

```text
名前,provider,cwd[,voicevox_speaker[,model]]
```

- `名前`: 読み上げるスロット名
- `provider`: `codex` などのエージェント種別
- `cwd`: エージェントの作業ディレクトリ
- `voicevox_speaker`: 任意。指定した場合、このスロットの読み上げだけ指定VOICEVOX話者IDを使う
- `model`: 任意。指定した場合、このスロットのCLI起動時にモデルを指定する。話者を省略してモデルだけ指定する場合は4項目目を空にする

3項目の旧形式とVOICEVOX話者までの4項目形式はそのまま読み込む。モデル未指定時は、Codexでは既存の `ARGOS_CODEX_MODEL`、Claudeでは `ARGOS_CLAUDE_MODEL`、Antigravityでは `ARGOS_ANTIGRAVITY_MODEL`、Hermesでは既存の `ARGOS_HERMES_MODEL` を使い、それも空なら各CLIの既定モデルに任せる。

スロットを指定しない場合は、`ARGOS_AGENT_SLOT_NAME`、`ARGOS_AGENT_PROVIDER`、`ARGOS_AGENT_CWD` から既定スロットを作る。既定スロットのVOICEVOX話者IDは `ARGOS_AGENT_SLOT_VOICEVOX_SPEAKER` で指定できる。旧 `ARGOS_CODEX_SLOT_N` は互換のため読み込むが、新規設定では `ARGOS_AGENT_SLOT_N` を使う。

新規インストール時の `argos-install --configure` は、利用するproviderを `codex`、`antigravity`、`claude`、`hermes` から選ばせ、選択したproviderごとにスロット名、作業ディレクトリ、VOICEVOX話者、モデルを確認して `ARGOS_AGENT_SLOT_N` を生成する。空入力の場合は既存値またはprovider全体設定を維持する。

Argos が管理するセッションIDは `ARGOS_AGENT_STATE_PATH` に保存する。既定値は `~/.argos/agent-sessions.json` とする。これはCodexの設定ではなくArgos自身の状態なので、`CODEX_HOME` には保存しない。旧 `CODEX_HOME/argos-sessions.json` が存在する場合は互換のため読み込み、保存は新しい `ARGOS_AGENT_STATE_PATH` へ行う。

ARGOS は各スロットの会話開始時だけ、車載音声アシスタントとしての振る舞い、短い日本語回答、画面で使える表現（Markdown、mermaidの図、SVG、画像）と読み上げとの使い分け、スキル配置場所などの共通システム指示をエージェントへ付与する。注入済み状態は `ARGOS_AGENT_SYSTEM_PROMPT_STATE_PATH` に保存し、同じスロットの2回目以降の発話では通常のユーザー発話だけを送る。`/reset` で現在スロットを新規会話にした場合は注入済み状態も消し、次の発話で再度システム指示を付与する。追加指示は `ARGOS_AGENT_SYSTEM_PROMPT` または `ARGOS_AGENT_SYSTEM_PROMPT_FILE` で指定でき、スキル配置場所は `ARGOS_AGENT_SKILLS_DIR` で指定する。個人スキルの置き場 `~/.config/argos/skills` があれば、標準の置き場と並べて指示に入れる（会話の開始時に置き場があるかを確かめる）。組み込みの車載向け既定指示そのものを差し替えたい場合は `ARGOS_AGENT_DEFAULT_SYSTEM_PROMPT` に全文を設定する（別用途へ転用する際に使う。空なら既定文面を使う）。

Codex固有の `CODEX_HOME` は `ARGOS_CODEX_HOME` で全体設定として指定する。`ARGOS_CODEX_MODEL` はスロットにモデルがない場合の後方互換フォールバックとして扱う。

モデルを変更してもスロットの保存キーとprovider側セッションIDは維持し、次の発話から新しいモデルで同じ会話を再開する。モデル変更を理由に自動リセットはしない。providerが継続を拒否した場合はエラーを表示し、必要な場合だけ利用者が既存のセッションリセットを実行する。

ダッシュボードのCURRENT SLOTには `provider · model` を表示する。モデル未指定でCLI既定に任せている場合はproviderだけを表示する。

## Antigravity CLI

`provider` が `antigravity` のスロットでは、ARGOS は `agy` CLI を1発話ごとに `--output-format json` 付きで起動する。初回は次の形で実行する。

```bash
agy --output-format json --print <prompt>
```

`ARGOS_ANTIGRAVITY_CONTINUE_SESSION=true` の場合だけ、継続発話では標準出力のJSON（`conversation_id`）から取得してスロット別に保存した会話IDを使い、次の形で実行する。

```bash
agy --conversation <conversation_id> --output-format json --print <prompt>
```

`ARGOS_ANTIGRAVITY_COMMAND` で `agy` のパスを指定する。既定値は `agy` とし、systemd の `PATH` から解決する。Antigravity のキャッシュは `ARGOS_ANTIGRAVITY_HOME` から読み、既定値は `~/.gemini/antigravity-cli` とする。`ARGOS_ANTIGRAVITY_SKIP_PERMISSIONS=true` の場合は `--dangerously-skip-permissions` を渡す。`ARGOS_ANTIGRAVITY_SANDBOX=true` の場合は `--sandbox` を渡す。

ARGOS は `agy --output-format json` が標準出力へ返すJSONから `conversation_id` と最終回答 `response` を直接取り出す。これにより共有キャッシュファイル（`last_conversations.json`）への依存や複数スロット同時実行時の競合を避け、セッションリセット直後や新規スロット追加時にも確実に新しい会話IDを取得できる。JSON出力に対応しない旧ラッパー等のフォールバックとしてのみ、`last_conversations.json` および `transcript_full.jsonl` / `transcript.jsonl` からの `PLANNER_RESPONSE`（`status=DONE`）抽出を残す。`agy` の標準出力と標準エラーは調査用に `/tmp/argos/antigravity-raw.log` と `/tmp/argos/antigravity-error.log` へ保存する。
transcript にUTF-8として読めないバイトが混ざっている場合でも、ARGOS は読み取りを継続し、壊れた行を無視して最新の完了済み回答を探す。

既定では毎回新規会話として起動し、`--conversation` は渡さない。会話を継続したい場合だけ `ARGOS_ANTIGRAVITY_CONTINUE_SESSION=true` を指定する。サービス再起動後も保存済み会話IDを復元したい場合は、さらに `ARGOS_ANTIGRAVITY_RESUME_SAVED=true` を指定する。`ARGOS_ANTIGRAVITY_PROMPT_PREFIX` は任意の固定prefixだが、既定では空にする。読み上げ向けの整形はprovider個別ではなく、共通のTTSフィルター側で扱う。

## Hermes Agent CLI

Hermes provider は `hermes chat -q <prompt> -Q --source <source>` を使う。`-Q` によりプログラム向けの出力にし、`ARGOS_HERMES_PASS_SESSION_ID=true` の場合は `--pass-session-id` を渡す。`ARGOS_HERMES_MODEL`、`ARGOS_HERMES_PROVIDER`、`ARGOS_HERMES_TOOLSETS`、`ARGOS_HERMES_SKILLS` はそれぞれ Hermes CLI の `--model`、`--provider`、`--toolsets`、`--skills` に対応する。追加オプションは `ARGOS_HERMES_EXTRA_ARGS` で指定する。

Hermes の session ID は `ARGOS_AGENT_STATE_PATH` にスロットごとに保存する。`ARGOS_HERMES_RESUME_SAVED=true` の場合、保存済みsession IDを起動時に復元し、次回実行では `--resume <session_id>` を渡す。`/reset` では保存済みsession IDを削除し、次回から新規会話として扱う。Hermes側の会話履歴本体は Hermes の管理領域に保存され、ARGOS はsession IDだけを保持する。

## 常駐tmuxスロット（試作）

従来のCLI方式を残し、ローカルのClaude・Codex・antigravityスロットで `execution_mode: tmux` を選択できる試作を追加した。省略時は従来動作。通常/SP/Gridの会話領域に実ターミナルを表示する。詳細な追加設計は[基本設計書](basic-design.md)、実行方法と制限は[3CLIの試験手順](tmux-agents-trial.md)を参照。3CLIの実ブラウザ結合試験は成功しているが、Codex・agyの物理音声の実機確認は未実施。既存スロットを自動で置き換えない。ARGOSの再起動でtmuxが消えた場合は、次にスロットを開いたときに前の会話IDで自動的に再開する。

## Antigravity 常駐ストリーム方式

ローカルの `antigravity` スロットで `execution_mode: stream` を選ぶと、`agy` を stream-json モードで常駐させ、標準入出力の JSON で1ターンずつやり取りする。
起動し直す時間がなくなり、回答の差分は届いた順に返す。会話表示は CLI 方式と同じ。
`execution_mode` の値は `cli`（省略時）・`tmux`・`stream` の3つで、`stream` は antigravity だけが選べる。
設定・動き・制限は[Antigravity 常駐ストリーム方式](antigravity-stream.md)を参照。
継続会話で文字起こしの結果が空の場合は、続きの発話なしとしてエラー通知を出さず通常待機に戻る。文字起こし処理が例外で失敗した場合はエラーとして扱う。

Codexの利用枠を取得する専用tmuxウィンドウは、週間枠のリセット時刻が折り返されないように幅を220文字に固定する。
