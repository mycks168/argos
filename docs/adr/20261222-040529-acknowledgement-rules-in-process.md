---
id: 20261222-040529-acknowledgement-rules-in-process
title: 最初の一言の選択を ARGOS の中で行い、相づち API を廃止する
status: accepted
date: 2026-12-22
phase: implementation
supersedes: []
superseded_by: []
related: []
---

## 背景

stt-gateway の最初の返事がないとき、ARGOS は相づち API（`services/argos-acknowledgement-api`、127.0.0.1:23032）に発話を送り、
語尾に合った一言（「すぐ調べるね。」など）を選ばせていた。API の中身は、約 55 行の規則ファイルと語尾を照らすだけだった。

API は、トークンが設定されていないと固定の既定トークンで認証を通していた（Issue #13）。
chives では API 側にトークンが設定されておらず、ARGOS が送るトークンとも合わないため、呼び出しはすべて 401 になり、
実際にはランダム選択に落ちていた。呼び出し元は ARGOS だけだった。

API を別にしていたのは、規則を書き換えても ARGOS 本体を再起動せずに済ませるためと考えられる。

## 決定

- 語尾と規則を照らす処理を ARGOS の中に取り込む（`argos.services.acknowledgement`）。規則ファイルは `src/argos/services/acknowledgement/rules.yml` に置く。
- 規則ファイルは発話のたびに読み直し、書き換えを再起動なしで効かせる。
- 相づち API のサービス・systemd unit・インストーラーの登録・`config.yaml` の `acknowledgement:` を削除する。

## 理由

規則を照らすだけの処理のために、別のサービス・ポート・トークンを持つと、設定の食い違いや認証の穴が生まれる。
実際に両方が起きていた。ARGOS の中で毎回読み直せば、再起動なしで規則を変えられるという利点は残る。

## 却下した案

- トークンを必須にして API を残す: 動く部品が 1 つ多いままで、トークンを 2 か所でそろえる手間も残る。
- API ごと削除し、規則による選択もやめる: stt-gateway の返事がないときに、語尾に合った一言を言えなくなる。

## 影響

- `src/argos/services/acknowledgement/`（`phrase_rules.py`・`selector.py`・`rules.yml`）、`src/argos/core/app.py`、設定（`config.py`・`config_groups.py`・`yaml_config.py`・ダッシュボードの設定画面の説明）
- `services/argos-acknowledgement-api` と `systemd/argos-acknowledgement-api.service` を削除
- 導入済みの端末では `argos-acknowledgement-api.service` を止めて無効にする必要がある（インストーラーは削除したサービスを止めない）
- `docs/basic_design.md`、`docs/bundled_installer.md`、スキル `argos-acknowledgement`
