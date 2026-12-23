---
id: 20261223-175046-quality-baseline-repayment
title: 品質ゲートの既存違反は、ベースラインの一覧で管理し、触ったファイルから返す
status: accepted
date: 2026-12-23
phase: implementation
supersedes: []
superseded_by: []
related: []
---

## 背景

`src/argos` には、品質ゲートの既存違反が ruff 372 件・mypy 453 件ある（2026-12-23）。
これまでの作業では「自分の変更で違反を増やしていない」ことだけを確かめ、既存の違反は報告にとどめてきた（Issue #19）。

## 決定

- ファイルごとの違反数を `docs/quality-baseline.md` に一覧として置き、返す基準にする。
- 機能の作業で触ったファイルは違反を増やさず、小さな違反はその作業の中で直す。
- 大きな整理が要るファイル（`tools/window_layout.py`・`installer.py`・`services/dashboard/server.py`・`core/app.py`）は、一覧に印を付けるだけにする。手を付けると決めたときに、その1件を Issue にする。

## 理由

- 開発しているのは実質一人で、作業を人に割り振る必要がない。残りは一覧で分かる。
- 急がない大きな整理を先に Issue にしても、置かれたままになる。

## 却下した案

- 大きな整理を4件の Issue に先に分ける: 完了を1件ずつ言えるが、今は手を付ける予定がなく、Issue が放置されるだけになるため。
- 既存の違反を一度に全部直す: 量が多く、実機で確かめながら進められないため。
