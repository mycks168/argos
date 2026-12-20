---
name: current-location
description: ARGOSが持っている現在地（緯度・経度・更新時刻）を取る。現在地の座標が必要なとき、「今どこ」と聞かれたとき、周辺検索や地図表示の前に今いる場所を確かめたいときに使う。
---

# ARGOSの現在地

現在地は、ARGOS本体がgpsdやスマホから集めたものを、`argos-tool` の `current_location` で取る。

```bash
cd /opt/argos
uv run argos-tool run current_location
```

- 成功すると `reply` に「現在地は緯度 35.07717、経度 136.99986（12/21 08:21 更新、取得元 remote）」のような1行が入る。
- 更新時刻が古いときは、今いる場所とずれている可能性があることを利用者に伝える。
- `ok` が `false` なら、`stderr` に理由が入る。HTTP 401 は認証の失敗、つながらないときはARGOSが止まっている。
- 現在地を取るために、ダッシュボードの `/api/location` へ自分でHTTPを書かない。認証はこのツールが行う。
- 認証のトークンは、ARGOSが渡す環境変数 `ARGOS_DASHBOARD_TOKEN`（元は `config.yaml` の `dashboard.token`）にある。`.env` ファイルは使わない。トークンの値は表示しない。
