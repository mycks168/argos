---
name: argos-acknowledgement
description: ARGOS がエージェントに渡す前に言う最初の一言（「すぐ調べるね。」「今見てみるね。」など）の選び方を直す。ARGOSの最初の返事、初期待機応答、アクノレッジ、acknowledgement、「やってみるね」がおかしい、「知ってる」系の返事がおかしい、などと言われたときに使う。
---

# ARGOS の最初の一言

stt-gateway の最初の返事がないとき、ARGOS は発話の語尾を規則ファイルと照らして最初の一言を選ぶ。
どの規則にも合わなければ、`agent.progress_start_phrases`（未設定なら組み込みの候補）からランダムに選ぶ。

## 手順

1. 規則は `/opt/argos/src/argos/services/acknowledgement/rules.yml` にある。言い回しの変更は、まずこのファイルを直す。
   - `keywords`（語尾の一覧）と `phrase`（言う一言）の組を並べる。上から順に照らし、最初に合った規則を使う。
2. 規則を足したり変えたりしたら、`/opt/argos/tests/test_acknowledgement.py` の `test_bundled_rules_choose_phrase_by_ending` に例を足す。
3. `cd /opt/argos && uv run --extra dev pytest -q tests/test_acknowledgement.py` で確かめる。
4. 規則ファイルは発話のたびに読み直されるので、ARGOS の再起動は要らない。

## してはいけないこと

- 言い回しの変更だけのために、照らし方のコード（`phrase_rules.py`・`selector.py`）を変えない。利用者に明示的に頼まれたときだけ変える。
- 利用者に頼まれていないのにコミットしない。
