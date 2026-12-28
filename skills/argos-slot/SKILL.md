---
name: argos-slot
description: ARGOSの会話スロット（話しかける相手のエージェント）を切り替える。「Codexに切り替えて」「次のスロットにして」「前の相手に戻して」と言われたときに使う。
---

# 会話スロットの切り替え

```bash
cd /opt/argos
uv run argos-tool list | grep slot_                                   # 選べる名前を見る
uv run argos-tool run slot_select --args '{"name": "Codex"}'          # 名前で選ぶ
uv run argos-tool run slot_move --args '{"direction": "next"}'        # 次（previous で前）
```

- 成功すると `reply` に「Codexに切り替えたよ。」のような1行が入る。
- どのスロットか決められないときは、選べる名前を示して利用者に確かめる。似た名前（「Codex」と「Codex常駐」など）を推測で選ばない。
- 切り替えると、今答えているスロットは選択中でなくなり、続きの返事は未読として残る。切り替えは最後に行い、ほかの依頼があれば先に片付ける。
- 次・前でたどるのは、設定の `ptt_cycle` が true のスロットだけ（1つもなければ全部）。ボタンでの切り替えと同じ。
