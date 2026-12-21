---
id: 20261221-134140-explicit-tool-overrides
title: 標準ツールの置き換えは extensions.overrides に名前を書いたときだけ許す
status: accepted
date: 2026-12-21
phase: implementation
supersedes: []
superseded_by: []
related: [20261221-113325-personal-skills-dir]
---

## 背景

個人スキルと個人ツールは標準の後に読み、同じ名前は誤りとしている（20261221-113325-personal-skills-dir）。
一方で、利用者が標準のツール（ナビの開始など）を自分の実装に差し替えたい場面がある。

## 決定

- config.yaml の `extensions.overrides` に、置き換えてよいツール名を配列で書く。
- 書いた名前に限り、2つ目に読んだ定義で置き換える。置き換えは1回だけで、3つ目の同じ名前は重複の誤りにする。
- 書いた名前を置き換える定義がないときは標準のまま動かし、どこにもない名前とあわせて理由を記録する。`argos-tool list` に出す。
- `argos-tool list` は、置き換えたツールに定義ファイルの場所を添える。
- ARGOS 本体と `argos-tool` は、同じ読み取り処理（`argos.extensions.tool_overrides`）で設定を得る。

## 理由

名前を書いたときだけ置き換えれば、置き換わったことを利用者が必ず知っている。
置き換えを1回に限ると、どの定義が使われているかが読み込み順の細かい規則に左右されない。
置き換え先がないときに止めずに標準で動かすのは、車の中で機能がまるごと使えなくなるのを避けるため。理由は記録して気づけるようにする。

## 却下した案

- 個人の定義を常に後勝ちにする: 同じ名前を付けただけで標準が知らないうちに置き換わる。
- 個人の定義に `override: true` を書く: 個人のファイルだけで標準の動作を変えられ、config.yaml を見ても置き換えが分からない。
- 置き換え先がないときに起動を止める: 設定の書き間違いで、運転中に標準のツールまで使えなくなる。

## 影響

- `src/argos/extensions.py`、`src/argos/router/registry.py`、`src/argos/tools/argos_tool.py`、`src/argos/core/app.py`
- `src/argos/config.py`、`src/argos/config_groups.py`、`src/argos/yaml_config.py`、`config.yaml.example`
- `docs/basic_design.md`、`docs/user_manual.md`、`docs/platform-extensions.md`
