---
id: 20261221-113325-personal-skills-dir
title: 個人スキルは ~/.config/argos/skills に置き、標準のツールを黙って置き換えない
status: accepted
date: 2026-12-21
phase: implementation
supersedes: []
superseded_by: []
related: [20261221-082315-agents-use-passed-dashboard-token]
---

## 背景

利用者が自分の機能を ARGOS に足したい。これまで個人用に置けたのは `~/.config/argos/router-tools/*.yaml` のツール定義だけで、
エージェント向けの `SKILL.md` を置く場所はなかった。標準のスキル置き場（`/opt/argos/skills`）はリポジトリの中にあるため、
そこへ足すと ARGOS の更新と混ざる。

## 決定

- 個人スキルの置き場を `~/.config/argos/skills/<スキル名>/` にする。標準スキルと同じく、`SKILL.md` と `router.yaml` を置ける。
- エージェントへの指示に、置き場があれば標準と並べて個人スキルの置き場を書く。
- ツールの登録では、標準スキル → 個人スキル → 個人ツールの順に読む。同じ名前は先に読んだ方を使い、後の方は重複の誤りにする。
- 置き場の場所は固定にし、設定項目は作らない。ツールの登録とエージェントへの指示が同じ定数（`argos.extension_paths`）を見る。

## 理由

リポジトリの外に置けば、ARGOS を更新しても個人の拡張が消えない。
個人の定義が先に読まれると、同じ名前を付けただけで標準のツールが知らないうちに置き換わる。標準を置き換えたいときは、
設定で明示する別の仕組みで扱う。
場所を設定で変えられるようにすると、`argos-tool`（設定を受け取らずに既定の置き場を使う）とエージェントへの指示で、
見る場所が食い違うおそれがある。

## 却下した案

- `/opt/argos/skills` に個人のスキルも置く: ARGOS の更新や git の操作と混ざる。
- `router-tools` に `SKILL.md` も置けるようにする: ツール定義のファイル（`*.yaml`）とスキルのフォルダの形が違い、置き方が2通りになる。
- 個人の定義を後から読んで上書きする: 置き換わったことに気づけない。

## 影響

- `src/argos/extension_paths.py`（新規）、`src/argos/router/registry.py`、`src/argos/services/agent/client.py`
- `docs/basic_design.md` のツール置き場とシステム指示の節、`docs/user_manual.md`、`docs/platform-extensions.md`
