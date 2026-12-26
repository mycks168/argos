"""設定画面・音声機器の確認・画面の操作・外部表示イベントの受け口。"""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Mapping
from http import HTTPStatus

from argos.services.dashboard.audio_devices import (
    list_audio_devices,
    measure_microphone,
    play_speaker_test,
)
from argos.services.dashboard.event_payloads import (
    TYPE_MAX_LENGTH,
    apply_event,
    required_text,
)
from argos.services.dashboard.request_base import MAX_BODY_BYTES, DashboardRequestBase
from argos.services.dashboard.settings_config import (
    changed_setting_keys,
    load_settings_form,
    needs_runner_restart,
    save_settings_form,
)
from argos.value_types.json_types import JsonObject

log = logging.getLogger(__name__)


class SettingsRoutes(DashboardRequestBase):
    """設定の読み書きと、ARGOS 本体への操作の受け渡し。"""

    def _send_settings_form(self) -> None:
        """設定画面の項目と今の値を返す。"""
        if not self._require_token():
            return
        try:
            self._send_json(load_settings_form(self.context.config.config_path))
        except ValueError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def _send_audio_devices(self) -> None:
        """選べる音声機器の一覧を返す。"""
        if not self._require_token():
            return
        self._send_json(list_audio_devices())

    def _test_audio_device(self) -> None:
        """マイクの音量を測るか、スピーカーで試しの音を鳴らす。"""
        if not self._require_token():
            return
        try:
            device = str(self._read_json(MAX_BODY_BYTES).get("device", "")).strip()
            response = measure_microphone(device) if self._request_path().endswith("test-microphone") else play_speaker_test(device)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        except (OSError, subprocess.SubprocessError):
            log.exception("音声デバイスの動作確認に失敗しました")
            self._send_json({"error": "音声デバイスを確認できませんでした"}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        self._send_json(response)

    def _save_settings_form(self) -> None:
        """設定画面の値を config.yaml へ保存し、再起動が要るかを返す。"""
        if not self._require_token():
            return
        config_path = self.context.config.config_path
        try:
            values = self._read_json(MAX_BODY_BYTES).get("values")
            changed = changed_setting_keys(config_path, values)
            backup_path = save_settings_form(config_path, values)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        except OSError:
            log.exception("設定ファイルの保存に失敗しました")
            self._send_json({"error": "設定ファイルを保存できませんでした"}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        runner_restart = needs_runner_restart(changed)
        message = "保存しました。反映にはARGOSの再起動が必要です。"
        if runner_restart:
            message += "エージェント関係の設定は、エージェントランナーの再起動も必要です。"
        self._send_json(
            {
                "saved": True,
                "restart_required": True,
                "runner_restart_required": runner_restart,
                "changed": changed,
                "message": message,
                "backup": backup_path.name,
            }
        )

    def _receive_event(self) -> None:
        """外部表示イベントを状態へ反映し、ARGOS 本体へも知らせる。"""
        if not self._require_token():
            return
        event_handler = self.context.handlers.event
        try:
            payload = self._read_json(MAX_BODY_BYTES)
            response = apply_event(self.context.state, payload)
            if event_handler is not None:
                event_handler(payload, response)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        self._send_json(response, HTTPStatus.CREATED)

    def _receive_control(self) -> None:
        """画面の操作を ARGOS 本体へ渡す。"""
        if not self._require_token():
            return
        try:
            response = self._apply_control(self._read_json(MAX_BODY_BYTES))
        except ValueError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        self._send_json(response)

    def _apply_control(self, payload: JsonObject) -> Mapping[str, object]:
        """操作の action を確かめてから ARGOS 本体へ渡す。"""
        control_handler = self.context.handlers.control
        if control_handler is None:
            raise ValueError("コントロールAPIは無効です")
        required_text(payload, "action", TYPE_MAX_LENGTH)
        return control_handler(payload)
