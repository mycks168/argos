"""製品別入力の部品のテスト。"""

from __future__ import annotations

from unittest.mock import Mock

from argos.config.double_click import DoubleClickTiming
from argos.core.input_handlers import InputActions, InputOwner, ProfileInputs


def _inputs(is_recording: bool = False) -> tuple[ProfileInputs, InputActions]:
    """操作を記録だけする製品別入力を返す。"""
    actions = InputActions(
        press=Mock(),
        release=Mock(),
        cancel=Mock(),
        next_slot=Mock(),
        previous_slot=Mock(),
        change_volume=Mock(),
        is_recording=lambda: is_recording,
        is_auth_locked=lambda: False,
    )
    return ProfileInputs(actions, DoubleClickTiming(), InputOwner()), actions


def test_press_is_ignored_while_another_device_records():
    """別の機器で録音中なら、押しても録音を始めない。"""
    inputs, actions = _inputs(is_recording=True)

    inputs.record("1:2", is_pressed=True)

    actions.press.assert_not_called()


def test_mark_idle_reaches_every_button():
    """発話の処理が終わったことを、すべての機器のボタンに知らせる。"""
    inputs, _actions = _inputs()
    button = Mock()
    inputs._buttons["1:2"] = button

    inputs.mark_idle()

    button.mark_idle.assert_called_once()
