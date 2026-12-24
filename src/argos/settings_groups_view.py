"""平らな設定値を、分野ごとの設定（VOICEVOX・PTT・ウェイクワードなど）として見せる。"""

from __future__ import annotations

from argos.config_groups import (
    AgentProgressSettings,
    AgentRunnerSettings,
    AgentSettings,
    AgentUsageSettings,
    AndroidNoticeSettings,
    AntigravitySettings,
    AudioSettings,
    AuthSettings,
    CodexSettings,
    ConversationHistorySettings,
    ConversationMemorySettings,
    DashboardSettings,
    ExtensionsSettings,
    GreetingSettings,
    HermesSettings,
    KokoroSettings,
    LcdSettings,
    NoticeSettings,
    PttSettings,
    RemoteLocationSettings,
    RouterSettings,
    StartupSettings,
    SttSettings,
    TtsSettings,
    VoicevoxSettings,
    WakewordSettings,
    WhisperSettings,
    group_from_flat,
)


class SettingsGroupsView:
    """`Settings` の親。平らな項目を `接頭辞＋項目名` で集め、分野ごとの設定として返す。

    項目そのものは `Settings` が持つ。分野の数だけ同じ形のプロパティが並ぶので、項目の定義と分けて置く。
    """

    @property
    def voicevox(self) -> VoicevoxSettings:
        """VOICEVOX 読み上げの設定値をまとめて返す。"""
        return group_from_flat(VoicevoxSettings, self, "voicevox_")

    @property
    def kokoro(self) -> KokoroSettings:
        """Kokoro 読み上げの設定値をまとめて返す。"""
        return group_from_flat(KokoroSettings, self, "kokoro_")

    @property
    def whisper(self) -> WhisperSettings:
        """Whisper 文字起こしの設定値をまとめて返す。"""
        return group_from_flat(WhisperSettings, self, "whisper_")

    @property
    def tts(self) -> TtsSettings:
        """読み上げの分割・フィルター・キャッシュの設定値をまとめて返す。"""
        return group_from_flat(TtsSettings, self, "tts_")

    @property
    def notice(self) -> NoticeSettings:
        """通知の読み上げの設定値をまとめて返す。"""
        return group_from_flat(NoticeSettings, self, "notice_")

    @property
    def audio(self) -> AudioSettings:
        """音声デバイスの設定値をまとめて返す。"""
        return group_from_flat(AudioSettings, self, "audio_")

    @property
    def ptt(self) -> PttSettings:
        """PTT 入力機器の設定値をまとめて返す。"""
        return group_from_flat(PttSettings, self, "ptt_")

    @property
    def stt(self) -> SttSettings:
        """音声認識ゲートウェイの設定値をまとめて返す。"""
        return group_from_flat(SttSettings, self, "stt_")

    @property
    def router(self) -> RouterSettings:
        """高速振り分けの設定値をまとめて返す。"""
        return group_from_flat(RouterSettings, self, "router_")

    @property
    def extensions(self) -> ExtensionsSettings:
        """個人拡張の設定値をまとめて返す。"""
        return group_from_flat(ExtensionsSettings, self, "extensions_")

    @property
    def dashboard(self) -> DashboardSettings:
        """HDMI ダッシュボードの設定値をまとめて返す。"""
        return group_from_flat(DashboardSettings, self, "dashboard_")

    @property
    def android_notice(self) -> AndroidNoticeSettings:
        """Android 通知の取り込みの設定値をまとめて返す。"""
        return group_from_flat(AndroidNoticeSettings, self, "android_notice_")

    @property
    def auth(self) -> AuthSettings:
        """合言葉と顔認証の設定値をまとめて返す。"""
        return group_from_flat(AuthSettings, self, "auth_")

    @property
    def wakeword(self) -> WakewordSettings:
        """ウェイクワードの設定値をまとめて返す。"""
        return group_from_flat(WakewordSettings, self, "wakeword_")

    @property
    def codex(self) -> CodexSettings:
        """Codex CLIの設定値をまとめて返す。"""
        return group_from_flat(CodexSettings, self, "codex_")

    @property
    def antigravity(self) -> AntigravitySettings:
        """Antigravity CLIの設定値をまとめて返す。"""
        return group_from_flat(AntigravitySettings, self, "antigravity_")

    @property
    def hermes(self) -> HermesSettings:
        """Hermes Agent CLIの設定値をまとめて返す。"""
        return group_from_flat(HermesSettings, self, "hermes_")

    @property
    def agent_runner(self) -> AgentRunnerSettings:
        """Agent Runnerの設定値をまとめて返す。"""
        return group_from_flat(AgentRunnerSettings, self, "agent_runner_")

    @property
    def agent_progress(self) -> AgentProgressSettings:
        """エージェントの進捗案内の設定値をまとめて返す。"""
        return group_from_flat(AgentProgressSettings, self, "agent_progress_")

    @property
    def agent_usage(self) -> AgentUsageSettings:
        """エージェントの利用量表示の設定値をまとめて返す。"""
        return group_from_flat(AgentUsageSettings, self, "agent_usage_")

    @property
    def conversation_history(self) -> ConversationHistorySettings:
        """会話履歴の設定値をまとめて返す。"""
        return group_from_flat(ConversationHistorySettings, self, "conversation_history_")

    @property
    def conversation_memory(self) -> ConversationMemorySettings:
        """会話の記憶の設定値をまとめて返す。"""
        return group_from_flat(ConversationMemorySettings, self, "conversation_memory_")

    @property
    def remote_location(self) -> RemoteLocationSettings:
        """リモートの現在地の設定値をまとめて返す。"""
        return group_from_flat(RemoteLocationSettings, self, "remote_location_")

    @property
    def agent(self) -> AgentSettings:
        """エージェントとスロットの設定値をまとめて返す。"""
        return group_from_flat(AgentSettings, self, "agent_")

    @property
    def lcd(self) -> LcdSettings:
        """LCD の設定値をまとめて返す。"""
        return group_from_flat(LcdSettings, self, "lcd_")

    @property
    def greeting(self) -> GreetingSettings:
        """起動時のあいさつの設定値をまとめて返す。"""
        return group_from_flat(GreetingSettings, self, "greeting_")

    @property
    def startup(self) -> StartupSettings:
        """起動時の画面と音の設定値をまとめて返す。"""
        return group_from_flat(StartupSettings, self, "startup_")
