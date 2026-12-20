---
id: 20261221-082315-agents-use-passed-dashboard-token
title: エージェントとスキルは、ARGOS が渡す ARGOS_DASHBOARD_TOKEN で現在地を取り、.env は使わない
status: accepted
date: 2026-12-21
phase: implementation
supersedes: []
superseded_by: []
related: []
---

## 背景

ダッシュボードに閲覧キーを設定しているため、`/api/location` はキーかトークンがないと現在地を返さない。
旅行中、エージェント（Antigravity）が自分で書いたスクリプトが、もう存在しない `/opt/argos/.env` からトークンを読もうとして、認証なしで問い合わせ、401 で現在地を取れなかった。
スキルの説明にも「トークンは `~/argos/.env` にある」という記述が残っていた。
また、`dashboard-overlay` と `android-control` の現在地取得はトークンを付けておらず、雨雲レーダーと天気予報は黙って既定の地点を表示していた。

## 決定

- トークンの置き場所は `config.yaml` の `dashboard.token` だけにする。ARGOS はこれを環境変数 `ARGOS_DASHBOARD_TOKEN` としてエージェントとスキルへ渡す。
- スキルのスクリプトは、現在地を取るときにこのトークンを Bearer ヘッダーで付ける。
- エージェントが現在地を知りたいときのために、`current-location` スキルと `current_location` ツールを用意し、自分で HTTP を書かせない。
- スキルの説明から `.env` を読む手順を消す。

## 理由

トークンを1か所にすれば、片方だけ変えて食い違うことがない。
認証の手順をツールにまとめておけば、エージェントが毎回推測でスクリプトを書いて失敗することを防げる。

## 却下した案

- `/opt/argos/.env` を作り直してトークンを書く: `config.yaml` と同じトークンが2か所にでき、更新漏れで再び食い違う。
- `/api/location` だけ閲覧キーの対象から外す: LAN に現在地を無認証で公開することになる。

## 影響

- `skills/current-location`（新規）、`skills/dashboard-overlay/scripts/send_overlay.py` ほかの現在地取得、`skills/android-control/scripts/route_search.py`
- `skills/argos-terminal-control/SKILL.md`、`skills/argos-acknowledgement/SKILL.md`
- `docs/basic_design.md` の現在地取得APIの節とツール置き場の同梱定義
