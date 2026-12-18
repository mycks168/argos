# Antigravity 常駐ストリーム方式（execution_mode: stream）

## 概要

`agy` を stream-json モードでスロットごとに1つ起動したままにし、発話のたびに起動し直す時間をなくす。
回答は構造化された JSON で受け取るため、tmux 方式のように画面やフックから回答を拾わない。
会話表示は従来の CLI 方式と同じで、ターミナル表示にはならない。

対象はローカルの `antigravity` スロットだけ。ほかの provider やリモートスロットで指定すると設定エラーになる。

## 設定

```yaml
- type: local
  name: Antigravity高速
  provider: antigravity
  execution_mode: stream
  cwd: /opt/argos
  model: gemini-4-hydrogen-low
  ptt_cycle: true
```

`model`・`command`・`extra_args` と、`agents.antigravity` の `skip_permissions`・`sandbox`・`prompt_prefix` は CLI 方式と同じく使える。
`agents.antigravity.print_timeout`（例: `10m0s`）は1ターンの待ち時間の上限になる。`0s` なら無期限。
`extra_args` に入出力形式やプロンプトの指定（`--input-format`・`--output-format`・`--print`・`-p`）を書いても、値ごと無視する。

## 動き

- 起動コマンド: `agy [--dangerously-skip-permissions] [--sandbox] [--model M] [--conversation ID] [extra_args] --input-format stream-json --output-format stream-json --print=`
- 起動直後の `init` イベントの会話IDを、`agent.state_path` のファイルにスロット単位で保存する。
  ARGOS や agy が再起動したら、次の発話のときに保存した会話IDで再開する。
- 発話は標準入力へ1行の JSON（`{"event":"user","message":{"role":"user","content":"…"}}`）で送る。
- `step_update` のうち `step_type: agent_response` の `text_delta` を届いた順に返す。ツール実行の途中経過は返さない。
  `result` の `response` はこの差分をつないだものと一致する。
- `result` が `SUCCESS` 以外なら、エラーとしてターンを失敗にする。プロセスはそのまま次のターンに使う。
- 次の場合はプロセスを止め、次の発話で起動し直す。
  - ターンの途中で agy が終了した
  - 待ち時間の上限を超えた
  - 呼び出し側がターンの途中で読み出しをやめた（読み残しが次のターンへ混ざるのを防ぐ）
- 会話のリセットでは、プロセスを止めて保存した会話IDを消す。次の発話から新しい会話になる。
- 同じスロットへの発話は1ターンずつ順に処理する。
- プロセスは Runner（`argos-agent-runner`）の中で保持し、Runner の終了時に止める。
- agy の標準エラーは `/tmp/argos/antigravity-stream-error.log` に追記する。

## 実測（chives、gemini-4-hydrogen-low）

| 方式 | 内容 | 所要時間 |
|---|---|---|
| CLI 方式（参考、2026-12-18） | 今日の名古屋市の天気 | 14.20秒 |
| stream 方式 1ターン目（起動込み） | 1+1は？ | 6.33秒 |
| stream 方式 2ターン目 | さっきの答えに3を足すと？ | 2.23秒 |

## 制限

- 起動時のログインや workspace の信頼確認は事前に済ませておく。起動できない場合は「起動に失敗しました」のエラーになる。
- 実行中のターンを途中で止める操作はまだない。
