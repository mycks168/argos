---
name: android-control
description: 車のGalaxy（argos-android）のGoogleマップ・Spotify・メディアを操作し、ナビ中のルート沿いの施設を探して経由地にする。ドライバーが「〇〇までナビして」「〇〇を地図で見せて」「ルート全体見せて」「案内をやめて」「ダッシュボードを見せて」「地図に戻して」「途中のガソリンスタンドを探して」「2番に寄って」「次の曲」などと言ったときに使う。
---

# 車のGalaxyの操作（android-control）

車のGalaxyで動く argos-android の受け口へ指示を送る。高速振り分けやエージェントからは、`argos-tool` の `car_*` ツールでも使える。

```bash
cd /opt/argos
uv run argos-tool run car_navigate --args '{"destination": "箱根湯本駅"}'
uv run argos-tool run car_route_search --args '{"category": "fuel"}'
uv run argos-tool run car_add_stop --args '{"number": 2}'
```

スクリプトを直接使うとき:

```bash
S=/opt/argos/skills/android-control/scripts/android_control.py
python $S navigate -- 箱根湯本駅              # ナビを始める（--waypoint 経由地 を前に置けば経由地つき）
python $S place -- 箱根湯本駅                 # 場所を表示する（ナビは始めない）
python $S overview                           # ナビ中の目的地までのルート全体を表示する（-- 目的地 で指定も可）
python $S stop                               # ナビを終える
python $S dashboard                          # ダッシュボードを前面に出す（ナビは続く）
python $S map                                # Googleマップを前面に戻す
python $S spotify spotify:playlist:<id>      # Spotify で開く
python $S media next                         # play / pause / play_pause / next / previous
python $S along-route fuel                   # ルート沿いの施設を探す
python $S add-stop 2                         # 直前に答えた候補の2番を経由地にしてナビし直す
```

## ルート沿いの施設

- ナビ中の目的地・経由地までの道路沿い（OSRM）で、ルートから500m以内・現在地より先にある施設を、道のりの近い順に3件まで答える。探すのは先の50kmまで。
- 種類: `fuel`（ガソリンスタンド）、`convenience`（コンビニ）、`restaurant`（飲食店）、`cafe`（カフェ）、`toilets`（トイレ）、`rest_area`（道の駅・SA・PA）。
- 現在地は ARGOS の `/api/location`（car-logger から取る）、目的地の座標は国土地理院の住所検索、施設は OpenStreetMap（Overpass）。混んでいると答えまで数十秒かかる。
- 答えた候補は番号つきで覚えておく。利用者が番号で選んだら `add-stop` で経由地にする。経由地は、ルート上の位置に合う順番に入る。

## 返事

- 標準出力の最後の行が読み上げる文。できなかったときは終了コード1で、理由を同じ文に含める。そのまま利用者に伝える。
- ナビの開始・終了・経由地の追加は誤ると困るため、利用者に確かめてから実行する。

## 設定

- `config.yaml` の `android.url`（`ARGOS_ANDROID_URL`）: 受け口の URL。例: `http://<GalaxyのTailscale IP>:8790`
- `android.token_file`（`ARGOS_ANDROID_TOKEN_FILE`、既定 `~/.config/argos/android-control.token`）: 受け口のトークン。アプリの設定画面の「受け口のトークンをコピー」で取れる。
- 目的地・経由地・候補は `~/.local/state/argos/android-trip.json` に残る。
- 受け口が開いているのは、アプリが位置を記録している間だけ。
