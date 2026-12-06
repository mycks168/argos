# 変更の経緯

## 2026-12-06 端末からのストリーミング（設計）

- 車の argos-android の PTT は `POST /api/terminal/turn` で録音をまとめて送るため、母艦のマイクで使っている相槌と最初の返事（stt-gateway の `/stream`）が使えなかった。端末が話しながら音声を送る入口として、WebSocket `/api/terminal/stream` を足すことにした。
- Web の🎤ボタンとページの PTT キーは、今の `POST /api/terminal/turn` のままにした（利用者の判断）。
- 車で話している間は、母艦の状態を「録音中」にし、家の画面にも出すことにした（利用者の判断）。
- 相槌と最初の返事は、話した端末だけで鳴らす。

### 却下した案

- 端末が stt-gateway へ直接つなぐ案。相槌の音声の合成、最初の返事を使った進捗の音声、スロットとの対応を、母艦の外へ二重に持つことになるため。
- 録音を HTTP で少しずつ送り（chunked）、返事を SSE で受ける案。HTTP/1.1 では送り終えるまで返事を読めず、話している最中の相槌を返せないため。
- WebSocket 用に別のポートでサーバーを立てる案。Tailscale Serve と認証の設定を、もう 1 つ持つことになるため。

## 2026-12-05 車のGalaxyの操作（android-control）

- 車の地図の操作を、Waydroid の Google マップから、車のGalaxyで動く argos-android へ移すため、`skills/android-control` を加えた。ARGOS 本体の改修は、設定の項目（`android.url`・`android.token_file`）の追加だけにした。
- Waydroid の Google マップを操作する `waydroid-google-maps` スキル（`map_*`）は削除した。「〇〇までナビして」が両方のスキルに当たり、どちらが動くか決まらなくなるため。Waydroid そのものと画面の置き方（`argos-screen-layout`）は残した。
- 受け口のトークンは `config.yaml` に直接書かず、`~/.config/argos/` 以下のファイルから読むことにした。
- ルート沿いの検索は、既に使っている OSRM・国土地理院の住所検索・Overpass を組み合わせた。新しい有料 API とキーを増やさないため。
- 経由地は座標で渡すことにした。施設名だと Google マップが別の支店に解決することがあるため。
- Overpass には、place-search スキルと違って `curl/7.81.0` の User-Agent を使わなかった。2026-12-05 時点で、この値は 406 で拒まれたため。

### 却下した案

- Google の Places API（Search Along Route）で候補を探す案。精度は高いが、API キーと課金が要る。
- ルート全体（先の上限なし）を検索する案。遠くの候補は寄り道に向かず、Overpass への要求も長く遅くなる。
