---
name: current-time
description: 今の時刻と、今日の日付・曜日を答える。「今何時」「今日は何日」「何曜日」と聞かれたときに使う。
---

# 今の時刻

```bash
cd /opt/argos
uv run argos-tool run current_time
```

- 成功すると `reply` に「12月29日火曜日、15時4分だよ。」のような1行が入る。時刻は ARGOS を動かしている機械の時計とタイムゾーンに従う。
