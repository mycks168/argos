# 変更の経緯

## 2026-12-05 argos-tool が config.yaml の設定を渡す

- `argos-tool` から動かしたツールは `config.yaml` の設定を受け取れず、エージェントから `car_*` を使うと「受け口の URL が設定されていません」で失敗していた。ARGOS 本体と同じく、`config.yaml` を環境変数にしてからツールを動かすことにした。
- 設定ファイルは、作業フォルダではなく ARGOS のフォルダの `config.yaml` を既定にした（`ARGOS_CONFIG_FILE` があればそれ）。
- 文書・テスト・ツールの説明から、自宅の機器のホスト名と機種名を外した。

### 却下した案

- 各スキルのスクリプトが自分で `config.yaml` を読む案。スキルごとに同じ処理を持つことになり、読み方もずれるため。

## 2026-12-05 車のスマホの操作（android-control）

- 車の地図の操作を、Waydroid の Google マップから、車のスマホで動く argos-android へ移すため、`skills/android-control` を加えた。ARGOS 本体の改修は、設定の項目（`android.url`・`android.token_file`）の追加だけにした。
- Waydroid の Google マップを操作する `waydroid-google-maps` スキル（`map_*`）は削除した。「〇〇までナビして」が両方のスキルに当たり、どちらが動くか決まらなくなるため。Waydroid そのものと画面の置き方（`argos-screen-layout`）は残した。
- 受け口のトークンは `config.yaml` に直接書かず、`~/.config/argos/` 以下のファイルから読むことにした。
- ルート沿いの検索は、既に使っている OSRM・国土地理院の住所検索・Overpass を組み合わせた。新しい有料 API とキーを増やさないため。
- 経由地は座標で渡すことにした。施設名だと Google マップが別の支店に解決することがあるため。
- Overpass には、place-search スキルと違って `curl/7.81.0` の User-Agent を使わなかった。2026-12-05 時点で、この値は 406 で拒まれたため。

### 却下した案

- Google の Places API（Search Along Route）で候補を探す案。精度は高いが、API キーと課金が要る。
- ルート全体（先の上限なし）を検索する案。遠くの候補は寄り道に向かず、Overpass への要求も長く遅くなる。
