---
name: android-control
description: 車のナビ（車のスマホのナビ送りを通す）と車のスマホ（argos-android）のGoogleマップでナビし、Spotify・メディアを操作し、ナビ中のルート沿いの施設を探して経由地にする。ドライバーが「〇〇までナビして」「〇〇を地図で見せて」「ルート全体見せて」「案内をやめて」「ダッシュボードを見せて」「地図に戻して」「途中のガソリンスタンドを探して」「2番に寄って」「次の曲」などと言ったときに使う。
---

# 車のスマホの操作（android-control）

車のスマホで動く argos-android の受け口へ指示を送る。操作は `argos-tool` の `car_*` ツールで行う（一覧は `argos-tool list`）。

```bash
cd /opt/argos
uv run argos-tool run car_navigate --args '{"destination": "箱根湯本駅"}'
uv run argos-tool run car_navigate --args '{"destination": "コンビニ", "target": "maps"}'
uv run argos-tool run car_route_search --args '{"category": "fuel"}'
uv run argos-tool run car_add_stop --args '{"number": 2}'
```

ツールにない操作だけ、スクリプトを ARGOS の Python で直接使う。設定は ARGOS の `config.yaml` から読むため、作業フォルダはどこでもよい。

```bash
P=/opt/argos/.venv/bin/python
S=/opt/argos/skills/android-control/scripts/android_control.py
$P $S navigate --waypoint 小田原駅 -- 箱根湯本駅  # 経由地つきでナビを始める（--waypoint は順に複数、--target car|maps）
$P $S spotify spotify:playlist:<id>                 # Spotify で開く
$P $S media play_pause                              # 再生と一時停止を切り替える
```

## 車のナビとGoogleマップ

- 目的地は、言われなければ車のナビに送る。車のナビに送れない（ナビ送りが入っていない・車のナビがつながっていない・場所が見つからない など）ときは、理由を添えて車のスマホのGoogleマップで案内する。
- 「車のナビで」なら `target: car`（送れなくてもGoogleマップは使わない）、「マップで」「スマホで」なら `target: maps`。
- 車のナビとGoogleマップは、それぞれの目的地を別々に覚える。ルート全体・ルート沿いの検索・経由地の追加は、最後に始めた方のナビに対して行う。
- 車のナビへは、車のスマホが場所を調べて送る。返事に目的地の住所が入るので、違う場所なら言い直してもらう。車のナビの画面で「開始」を押すと案内が始まる。
- 車のナビの案内は止められない。「案内をやめて」はGoogleマップのナビだけを終える。
- 車のナビの経由地は4か所まで。経由地を足すときは、経路を丸ごと送り直す。

## ルート沿いの施設

- ナビ中の目的地・経由地までの道路沿い（OSRM）で、ルートから500m以内・現在地より先にある施設を、道のりの近い順に3件まで答える。探すのは先の50kmまで。
- 種類: `fuel`（ガソリンスタンド）、`convenience`（コンビニ）、`restaurant`（飲食店）、`cafe`（カフェ）、`toilets`（トイレ）、`rest_area`（道の駅・SA・PA）。
- 現在地は ARGOS の `/api/location`（car-logger から取る）、目的地の座標は国土地理院の住所検索（車のナビは、車のスマホが調べた座標）、施設は OpenStreetMap（Overpass）。混んでいると答えまで数十秒かかる。
- 答えた候補は番号つきで覚えておく。利用者が番号で選んだら `car_add_stop` で経由地にする。経由地は、ルート上の位置に合う順番に入る。

## 返事

- 標準出力の最後の行が読み上げる文。できなかったときは終了コード1で、理由を同じ文に含める。そのまま利用者に伝える。

## 設定

- `config.yaml` の `android.url`（`ARGOS_ANDROID_URL`）: 受け口の URL。例: `http://<スマホのTailscale IP>:8790`
- `android.token_file`（`ARGOS_ANDROID_TOKEN_FILE`、既定 `~/.config/argos/android-control.token`）: 受け口のトークン。アプリの設定画面の「受け口のトークンをコピー」で取れる。
- 目的地・経由地・候補は、車のナビとGoogleマップの別に `~/.local/state/argos/android-trip.json` に残る。
- 受け口が開いているのは、アプリが位置を記録している間だけ。
