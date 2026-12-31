# チャットブリッジ

ARGOS と家族の Discord をつなぐサービスです。

- 「ご飯だよって家族に通知して」と話すと、家族のチャンネルにボットが「ご飯だよ」と投稿します。
- 家族がチャンネルに書いたことを、ARGOS が「花子から。迎えに来て」と読み上げます。
- ボットをメンションするか、ダイレクトメッセージを送ると、ARGOS がチャットの中で答えます。

## 使い方

### 1. Discord のボットを用意する

1. [Discord の開発者画面](https://discord.com/developers/applications)で「New Application」を押し、名前を付けます。
2. 「Bot」の「Reset Token」を押し、出てきたトークンを控えます。トークンはパスワードと同じです。人に見せたり、チャットに貼ったりしないでください。
3. 同じ「Bot」の画面で「Message Content Intent」を有効にします。投稿の読み上げと、相談への返事に使います。
4. 「OAuth2」の「URL Generator」で `bot` を選び、権限は「View Channels」「Send Messages」「Read Message History」「Add Reactions」を選びます。
5. できた URL をブラウザで開き、家族のサーバーにボットを招待します。
6. Discord の設定で「開発者モード」を有効にします。チャンネルや人を右クリックして「ID をコピー」を選ぶと、番号が取れます。

### 2. 設定を書く

```bash
mkdir -p ~/.config/argos/chat-bridge && cd ~/.config/argos/chat-bridge
touch config.yaml secrets.env && chmod 600 config.yaml secrets.env
echo "CHAT_BRIDGE_API_TOKEN=$(openssl rand -hex 32)" >> secrets.env
```

`secrets.env` に、控えたトークンを足します。読み上げか返事を使うなら、ARGOS 本体の `ARGOS_DASHBOARD_TOKEN` と同じ値も書きます。

```text
HOME_BOT_TOKEN=（ボットのトークン）
ARGOS_DASHBOARD_TOKEN=（ARGOS 本体のトークン）
```

`config.yaml` に、ボットと宛先を書きます。番号は引用符で囲んでください。

```yaml
bots:
  - name: home
    type: discord
    token_env: HOME_BOT_TOKEN
    slot: {name: 家, provider: antigravity}   # 相談に答えるスロット。書かなければ答えない
    allowed_members: [花子]                    # 相談してよい人。ほかの人には答えない
destinations:                       # チャンネルへの宛先
  - {name: 家族, bot: home, channel_id: "100000000000000001", is_read_aloud: true}  # 読み上げないなら false
members:                            # 個人への宛先と、読み上げるときの呼び名
  - name: 花子
    aliases: [お母さん, はなこ]       # 送るときに使える、ほかの呼び方。なくてもよい
    accounts: [{type: discord, user_id: "200000000000000001"}]
    message_bot: home
```

- `aliases` には、1人に決まる呼び方だけを書きます。同じ呼び方を2人に付けると、起動しません。ARGOS は誰が話しているかを区別しないので、話す人によって相手が変わる呼び方は書かないでください。
- 聞き取りでよく間違えられる名前があれば、その間違いを `aliases` に足すと、すぐ送れるようになります。
- 個人へ送れるのは、ボットと同じサーバーにいて、ダイレクトメッセージを受け取る設定にしている人だけです。
- `slot` には、ARGOS 本体の `agent.slots` にある名前と provider を書きます。1つのスロットを、2つのボットでは使えません。
- 1人ずつ専用のボットを作るときは、`bots` に足して、本体のスロットに `is_private: true` を付けます。そのスロットの会話は、ARGOS の画面にも声にも出なくなります。
- 夜は声を出したくないなら、`quiet_hours: [{start: "23:00", end: "06:00"}]` を足します。その間の投稿は画面だけに出ます。
- 別の機械でも ARGOS のボットを動かしているなら、`peer_bots: [{name: 個人用, type: discord, user_id: "番号"}]` を足すと、そのボットの知らせも読み上げます。
- `argos_url`（既定 `http://127.0.0.1:8765`）で、ARGOS 本体の場所を変えられます。
- `api_port`（既定 8771）で、ARGOS からの依頼を受けるポートを変えられます。

### 3. 動かす

```bash
cd services/chat-bridge
uv sync --no-dev
uv run --no-dev chat-bridge
```

常駐させるときは、リポジトリの一番上で次を実行します。

```bash
sed -e "s|@PROJECT_DIR@|$PWD|g" -e "s|@ARGOS_USER@|$USER|g" -e "s|@ARGOS_GROUP@|$(id -gn)|g" \
  services/chat-bridge/systemd/argos-chat-bridge.service | sudo tee /etc/systemd/system/argos-chat-bridge.service
sudo systemctl daemon-reload
sudo systemctl enable --now argos-chat-bridge
```

設定を変えたら `sudo systemctl restart argos-chat-bridge` で反映します。動かないときは `journalctl -u argos-chat-bridge -n 20` に理由が出ます。

### 4. 送る

| 話し方 | 動き |
|---|---|
| ご飯だよって家族に通知して | すぐ送る |
| 花子に駅に着いたよって送って | すぐ個人へ送る |
| それ、花子に送って | エージェントが直前の話をまとめて送る |

- 送ると「家族に「ご飯だよ」と送ったよ」と答えます。送ったものは、ARGOS からは取り消せません。
- 「届いたか分からない」と答えたときは、二重に送らないよう、チャットを確かめてから頼み直してください。
- 宛先を変えたあと、ARGOS がすぐ送れるようになるまで、最大10分ほどかかります。

### 5. 読み上げを聞く

- 最後に ARGOS へ話しかけた端末で鳴ります。長い文は途中で切り、「続きはチャットを見てね」と言います。
- 30分より前の投稿は、声に出さず画面だけに出します。
- 投稿に ⚠️ が付いたら、ARGOS に届いていません。
- 読まれたくない話は、別のチャンネルか、本人へのダイレクトメッセージでしてください。

### 6. チャットから相談する

- ボットをメンションするか、ボットへダイレクトメッセージを送ります。ボットの答えに返信すると、メンションしなくても話を続けられます。
- ボットが送った知らせへの返信は、相談ではなく、読み上げになります。
- 1つのボットは、相談に1つずつ順番に答えます。並べられるのは1人5件までです。
- ARGOS が本人確認でロック中のときは、「今は答えられないよ」と返します。
- 相談した人・日時・内容は、`~/.local/state/argos/chat-bridge/` に90日残ります。会話の履歴も ARGOS の機械に残り、管理する人は読めます。使い始める前に、家族に伝えてください。
- チャンネルでの相談は、そこにいる全員に見えます。
