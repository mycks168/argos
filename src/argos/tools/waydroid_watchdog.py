"""Waydroidの見張り。音声の部品が壊れたら再起動し、地図のウィンドウが消えたら出し直す。

Androidの音声サーバー(audioserver)と音声HALが消えると、地図などの音声を使うアプリが
起動の途中で止まる。この状態は自動では戻らないため、検知して再起動する。
あわせて、落ちる直前のホストの状態を短い間隔で覚えておき、落ちたときに記録として残す
（原因の調査用）。

Googleマップは、ナビを終了するとウィンドウごと閉じることがある（アプリの普通の動き）。
配置ツールが地図を出すことになっているのに、ウィンドウが続けて見つからなければ、
出し直して、止まっていたGPS中継も戻す。
"""

from __future__ import annotations

import argparse
import collections
import json
import logging
import os
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TypedDict

log = logging.getLogger("argos.waydroid_watchdog")

LXC = ["sudo", "-n", "lxc-attach", "-P", "/var/lib/waydroid/lxc", "-n", "waydroid", "--"]
AUDIO_PROCESSES = ("audioserver", "android.hardware.audio.service")
# 音声の中心機能。プロセスがいても、これが登録されていなければ、音声は使えない（音声HALが起動できない状態）。
AUDIO_SERVICE = "media.audio_flinger"
AUDIO_SERVICE_FOUND = f"Service {AUDIO_SERVICE}: found"
STATE_DIR = Path.home() / ".local/state/argos"
INCIDENT_DIR = STATE_DIR / "waydroid-incidents"


class RunText(Protocol):
    """外部コマンドを実行し、標準出力を返す関数の形。失敗したら None を返す。"""

    def __call__(self, command: list[str], timeout: float = ...) -> str | None:
        """コマンドを実行する。"""


class HostSample(TypedDict, total=False):
    """落ちる直前の状態を調べるための、ホストの様子の1回分。取れなかった項目は入らない。"""

    time: float
    loadavg: tuple[float, float, float]
    mem_available_kb: int
    swap_free_kb: int
    streams: list[list[str | None]] | str


def run_text(command: list[str], timeout: float = 8.0) -> str | None:
    """コマンドを実行して標準出力を返す。失敗・タイムアウトならNoneを返す。"""
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


PW_DUMP_TIMEOUT_SECONDS = 5.0


def _audio_streams(dump: str | None) -> list[list[str | None]] | str:
    """`pw-dump` の出力から、音声のストリーム（アプリ名・種類・状態）を取り出す。"""
    if not dump:
        return "pw-dumpが応答しません"
    try:
        return [_stream_row(item) for item in json.loads(dump) if _is_stream_node(item)]
    except (ValueError, AttributeError):
        return "解析できません"


def _is_stream_node(item: dict[str, dict[str, dict[str, str]]]) -> bool:
    """PipeWire の部品のうち、音声のストリームかを返す。"""
    props = item.get("info", {}).get("props", {})
    return str(item.get("type", "")).endswith("Node") and "Stream" in props.get("media.class", "")


def _stream_row(item: dict[str, dict[str, dict[str, str]]]) -> list[str | None]:
    """音声のストリームの、アプリ名・種類・状態を並べる。"""
    info = item["info"]
    props = info.get("props", {})
    state = info.get("state")
    return [props.get("application.name"), props.get("media.class"), state if isinstance(state, str) else None]


def parse_status(text: str | None) -> dict[str, str]:
    """`waydroid status` の出力を、項目名と値の辞書にする。"""
    values: dict[str, str] = {}
    for line in (text or "").splitlines():
        key, _, value = line.partition(":")
        if value:
            values[key.strip()] = value.strip()
    return values


@dataclass(frozen=True)
class AudioRecovery:
    """音声の部品が壊れたときの再起動の仕方と、壊れたと判断する基準・再起動の回数の上限。"""

    restart: Callable[[], None]
    fail_threshold: int = 2
    grace_seconds: float = 120.0
    max_restarts: int = 3
    window_seconds: float = 3600.0


@dataclass(frozen=True)
class WindowRecovery:
    """地図のウィンドウが消えたときの出し直し方。is_missing がなければ、地図は見張らない。"""

    is_missing: Callable[[], bool | None] | None = None
    restore: Callable[[], None] | None = None
    threshold: int = 3
    cooldown_seconds: float = 120.0
    max_restores: int = 5


@dataclass(frozen=True)
class IncidentRecord:
    """壊れたときに残す記録の置き場所と、直前のホストの様子の集め方。"""

    incident_dir: Path = INCIDENT_DIR
    history_size: int = 60
    sample_host: Callable[[], HostSample] | None = None


@dataclass(frozen=True)
class WatchdogEnvironment:
    """外部コマンドの実行と時計。テストでは偽物に差し替える。"""

    run: RunText = run_text
    clock: Callable[[], float] = time.monotonic
    wall: Callable[[], float] = time.time


class Watchdog:
    """Waydroidの音声の部品の状態を見張り、壊れたら記録を残して再起動する。

    - 起動直後（grace_seconds以内）や、凍結中は、判断しない。
    - 部品が消えた状態が、連続でfail_threshold回続いたら、壊れたと判断する。
    - 再起動は、max_restarts回/window_secondsまでに制限し、繰り返し落ちても暴走しない。
    外部コマンドと時計は、外から渡せるので、実機なしで動作を検証できる。
    """

    def __init__(
        self,
        *,
        audio: AudioRecovery,
        window: WindowRecovery | None = None,
        record: IncidentRecord | None = None,
        environment: WatchdogEnvironment | None = None,
    ) -> None:
        """外部とのやり取りと、判断の基準を保持する。"""
        window = window or WindowRecovery()
        record = record or IncidentRecord()
        environment = environment or WatchdogEnvironment()
        self._run = environment.run
        self._clock = environment.clock
        self._wall = environment.wall
        self._restart = audio.restart
        self._fail_threshold = audio.fail_threshold
        self._grace = audio.grace_seconds
        self._max_restarts = audio.max_restarts
        # 再起動と地図の出し直しは、どちらもこの長さの中で回数を数える
        self._window = audio.window_seconds
        self._incident_dir = record.incident_dir
        self._sample_host = record.sample_host or self.default_host_sample
        self._history: collections.deque[HostSample] = collections.deque(maxlen=record.history_size)
        self._failures = 0
        self._restarts: list[float] = []
        self._session_seen_at: float | None = None
        self._window_missing = window.is_missing
        self._restore_window = window.restore
        self._window_threshold = window.threshold
        self._window_cooldown = window.cooldown_seconds
        self._max_window_restores = window.max_restores
        self._window_misses = 0
        self._window_restores: list[float] = []

    @staticmethod
    def default_host_sample() -> HostSample:
        """落ちる直前の状態を調べるための、ホストの様子を1回分、集める。"""
        sample: HostSample = {}
        try:
            sample["loadavg"] = os.getloadavg()
            with open("/proc/meminfo", encoding="utf-8") as handle:
                info = dict(line.split(":", 1) for line in handle if ":" in line)
            sample["mem_available_kb"] = int(info["MemAvailable"].split()[0])
            sample["swap_free_kb"] = int(info["SwapFree"].split()[0])
        except (OSError, KeyError, ValueError):
            pass
        sample["streams"] = _audio_streams(run_text(["pw-dump"], timeout=PW_DUMP_TIMEOUT_SECONDS))
        return sample

    def check_audio(self) -> bool | None:
        """音声の部品が、両方、動いているかを返す。判断できない状態（凍結中など）ならNoneを返す。"""
        status = parse_status(self._run(["waydroid", "status"]))
        if status.get("Session") != "RUNNING":
            self._session_seen_at = None
            return None
        now = self._clock()
        if self._session_seen_at is None:
            self._session_seen_at = now
        if status.get("Container") != "RUNNING" or now - self._session_seen_at < self._grace:
            return None
        # プロセスが両方いて、かつ音声の中心機能が登録されているときだけ、正常と見なす。
        output = self._run([*LXC, "sh", "-c", "pidof " + " ".join(AUDIO_PROCESSES) + f"; service check {AUDIO_SERVICE}"], timeout=6.0)
        if output is None:
            # コンテナに入れないだけの可能性を、ここで見分ける。
            reachable = self._run([*LXC, "true"], timeout=6.0)
            return False if reachable is not None else None
        pids = [token for token in output.split() if token.isdigit()]
        return len(pids) >= len(AUDIO_PROCESSES) and AUDIO_SERVICE_FOUND in output

    def tick(self) -> str:
        """1回分の見張り。行った処理の名前（ok/skip/suspect/restarted/limited）を返す。"""
        entry: HostSample = {"time": self._wall(), **self._sample_host()}
        self._history.append(entry)
        healthy = self.check_audio()
        if healthy is None:
            self._failures = 0
            return "skip"
        return self._tick_healthy() if healthy else self._tick_broken()

    def _tick_healthy(self) -> str:
        """音声の部品が動いているときの見張り。地図のウィンドウも見張るなら、そちらも確かめる。"""
        if self._window_missing is not None:
            return self.check_window() or "ok"
        self._failures = 0
        return "ok"

    def _tick_broken(self) -> str:
        """音声の部品が壊れているときの見張り。続けて壊れていたら、上限の範囲で再起動する。"""
        self._failures += 1
        if self._failures < self._fail_threshold:
            return "suspect"
        return self._restart_within_limit()

    def _restart_within_limit(self) -> str:
        """時間あたりの回数の上限に達していなければ、Waydroid を再起動する。"""
        now = self._clock()
        self._restarts = [moment for moment in self._restarts if now - moment < self._window]
        self.save_incident("limited" if len(self._restarts) >= self._max_restarts else "restart")
        if len(self._restarts) >= self._max_restarts:
            log.error("Waydroidの音声の部品が壊れていますが、再起動の回数の上限に達したため、再起動しません")
            return "limited"
        self._restarts.append(now)
        self._failures = 0
        self._session_seen_at = None
        log.warning("Waydroidの音声の部品が壊れているため、再起動します")
        self._restart()
        return "restarted"

    def check_window(self) -> str | None:
        """地図のウィンドウが消えたままなら、出し直す。行った処理の名前を返す（何もしなければNone）。

        続けてwindow_threshold回、見つからなかったときだけ出し直す。ナビの終了で一時的に閉じて
        すぐ開き直す場合や、判断できない状態（地図を出さない配置など）では、何もしない。
        出し直しは、間隔（window_cooldown）と、時間あたりの回数に上限がある。
        """
        missing = self._window_missing() if self._window_missing else None
        if not missing:
            self._window_misses = 0
            return None
        self._window_misses += 1
        if self._window_misses < self._window_threshold or self._restore_window is None:
            return "window-suspect"
        return self._restore_window_within_limit(self._restore_window)

    def _restore_window_within_limit(self, restore_window: Callable[[], object]) -> str:
        """出し直しの間隔と、時間あたりの回数の上限の範囲で、地図のウィンドウを出し直す。"""
        now = self._clock()
        self._window_restores = [moment for moment in self._window_restores if now - moment < self._window]
        if self._window_restores and now - self._window_restores[-1] < self._window_cooldown:
            return "window-wait"
        if len(self._window_restores) >= self._max_window_restores:
            return "window-limited"
        self._window_restores.append(now)
        self._window_misses = 0
        log.warning("地図のウィンドウが消えているため、出し直します")
        restore_window()
        return "window-restored"

    def save_incident(self, action: str) -> Path | None:
        """壊れた時点の記録（直前のホストの様子、Androidの落ちた原因）を、ファイルに残す。"""
        directory = self._incident_dir / time.strftime("%Y%m%d-%H%M%S", time.localtime(self._wall()))
        try:
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "host-history.json").write_text(json.dumps(list(self._history), ensure_ascii=False, default=str), encoding="utf-8")
            (directory / "summary.txt").write_text(f"action={action}\n", encoding="utf-8")
            probes = {
                "logcat-audio.txt": "logcat -d -v threadtime 2>/dev/null | grep -i -E 'audio|TimeCheck|died|MediaPlayer' | tail -200",
                "tombstone.txt": "T=$(ls -t /data/tombstones 2>/dev/null | grep -v pb | head -1); "
                "[ -n \"$T\" ] && head -c 4000 /data/tombstones/$T",
                "processes.txt": "ps -A -o pid,etime,name 2>/dev/null | head -80",
            }
            for name, command in probes.items():
                output = self._run([*LXC, "sh", "-c", command], timeout=15.0)
                (directory / name).write_text(output if output is not None else "取得できませんでした\n", encoding="utf-8")
            host = self._run(["sudo", "-n", "journalctl", "-k", "--since", "-3 min", "--no-pager"], timeout=10.0)
            (directory / "kernel.txt").write_text(host or "取得できませんでした\n", encoding="utf-8")
        except OSError:
            log.exception("記録を保存できませんでした")
            return None
        return directory


def window_missing() -> bool | None:
    """配置ツールが地図を出すことになっているのに、ウィンドウが無いか判定する。

    判断できない（Noneを返す）のは、ARGOSだけを出す配置、Androidアプリが未設定、
    labwcのセッションが見つからない、地図を出すべきでない状態のとき。
    """
    from argos.tools.window_layout import desktop, layout_settings, waydroid

    try:
        package = layout_settings.configured_package()
        state = layout_settings.load_state(STATE_DIR / "window-layout.json")
    except (RuntimeError, ValueError, OSError):
        return None
    if not package or state.get("mode") == "argos":
        return None
    try:
        desktop.preflight()
    except RuntimeError:
        return None
    found = subprocess.run(["wlrctl", "toplevel", "find", "app_id:" + waydroid.android_id(package)], capture_output=True, check=False, timeout=8)
    argos = subprocess.run(["wlrctl", "toplevel", "find", desktop.ARGOS_MATCH], capture_output=True, check=False, timeout=8)
    # ARGOSの画面も無いときは、画面全体が準備中か落ちているので、地図だけの問題とは見なさない。
    return found.returncode != 0 if argos.returncode == 0 else None


def restore_window() -> None:
    """地図のウィンドウを出し直し、画面配置を戻す。止まっている関連サービス（GPS中継など）も再開する。"""
    from argos.tools.window_layout import layout_settings

    subprocess.run([os.environ.get("ARGOS_PYTHON", "python3"), "-m", "argos.tools.window_layout", "show"], check=False, timeout=600)
    for unit in [name.strip() for name in layout_settings.setting(layout_settings.RESTART_SERVICES_SETTING).split(",") if name.strip()]:
        active = subprocess.run(["systemctl", "--user", "is-active", "--quiet", unit], check=False, timeout=30).returncode == 0
        if not active:
            subprocess.run(["systemctl", "--user", "start", unit], check=False, timeout=30)


def recover() -> None:
    """Waydroidを、今の描画サイズのまま再起動し、画面配置を元に戻す。"""
    from argos.tools.window_layout import waydroid

    size = waydroid.android_size()
    if not size:
        raise RuntimeError("Androidの描画サイズを取得できないため、再起動できません")
    waydroid.restart_android(size)
    subprocess.run(
        [os.environ.get("ARGOS_PYTHON", "python3"), "-m", "argos.tools.window_layout", "show"],
        check=False,
        timeout=600,
    )


def main(argv: list[str] | None = None) -> int:
    """見張りを続ける。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interval", type=float, default=10.0, help="確認の間隔(秒)")
    parser.add_argument("--once", action="store_true", help="1回だけ確認して終了する")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    dog = Watchdog(audio=AudioRecovery(restart=recover), window=WindowRecovery(is_missing=window_missing, restore=restore_window))
    while True:
        try:
            result = dog.tick()
        except Exception:  # noqa: BLE001 - 見張りは、再起動の失敗などで止めない
            log.exception("見張りの処理に失敗しました")
            result = "error"
        if args.once:
            print(result)
            return 0 if result in ("ok", "skip", "suspect") else 1
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
