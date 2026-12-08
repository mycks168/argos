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

## 2026-12-06 車のスマホの操作で確認を挟まない

- `car_navigate`・`car_stop_navigation`・`car_add_stop` の `safety: confirm` を外した。「ナビ出して」のたびに「出していい？」と聞かれ、運転中に答える手間が増えるだけだったため。どれも間違えてもすぐ言い直せる。
- エージェントが読む `skills/android-control/SKILL.md` から「確かめてから実行する」を消した。ツール定義の `safety` だけ外しても、エージェントは SKILL.md に従って聞き返していた。確認の要否はツール定義の `safety` だけで決め、各スキルの SKILL.md には書かないことにした（汎用の `skills/argos-tools/SKILL.md` が `argos-tool list` の表示に従って確かめる）。

### 却下した案

- ナビ開始だけ確認を外す案。終了と経由地の追加も、同じく言い直せば戻せるため。
- SKILL.md の文を「確かめずにすぐ実行する」に書き換える案。確認の要否を書く場所が `safety` と SKILL.md の 2 か所のままになり、片方だけ直す見落としがまた起きるため。

## 2026-12-06 ストリーミングで音声のないイベントを Opus に変換しない

- `/api/terminal/stream` で `audio: opus` を求められたとき、返事のすべてのイベント（`text`・`progress`・`done` など）を Opus の変換に通していた。音声のないイベントでは空のデータを ffmpeg に渡して毎回失敗し、イベントごとに ffmpeg を起動する時間もかかっていた。変換の関数が `audio`（WAV）のイベントだけを変換するようにし、`POST /api/terminal/turn` と同じ規則を 1 か所にまとめた。

## 2026-12-07 スキルのスクリプトは設定を 1 つの関数から得る

- エージェントが android-control のスクリプトを直接呼んだとき、`config.yaml` を読まずにスマホの URL とトークンがなく、ナビを始められなかった。`argos-tool` 経由なら設定が渡るが、直接呼ぶ道では渡らなかった。
- 同じ「環境変数、なければ config.yaml」の規則が、`argos-tool`・タイマー・雨雲レーダー・`window_layout` にそれぞれ書かれ、dashboard-overlay のスクリプトは今は使わない `.env` を探していた（運用中の環境には `.env` がなく、直接呼ぶとトークンを得られない）。
- `argos.yaml_config.project_environment()` を設けて、スキルのスクリプトとエージェント向けのコマンドはすべてこれで設定を得ることにした。どこから呼ばれても同じ設定で動く。`.env` を探す処理は消した。
- `argos-tool` は、空の環境変数を `config.yaml` の値で補うようになった。他のスクリプトと同じ規則にそろえるため。
- android-control の `SKILL.md` は、ツールにある操作を `argos-tool` に寄せ、直接の呼び方はツールにない操作（経由地つきのナビ・Spotify・再生の切り替え）だけを ARGOS の Python で書いた。

### 却下した案

- エージェントが作った、android-control のスクリプトだけに config.yaml の読み込みを足す修正。同じ規則の写しが 1 つ増えるだけで、ほかのスキルでは同じ失敗が残るため。
- スクリプトに対応するツール（Spotify を開く・経由地つきのナビ）を足して、直接呼ぶ道をなくす案。声で URI などを言うことはなく、ツールが増えると高速振り分けの判断も遅くなるため。
