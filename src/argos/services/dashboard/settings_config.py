"""初心者向け設定画面で扱うconfig.yamlの読み書き。"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import yaml

# 設定画面の項目の説明や、config.yaml の表。値は YAML・JSON として読み書きできるもの。
SettingsTable = dict[str, object]

SETTING_FIELDS: tuple[SettingsTable, ...] = (
    {
        "key": "audio.output_volume",
        "section": "音声",
        "label": "読み上げ音量",
        "description": "ARGOSが返事を読み上げる音量です。0から100で指定します。",
        "type": "integer",
        "min": 0,
        "max": 100,
        "default": 70,
        "unit": "%",
    },
    {
        "key": "audio.listen_mode",
        "section": "音声",
        "label": "音声入力の開始方法",
        "description": "呼びかけで開始するか、マイクの音声検知で開始するかを選びます。",
        "type": "select",
        "options": [
            {"value": "wakeword", "label": "「アルゴス」の呼びかけ"},
            {"value": "vad", "label": "音声を検知したら開始"},
        ],
        "default": "wakeword",
    },
    {
        "key": "wakeword.enabled",
        "section": "音声",
        "label": "ウェイクワードを使う",
        "description": "オンにすると「アルゴス」という呼びかけを待ち受けます。",
        "type": "boolean",
        "default": True,
    },
    {
        "key": "wakeword.threshold",
        "section": "音声",
        "label": "呼びかけの検出感度",
        "description": "小さいほど反応しやすくなります。通常は0.5がおすすめです。",
        "type": "number",
        "min": 0.1,
        "max": 1.0,
        "step": 0.05,
        "default": 0.5,
    },
    {
        "key": "agent.progress_voice",
        "section": "AI",
        "label": "処理中の声かけ",
        "description": "回答に時間がかかるとき「確認中だよ」などの進捗を読み上げます。",
        "type": "boolean",
        "default": True,
    },
    {
        "key": "agents.codex.bypass_sandbox",
        "section": "AI",
        "label": "Codexの権限確認を省略",
        "description": "端末や機器を直接操作できます。信頼できる環境だけで有効にしてください。",
        "type": "boolean",
        "default": False,
        "advanced": True,
        "warning": True,
    },
    {
        "key": "agents.antigravity.skip_permissions",
        "section": "AI",
        "label": "Agyの権限確認を省略",
        "description": "Agyへ --dangerously-skip-permissions を渡します。信頼できる環境だけで有効にしてください。",
        "type": "boolean",
        "default": False,
        "advanced": True,
        "warning": True,
    },
    {
        "key": "dashboard.screensaver_seconds",
        "section": "画面",
        "label": "画面保護までの時間",
        "description": "操作がない状態からスクリーンセーバーを表示するまでの秒数です。0で無効です。",
        "type": "integer",
        "min": 0,
        "max": 86400,
        "default": 1800,
        "unit": "秒",
    },
    {
        "key": "dashboard.idle_url",
        "section": "画面",
        "label": "待機画面の共通URL",
        "description": "操作していないときに表示するWebアプリです。空なら黒画面です。表示先はブラウザごとにも設定できます。",
        "type": "text",
        "default": "",
    },
    {
        "key": "dashboard.default_font_size",
        "section": "画面",
        "label": "標準の文字サイズ",
        "description": "初めて画面を開いた端末で使う文字サイズです。",
        "type": "select",
        "options": [
            {"value": "small", "label": "小"},
            {"value": "medium", "label": "中（おすすめ）"},
            {"value": "large", "label": "大"},
            {"value": "xlarge", "label": "特大"},
        ],
        "default": "medium",
    },
    {
        "key": "location.provider",
        "section": "GPS",
        "label": "現在地の取得元",
        "description": "この端末につないだGPSを使うか、別の端末から取得するかを選びます。",
        "type": "select",
        "options": [
            {"value": "local", "label": "この端末のGPS（おすすめ）"},
            {"value": "remote", "label": "別の端末のGPS"},
        ],
        "default": "local",
    },
    {
        "key": "location.remote.url",
        "section": "GPS",
        "label": "リモートGPSのURL",
        "description": "取得元を「別の端末」にした場合だけ使います。",
        "type": "text",
        "default": "",
        "placeholder": "http://example.local:8080/gps",
        "advanced": True,
    },
)

FIELD_BY_KEY = {field["key"]: field for field in SETTING_FIELDS}

SECTION_LABELS = {
    "agent": "エージェント共通",
    "agents": "AIプロバイダー",
    "audio": "マイク・スピーカー",
    "ptt": "PTTボタン",
    "notice": "通知",
    "tts": "読み上げ前処理",
    "network": "ネットワーク",
    "dashboard": "ダッシュボード",
    "runtime": "動作モード",
    "location": "GPS・地図",
    "wakeword": "ウェイクワード",
    "runner": "Agent Runner",
    "remote_argos": "リモートARGOS",
    "greeting": "あいさつ",
    "startup": "起動演出",
    "whisper": "ローカル音声認識",
    "kokoro": "Kokoro音声合成",
    "stt": "音声認識API",
    "auth": "本人確認",
    "lcd": "小型LCD",
    "voicevox": "VOICEVOX",
    "conversation_history": "会話履歴",
    "conversation_memory": "会話メモリー",
    "android": "車のスマホ",
}

DESCRIPTION_BY_KEY = {
    "agent.slots": "ダッシュボードで切り替えるAIスロット一覧です。名前、種類、作業場所、音声話者などをJSONで指定します。",
    "agent.progress_start_phrases": "AI処理開始時に読み上げる短い案内文の候補です。空なら内蔵の文言を使います。",
    "agent.progress_wait_phrases": "AI処理が長引いたときに読み上げる案内文の候補です。",
    "agent.provider": "起動時に選ばれる標準AIプロバイダーです。",
    "agent.state_path": "AIの会話セッションIDを保存するファイルです。",
    "agent.system_prompt": "すべてのAIへ直接追加するシステム指示です。",
    "agent.system_prompt_file": "システム指示を読み込むファイルです。直接指定より長い指示に向きます。",
    "agent.system_prompt_state_path": "スロットごとに変更したシステム指示の保存先です。",
    "agent.default_system_prompt": "個別指定がないスロットで使う標準のシステム指示です。",
    "agent.skills_dir": "ARGOS用スキルを探すディレクトリです。",
    "agent.cwd": "AIコマンドを実行する標準の作業ディレクトリです。",
    "agent.usage_commands": "AIごとの利用枠を取得するコマンドです。JSONを標準出力へ返す必要があります。",
    "audio.state_path": "ミュート状態や音量を記憶するファイルです。",
    "audio.silence_rms_threshold": "録音を無音と判断する音量境界です。大きくすると小さな声も無音扱いになりやすくなります。",
    "audio.input_devices": "使用するマイク候補です。上から順に接続を確認し、利用可能なものを使います。",
    "audio.device": "旧設定との互換用の標準マイクです。通常は入力マイク候補を設定してください。",
    "audio.output_device": "読み上げ音声を出すALSA再生デバイスです。",
    "audio.output_card": "音量調整に使うALSAカード名です。空ならソフトウェア側だけで音量調整します。",
    "audio.sample_rate": "録音音声の1秒あたりのサンプル数です。通常は16000のまま使います。",
    "ptt.gpio": "PTTボタンを接続したGPIOのBCM番号です。使わない場合は空にします。",
    "ptt.bluetooth_mac": "Bluetoothメディアボタンのアドレスです。再生の長押しは録音、短押しは音声キャンセル、曲送り・戻しはスロット切り替え。空なら使いません。",
    "ptt.double_click_max_press_seconds": "ダブルクリックの1回の押下とみなす長さの上限（秒）です。これより長く押すと録音になります。既定0.35。変更後は本体再起動が必要です。",
    "ptt.double_click_max_gap_seconds": "1回目を離してから2回目を離すまでの上限（秒）です（本人確認のロック中は2回目を押すまで）。長くするほど、短押しの取消の確定も遅れます。既定0.5。変更後は本体再起動が必要です。",
    "ptt.knob_device": "旧USBノブ設定です。同じ機器IDをptt.devicesへ登録するとそちらを優先します。空なら使いません。",
    "ptt.devices": "USB・Bluetooth共通の製品ID別操作設定です。id、preset（media_knobまたはmedia_ptt）、bindingsを配列で指定します。exclusiveは専用機器だけtrueにしてください。記入例はdocs/input_devices.md。変更後は本体再起動が必要です。",
    "tts.delimiters": "ストリーミング回答を読み上げ単位へ区切る文字です。",
    "tts.url": "読み上げ前の辞書変換サービスのURLです。",
    "tts.cache.enabled": "同じ読み上げ音声を再利用して応答を速くします。",
    "tts.cache.max_chars": "キャッシュ対象にする文章の最大文字数です。",
    "tts.cache.max_size_mb": "音声キャッシュ全体の最大容量です。",
    "tts.cache.dir": "音声キャッシュの保存場所です。",
    "network.wifi_status_refresh_seconds": "Wi-Fi状態をダッシュボードへ更新する間隔です。",
    "dashboard.camera_snapshot_path": "ダッシュボードに表示する最新カメラ画像の保存先です。",
    "dashboard.rain_radar_default": "雨雲レーダーで現在地が取れないときに表示する地点です（緯度,経度,表示名）。空なら東京です。",
    "dashboard.enabled": "ARGOSのダッシュボードWebサーバーを起動します。",
    "dashboard.host": "ダッシュボードが待ち受けるアドレスです。0.0.0.0はLANからも接続できます。",
    "dashboard.port": "ダッシュボードWebサーバーのポート番号です。",
    "dashboard.screensaver_seconds": "操作がないとき画面保護を始めるまでの秒数です。0で無効です。",
    "dashboard.idle_url": "待機中に表示するWebアプリの共通URLです。空なら黒画面です。",
    "dashboard.default_font_size": "初めて開くブラウザで使う文字サイズです。",
    "runtime.dry_run": "オンにすると機器操作などを実行せず、確認用の動作になります。",
    "location.osrm_url": "道路に沿った経路を計算するOSRMサーバーのURLです。",
    "location.provider": "現在地をローカルGPSとリモートGPSのどちらから取得するか選びます。",
    "location.remote.url": "リモートGPSの現在地JSONを取得するURLです。",
    "location.remote.timeout_seconds": "リモートGPSの応答を待つ最大秒数です。",
    "android.url": "車のスマホ（argos-android）の受け口のURLです。例: http://<スマホのTailscale IP>:8790",
    "android.token_file": "車のスマホの受け口のトークンを書いたファイルです。アプリの設定画面でコピーしたものを保存します。",
    "wakeword.aliases": "音声認識で「アルゴス」と同じ呼びかけとして扱う表記です。",
    "wakeword.enabled": "「アルゴス」の呼びかけを常時待ち受けます。",
    "wakeword.model_dir": "ウェイクワード判定モデルを置くディレクトリです。",
    "wakeword.threshold": "呼びかけと判定する確信度です。小さいほど反応しやすく誤反応も増えます。",
    "wakeword.capture_sample_rate": "マイクから取得する音声のサンプルレートです。",
    "wakeword.interval_seconds": "呼びかけ判定を実行する間隔です。",
    "wakeword.chunk_ms": "マイクから一度に読み取る音声の長さです。",
    "wakeword.record_min_seconds": "呼びかけ後に必ず録音する最短時間です。",
    "wakeword.record_max_seconds": "呼びかけ後に録音する最長時間です。",
    "wakeword.record_silence_seconds": "発話終了と判断する無音継続時間です。",
    "wakeword.pre_roll_seconds": "呼びかけ検出前から録音へ含める時間です。発話先頭の欠落を防ぎます。",
    "wakeword.min_actual_seconds": "有効な発話として扱う最短音声時間です。",
    "wakeword.endpoint_mode": "発話終了の判定方法です。通常はVADを使います。",
    "wakeword.vad_model": "音声区間検出に使うONNXモデルです。",
    "wakeword.vad_threshold": "声があると判断するVAD確率の境界です。",
    "wakeword.vad_min_silence_seconds": "発話終了に必要な最短無音時間です。",
    "wakeword.vad_check_seconds": "VADが一度に確認する音声の長さです。",
    "wakeword.tts_cooldown_seconds": "読み上げ終了後、マイク待受を再開するまでの時間です。",
    "wakeword.bargein_enabled": "読み上げ中の呼びかけで読み上げを中断できるようにします。",
    "wakeword.score_log_path": "ウェイクワード判定スコアのログ保存先です。",
    "wakeword.verify": "呼びかけの確かめ方です。off は確かめず、wakeword は文字起こしのどこかに呼びかけがあるときだけ、intent はさらにARGOSへの話しかけだと判定できたときだけ応答します。",
    "wakeword.intent_ollama_url": "話しかけかどうかを判定するOllamaのURLです。",
    "wakeword.intent_model": "話しかけかどうかの判定に使うOllamaのモデルです。",
    "wakeword.intent_timeout_seconds": "話しかけの判定を待つ最長時間です。超えたら呼びかけの有無だけで応答します。",
    "wakeword.positive_capture": "呼びかけと確かめた発話の検知直前の音声を、学習用の正例の候補として保存します。",
    "runner.url": "ARGOS本体がAgent Runnerへジョブを送るURLです。",
    "runner.host": "Agent Runnerが待ち受けるアドレスです。",
    "runner.port": "Agent Runnerが待ち受けるポートです。",
    "runner.state_dir": "Runnerのジョブ状態を保存する場所です。",
    "remote_argos.timeout_seconds": "別のARGOSからの応答を待つ最大秒数です。0なら時間制限なく待機します。",
    "greeting.enabled": "時間帯などに応じた起動時のあいさつを有効にします。",
    "greeting.state_path": "最後にあいさつした状態の保存先です。",
    "startup.splash_enabled": "起動時にダッシュボードへARGOSロゴを表示します。",
    "startup.splash_seconds": "起動ロゴを表示する秒数です。",
    "startup.sound_enabled": "起動完了時の効果音を再生します。",
    "whisper.model_size": "ローカルWhisperモデルの大きさです。大きいほど高精度ですが重くなります。",
    "whisper.device": "Whisperを実行するCPUまたはGPUです。autoは自動選択です。",
    "whisper.compute_type": "Whisperの計算精度です。int8は軽量です。",
    "kokoro.voice": "Kokoro音声合成で使う声のIDです。",
    "kokoro.speed": "Kokoroの読み上げ速度倍率です。",
    "kokoro.repo_id": "Kokoroモデルを取得するリポジトリIDです。",
    "kokoro.sample_rate": "Kokoroが生成する音声のサンプルレートです。",
    "stt.url": "録音を文字へ変換するSTT GatewayのURLです。",
    "stt.language": "音声認識で優先する言語です。",
    "stt.use_opus": "録音をOpusへ圧縮してSTTへ送り、通信量を減らします。",
    "stt.opus_bitrate": "STTへ送るOpus音声のビットレートです。",
    "stt.stream": "録音しながら音声認識APIへ送り、話している途中の相槌と最初の返事を受け取ります。",
    "stt.backchannel_volume": "話している途中の相槌の音量です。読み上げ音量に対する倍率で、0なら鳴らしません。",
    "stt.debug_recording_dir": "相槌の調査用に、話した録音と相槌の記録を残す場所です。声が残るため、調べるときだけ指定します。",
    "stt.backchannel_min_interval_ms": "相槌から次の相槌までの最短の間隔（ミリ秒）です。",
    "stt.backchannel_phrases": "話している途中の相槌の言葉です。順番に使います（最大10個、1つ20文字まで）。",
    "stt.backchannel_start_delay_ms": "話し始めてからこの時間（ミリ秒）は相槌を鳴らしません。話し始めの割り込みを防ぎます。",
    "stt.backchannel_silence_ms": "無音がこの時間（ミリ秒）続いたら相槌を打ちます。0ならstt-gatewayの既定に任せます。",
    "stt.backchannel_skip_rate": "届いた相槌を鳴らさずに見送る割合（0〜1）。毎回打つと機械っぽく聞こえるのを防ぎます。",
    "stt.ack_timeout_seconds": "文字起こしの後、最初の返事を待つ秒数です。過ぎたら決まった言葉で返事します。",
    "auth.enabled": "音声キーワードによる本人確認を有効にします。",
    "auth.keyword_hash": "本人確認キーワードのハッシュ値です。元の言葉は保存しません。",
    "auth.trust_seconds": "本人確認後に再確認なしで操作できる時間です。",
    "auth.failure_threshold": "警戒通知を出すまでの認証失敗回数です。",
    "auth.face_enabled": "カメラ画像を使った顔認証を有効にします。",
    "auth.face_samples_dir": "本人として登録した顔画像の保存場所です。",
    "auth.face_capture_command": "認証用の顔写真を撮影するコマンドです。{path}が保存先になります。",
    "auth.face_capture_path": "撮影した一時画像の保存先です。",
    "auth.face_image_rotation": "カメラ画像を時計回りに回転する角度です。",
    "auth.face_threshold": "従来方式の顔類似度しきい値です。",
    "auth.face_min_matches": "本人と判断するために一致が必要な登録画像数です。",
    "auth.face_detection_enabled": "顔の有無と人数の検出を有効にします。",
    "auth.face_min_detected_faces": "認証画像に必要な最少の顔人数です。",
    "auth.face_max_detected_faces": "認証画像に許可する最大の顔人数です。",
    "auth.face_detector_model_path": "顔検出モデルのファイルです。",
    "auth.face_recognizer_model_path": "顔特徴量モデルのファイルです。",
    "auth.face_sface_threshold": "SFace方式で本人と判定する類似度です。",
    "auth.alert_command": "警戒時に実行する外部通知コマンドです。",
    "auth.warning_sound_enabled": "本人確認に失敗したとき警告音を鳴らします。",
    "auth.warning_delay_seconds": "認証失敗から警告を始めるまでの秒数です。",
    "auth.alert_delay_seconds": "認証失敗から外部警戒通知までの秒数です。",
    "auth.warning_interval_seconds": "警告音を繰り返す間隔です。",
    "lcd.enabled": "SPI接続の小型LCDへ状態を表示します。",
    "lcd.width": "LCDコントローラーへ渡す描画幅です。",
    "lcd.height": "LCDコントローラーへ渡す描画高さです。",
    "lcd.x_offset": "LCDの横方向描画開始位置です。",
    "lcd.y_offset": "LCDの縦方向描画開始位置です。",
    "lcd.dc_pin": "LCDのデータ・コマンド切替GPIOです。",
    "lcd.cs_pin": "LCDのチップ選択GPIOです。",
    "lcd.reset_pin": "LCDのリセットGPIOです。",
    "lcd.baudrate": "LCDへ送るSPI通信速度です。",
    "lcd.font_path": "LCD表示に使うフォントファイルです。空なら内蔵候補を使います。",
    "lcd.font_size": "LCDへ表示する文字サイズです。",
    "voicevox.url": "VOICEVOX EngineのURLです。",
    "voicevox.speaker": "標準で使うVOICEVOX話者IDです。",
    "voicevox.sample_rate": "VOICEVOXへ要求する音声サンプルレートです。",
    "voicevox.speed_scale": "VOICEVOXの話速倍率です。",
    "voicevox.volume_scale": "VOICEVOXが生成する音声の音量倍率です。",
    "conversation_history.enabled": "スロットごとの会話表示履歴を再起動後も復元します。",
    "conversation_history.path": "会話表示履歴の保存先です。",
    "conversation_history.max_messages": "スロットごとに保持する最大メッセージ数です。",
    "conversation_memory.enabled": "過去会話の要約を新しいAIセッションへ引き継ぎます。",
    "conversation_memory.path": "会話要約の保存先です。",
    "runner.job_retention_days": "エージェントランナーが、ARGOSへ届け終わった作業の記録（依頼内容と返事）を残す日数です。0以下なら消しません。",
    "notice.android.enabled": "Android（Waydroid）のアプリの通知を、ARGOSの通知欄に出して読み上げます。",
    "notice.android.interval_seconds": "Androidの通知を確認する間隔（秒）です。",
    "notice.android.apps": "知らせる対象のアプリです。packageにAndroidのパッケージ名、nameに読み上げる名前をJSONで指定します。",
    "notice.android.mute": "読まない通知の条件です。app・conversation・sender・textをJSONで指定し、すべて当てはまれば読みません。",
    "notice.android.summarize_min_chars": "この文字数を超える本文は、Ollamaで要約して読み上げます。",
    "notice.android.ollama_url": "要約に使うLAN内のOllamaのURLです。空なら要約せず、先頭だけ読みます。",
    "notice.android.ollama_model": "要約に使うOllamaのモデル名です。",
    "notice.android.summary_timeout_seconds": "要約を待つ最長の秒数です。超えたら先頭だけ読みます。",
}

SECRET_SUFFIXES = ("token", "bearer_token", "view_key", "keyword_hash")

# エージェントランナーも起動時に読む設定。変えたら、ランナーの再起動も必要になる。
# environmentは、ランナーが起動するエージェントのコマンドへ引き継がれる。
RUNNER_SETTING_PREFIXES = ("agent.", "agents.", "runner.", "environment.")

# 保存のたびに作る設定の控えを、新しいものから何件残すか。
MAX_CONFIG_BACKUPS = 5


def load_settings_form(config_path: Path) -> SettingsTable:
    """設定画面用の項目定義と現在値を返す。"""
    data = _load_yaml_mapping(config_path)
    fields: list[SettingsTable] = []
    for key, value in _flatten_config(data):
        field = _make_field(key, value)
        fields.append(field)
    return {
        "fields": fields,
        "sections": SECTION_LABELS,
        "restart_required": True,
    }


def changed_setting_keys(config_path: Path, values: object) -> list[str]:
    """保存しようとしている値のうち、今の設定から変わる項目の名前を返す。"""
    if not isinstance(values, dict):
        return []
    current_values = dict(_flatten_config(_load_yaml_mapping(config_path)))
    return sorted(
        key
        for key, value in values.items()
        if value != "__ARGOS_SECRET_UNCHANGED__" and key in current_values and current_values[key] != value
    )


def needs_runner_restart(keys: list[str]) -> bool:
    """エージェントランナーも読む設定が含まれるか判定する。"""
    return any(key.startswith(RUNNER_SETTING_PREFIXES) for key in keys)


def save_settings_form(config_path: Path, values: object) -> Path:
    """検証済みの設定値だけをYAMLへ保存し、退避ファイルのパスを返す。"""
    if not isinstance(values, dict) or not values:
        raise ValueError("保存する設定がありません")
    data = _load_yaml_mapping(config_path)
    current_values = dict(_flatten_config(data))
    unknown = sorted(set(values) - set(current_values))
    if unknown:
        raise ValueError(f"未対応の設定項目です: {', '.join(unknown)}")

    normalized = {
        key: _validate_dynamic_value(key, current_values[key], value)
        for key, value in values.items()
        if value != "__ARGOS_SECRET_UNCHANGED__"
    }
    for key, value in normalized.items():
        _nested_set(data, key, value)

    timestamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
    backup_path = config_path.with_name(f"{config_path.name}.backup-{timestamp}")
    original = config_path.read_bytes()
    backup_path.write_bytes(original)
    os.chmod(backup_path, config_path.stat().st_mode & 0o777)
    _prune_backups(config_path, MAX_CONFIG_BACKUPS)

    rendered = yaml.safe_dump(data, allow_unicode=True, sort_keys=False).encode("utf-8")
    fd, temp_name = tempfile.mkstemp(prefix=f".{config_path.name}.", dir=config_path.parent)
    try:
        with os.fdopen(fd, "wb") as temp_file:
            temp_file.write(rendered)
            temp_file.flush()
            os.fsync(temp_file.fileno())
        os.chmod(temp_name, config_path.stat().st_mode & 0o777)
        os.replace(temp_name, config_path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return backup_path


def _prune_backups(config_path: Path, keep: int) -> None:
    """設定の控えを、新しいものから keep 件だけ残して消す。

    控えの名前は日時順に並ぶ（`<設定ファイル名>.backup-<年月日-時分秒-マイクロ秒>`）ので、名前で並べる。
    消せなかった控えは、保存を失敗させずに残す。
    """
    backups = sorted(config_path.parent.glob(f"{config_path.name}.backup-*"), key=lambda path: path.name)
    for old in backups[: max(0, len(backups) - keep)]:
        try:
            old.unlink()
        except OSError:
            continue


def _flatten_config(data: SettingsTable, prefix: str = "") -> list[tuple[str, object]]:
    """設定辞書を画面編集可能なドット区切り項目へ展開する。"""
    result: list[tuple[str, object]] = []
    for name, value in data.items():
        key = f"{prefix}.{name}" if prefix else str(name)
        if isinstance(value, dict):
            result.extend(_flatten_config(value, key))
        else:
            result.append((key, value))
    return result


def _make_field(key: str, value: object) -> SettingsTable:
    """現在値から画面項目の表示情報と入力形式を組み立てる。"""
    override = FIELD_BY_KEY.get(key, {})
    section = key.split(".", 1)[0]
    leaf = key.rsplit(".", 1)[-1]
    field: SettingsTable = {
        "key": key,
        "section": section,
        "section_label": SECTION_LABELS.get(section, section),
        "label": override.get("label", _humanize_key(leaf)),
        "description": DESCRIPTION_BY_KEY.get(key, override.get("description", _fallback_description(key))),
        "advanced": True,
    }
    field.update({name: value for name, value in override.items() if name not in {"key", "section", "value"}})

    if key == "audio.input_devices":
        field["type"] = "audio-input-list"
    elif key == "audio.device":
        field["type"] = "audio-input"
    elif key == "audio.output_device":
        field["type"] = "audio-output"
    elif isinstance(value, bool):
        field["type"] = "boolean"
    elif isinstance(value, int):
        field["type"] = "integer"
    elif isinstance(value, float):
        field["type"] = "number"
        field.setdefault("step", "any")
    elif isinstance(value, (list, dict)):
        field["type"] = "json"
    else:
        field["type"] = "text"

    secret = leaf.endswith(SECRET_SUFFIXES)
    field["secret"] = secret
    field["configured"] = bool(value) if secret else False
    field["value"] = "" if secret else value
    return field


def _humanize_key(key: str) -> str:
    """英語キーを最低限読みやすい表示名へ変換する。"""
    words = {
        "enabled": "有効",
        "url": "接続URL",
        "path": "保存先",
        "model": "モデル",
        "command": "実行コマンド",
        "home": "ホームディレクトリ",
        "token": "認証トークン",
        "port": "ポート番号",
        "host": "待受アドレス",
        "speaker": "話者ID",
        "provider": "取得元・プロバイダー",
    }
    return words.get(key, key.replace("_", " "))


def _fallback_description(key: str) -> str:
    """個別説明がない拡張項目にも用途の手掛かりを表示する。"""
    parent, _, leaf = key.rpartition(".")
    suffixes = {
        "enabled": "この機能を使用するかどうかを切り替えます。",
        "timeout_seconds": "応答や処理を待つ最大秒数です。",
        "interval_seconds": "処理を繰り返す間隔です。",
        "model": "この機能で使用するモデル名です。空なら標準値を使います。",
        "command": "この機能を起動するコマンドです。",
        "home": "この機能が設定や履歴を保存するホームディレクトリです。",
        "extra_args": "コマンド起動時に追加で渡す引数です。",
        "sandbox": "外部操作を隔離するサンドボックスを使用します。",
    }
    return suffixes.get(leaf, f"{parent or 'ARGOS'}機能の「{leaf}」を調整する詳細設定です。")


MAX_FREE_TEXT_CHARS = 10000
MAX_FIELD_TEXT_CHARS = 500
DEVICE_FIELD_TYPES = {"audio-input", "audio-output", "audio-input-list"}


def _validate_ptt_devices(value: object) -> object:
    """入力機器のプロファイルを、起動時と同じ解析で確かめる。"""
    import json

    from argos.hardware.input_profiles import parse_profiles

    parse_profiles(json.dumps(value, ensure_ascii=False))
    return value


# bool は int の派生型なので、真偽値の行を整数より先に置く
CURRENT_TYPE_RULES: tuple[tuple[type, Callable[[object], bool], str], ...] = (
    (bool, lambda value: isinstance(value, bool), "オンまたはオフ"),
    (int, lambda value: _is_plain_number(value) and isinstance(value, int), "整数"),
    (float, lambda value: _is_plain_number(value), "数値"),
    (list, lambda value: isinstance(value, list), "配列"),
    (dict, lambda value: isinstance(value, dict), "JSONオブジェクト"),
)


def _coerce_like_current(key: str, current: object, value: object) -> object:
    """既存値の型（真偽・整数・数値・配列・オブジェクト・文字列）に合わせて値を確かめる。"""
    for current_type, is_valid, kind in CURRENT_TYPE_RULES:
        if isinstance(current, current_type):
            _require(value, is_valid(value), f"{key}は{kind}で指定してください")
            return float(_plain_number(value, "")) if current_type is float else value
    is_text = isinstance(value, str) and len(value) <= MAX_FREE_TEXT_CHARS
    return _require(value, is_text, f"{key}は{MAX_FREE_TEXT_CHARS}文字以内で指定してください")


def _require(value: object, is_valid: bool, message: str) -> object:
    """条件を満たさなければ、利用者向けの文言で入力エラーにする。"""
    if not is_valid:
        raise ValueError(message)
    return value


def _is_plain_number(value: object) -> bool:
    """真偽値を除いた整数・小数かを返す。"""
    return not isinstance(value, bool) and isinstance(value, int | float)


def _plain_number(value: object, message: str) -> int | float:
    """真偽値を除いた整数・小数として返す。それ以外は入力エラーにする。"""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(message)
    return value


def _validate_dynamic_value(key: str, current: object, value: object) -> object:
    """既存値の型に合わせて全設定エディターの入力を検証する。"""
    if key == "ptt.devices":
        return _validate_ptt_devices(value)
    field = FIELD_BY_KEY.get(key)
    if field is not None and field["type"] not in DEVICE_FIELD_TYPES:
        return _validate_value(field, value)
    return _coerce_like_current(key, current, value)


def _load_yaml_mapping(config_path: Path) -> SettingsTable:
    """YAMLをルート辞書として読み込む。"""
    try:
        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError("config.yamlが見つかりません") from exc
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ValueError(f"config.yamlを読み込めません: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("config.yamlの形式が正しくありません")
    return data


def _nested_get(data: SettingsTable, dotted_key: str, default: object) -> object:
    """ドット区切りのキーから値を取得する。"""
    current: object = data
    for part in dotted_key.split("."):
        if not isinstance(current, dict) or part not in current:
            return default
        current = current[part]
    return current


def _nested_set(data: SettingsTable, dotted_key: str, value: object) -> None:
    """ドット区切りのキーへ値を設定する。"""
    parts = dotted_key.split(".")
    current = data
    for part in parts[:-1]:
        child = current.get(part)
        if not isinstance(child, dict):
            child = {}
            current[part] = child
        current = child
    current[parts[-1]] = value


def _validate_boolean(field: SettingsTable, value: object) -> object:
    """オン・オフの項目を確かめる。"""
    return _require(value, isinstance(value, bool), f"{field['label']}はオンまたはオフで指定してください")


def _validate_text(field: SettingsTable, value: object) -> object:
    """文字の項目を確かめ、前後の空白を除く。"""
    if not isinstance(value, str) or len(value) > MAX_FIELD_TEXT_CHARS:
        raise ValueError(f"{field['label']}は{MAX_FIELD_TEXT_CHARS}文字以内で指定してください")
    return value.strip()


def _validate_select(field: SettingsTable, value: object) -> object:
    """選択式の項目を確かめる。"""
    return _require(value, value in _option_values(field), f"{field['label']}の選択肢が正しくありません")


def _validate_number(field: SettingsTable, value: object) -> object:
    """整数・数値の項目を、型と範囲で確かめる。"""
    label = field["label"]
    number = _plain_number(value, f"{label}は数値で指定してください")
    if field["type"] == "integer" and not isinstance(number, int):
        raise ValueError(f"{label}は整数で指定してください")
    minimum, maximum = _bounds(field)
    if number < minimum or number > maximum:
        raise ValueError(f"{label}は{field['min']}から{field['max']}で指定してください")
    return value


FIELD_VALIDATORS = {
    "boolean": _validate_boolean,
    "text": _validate_text,
    "select": _validate_select,
    "integer": _validate_number,
    "number": _validate_number,
}


def _validate_value(field: SettingsTable, value: object) -> object:
    """項目定義に従って値を検証し、保存用の型へ変換する。"""
    validator = FIELD_VALIDATORS.get(str(field["type"]))
    if validator is None:
        raise ValueError(f"{field['label']}の入力形式が未対応です")
    return validator(field, value)


def _option_values(field: SettingsTable) -> set[object]:
    """選択式の項目で、選べる値の集まりを返す。"""
    options = field.get("options", [])
    if not isinstance(options, list):
        return set()
    return {option.get("value") for option in options if isinstance(option, dict)}


def _bounds(field: SettingsTable) -> tuple[float, float]:
    """数値の項目の最小値と最大値を返す。決まっていなければ上下の制限なしとする。"""
    minimum, maximum = field.get("min"), field.get("max")
    lower = float(minimum) if isinstance(minimum, (int, float)) else float("-inf")
    upper = float(maximum) if isinstance(maximum, (int, float)) else float("inf")
    return lower, upper
