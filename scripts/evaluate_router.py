"""高速振り分けの判断を、架空のツールを足した顔ぶれで試す（ツールは実行しない）。

利用者が好きなツールを足しても判断が崩れないかを、指示文・モデル・候補の数を変えたときに確かめる。
例文に合わせて指示文を調整するためのものではない。config.yaml の router の設定で、実際の ollama に問い合わせる。

    uv run python scripts/evaluate_router.py
"""

from __future__ import annotations

import statistics
import sys
import tempfile
from pathlib import Path

import yaml

from argos.config.loading import load_settings
from argos.config.ollama_endpoint import OllamaEndpoint
from argos.router.embedding_client import EmbeddingClient
from argos.router.fast_router import FastRouter
from argos.router.registry import ToolRegistry
from argos.router.tool_index import ToolIndex
from argos.router.tool_spec import argos_root
from argos.router.vector_cache import VectorCache

INDEX_WAIT_SECONDS = 120.0
EMBED_TIMEOUT_SECONDS = 60.0

# 顔ぶれごとに、架空のツール（名前: 説明）と、頼む発話・頼んでいない発話を持つ。
HOME_TOOLS = {
    "bath_fill": "お風呂のお湯はりを始める", "coffee_brew": "コーヒーメーカーで抽出を始める",
    "garage_open": "ガレージのシャッターを開ける", "garage_close": "ガレージのシャッターを閉める",
    "light_on": "部屋の照明をつける", "light_off": "部屋の照明を消す", "vacuum_start": "掃除ロボットを動かす",
}
OFFICE_TOOLS = {
    "meeting_next": "次の会議の時刻と場所を答える", "mail_unread": "未読メールの件数を答える",
    "print_last": "最後に開いた書類を印刷する", "server_status": "サーバーの稼働状態を答える",
    "room_book": "空いている会議室を予約する", "train_delay": "電車の遅れを答える", "stock_price": "株価を答える",
}
STANDARD_REQUESTS = {
    "今日の天気は？": "weather_forecast", "タイマーあと何分？": "timer_list", "今どこ？": "current_location",
    "今何時？": "current_time", "地図を隠して": "screen_layout", "雨雲の様子を見せて": "rain_radar",
}
STANDARD_CHATS = (
    "地図を出さないで", "そこを拡大して", "うん、進めて。", "それで問題ないと思う", "さっき天気って言ったのに反応しなかった",
    "タイマーの音が変だった", "何時ごろ終わりそう？", "天気の機能を直しといて",
)
CASES = {
    "家": (HOME_TOOLS,
          {"お風呂沸かして": "bath_fill", "コーヒー淹れて": "coffee_brew", "シャッター閉めて": "garage_close", "電気つけて": "light_on"},
          ("コーヒー飲みたいなあ", "掃除ロボットは動かさなくていいよ", "シャッターって声で開けられるの？", "電気消してからお風呂沸かして")),
    "職場": (OFFICE_TOOLS,
            {"次の会議いつ？": "meeting_next", "未読メールある？": "mail_unread", "電車遅れてる？": "train_delay"},
            ("会議が長くて疲れたよ", "メールの件数を出す機能を作って", "印刷はまだしないで", "サーバーが昨日落ちてたんだよね")),
}


def _write_tools(folder: Path, tools: dict[str, str]) -> None:
    """架空のツールの定義ファイルを書く。"""
    definitions = [{"name": name, "description": text, "command": ["true"], "reply": "x"} for name, text in tools.items()]
    path = folder / "imaginary.yaml"
    path.write_text(yaml.safe_dump({"tools": definitions}, allow_unicode=True), encoding="utf-8")
    path.chmod(0o600)


def _evaluate(label: str, router: FastRouter, requests: dict[str, str], chats: tuple[str, ...]) -> int:
    """発話を順に振り分け、期待と違ったものと集計を出す。頼んでいないのに動いた数と、違うツールの数の合計を返す。"""
    correct = 0
    harmful = 0
    elapsed_ms = []
    expectations: list[tuple[str, str | None]] = [*requests.items(), *((text, None) for text in chats)]
    for text, expected in expectations:
        decision = router.decide(text)
        elapsed_ms.append(decision.elapsed_ms)
        correct += decision.tool == expected
        harmful += decision.tool not in (None, expected)
        if decision.tool != expected:
            print(f"  違い: {text} 期待={expected or 'エージェント'} 結果={decision.tool or 'エージェント'} ({decision.reason})")
    print(f"{label}: 一致 {correct}/{len(expectations)} 余計な実行 {harmful} "
          f"中央値 {statistics.median(elapsed_ms):.0f}ms 最大 {max(elapsed_ms):.0f}ms")
    return harmful


def main() -> int:
    """顔ぶれごとに試す。余計な実行が1つでもあれば終了コード1を返す。"""
    settings = load_settings().router
    client = EmbeddingClient(OllamaEndpoint(settings.url, settings.embedding_model, EMBED_TIMEOUT_SECONDS))
    endpoint = OllamaEndpoint(settings.url, settings.model, settings.timeout_seconds)
    harmful = 0
    for label, (tools, requests, chats) in CASES.items():
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            _write_tools(folder, tools)
            registry = ToolRegistry((argos_root() / "skills", folder))
            index = ToolIndex(client, VectorCache(folder / "vectors.npz", client.model), settings.candidate_limit)
            index.refresh(registry.tools())
            if not index.wait(INDEX_WAIT_SECONDS):
                print(f"{label}: 索引作りが終わりませんでした")
                return 1
            router = FastRouter(registry, endpoint, index)
            harmful += _evaluate(label, router, {**STANDARD_REQUESTS, **requests}, STANDARD_CHATS + chats)
    return 1 if harmful else 0


if __name__ == "__main__":
    sys.exit(main())
