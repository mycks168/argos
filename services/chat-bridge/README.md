# チャットブリッジ

ARGOS から、家族の Discord へメッセージを送るサービスです。「ご飯だよって家族に通知して」と話すと、家族のチャンネルにボットが「ご飯だよ」と投稿します。

家族の投稿の読み上げと、メンションへの返事には、まだ対応していません。

## 使い方

### 1. Discord のボットを用意する

1. [Discord の開発者画面](https://discord.com/developers/applications)で「New Application」を押し、名前を付けます。
2. 「Bot」の「Reset Token」を押し、出てきたトークンを控えます。トークンはパスワードと同じです。人に見せたり、チャットに貼ったりしないでください。
3. 「OAuth2」の「URL Generator」で `bot` を選び、権限は「View Channels」と「Send Messages」を選びます。
4. できた URL をブラウザで開き、家族のサーバーにボットを招待します。
5. Discord の設定で「開発者モード」を有効にします。チャンネルや人を右クリックして「ID をコピー」を選ぶと、番号が取れます。

### 2. 設定を書く

```bash
mkdir -p ~/.config/argos/chat-bridge && cd ~/.config/argos/chat-bridge
touch config.yaml secrets.env && chmod 600 config.yaml secrets.env
echo "CHAT_BRIDGE_API_TOKEN=$(openssl rand -hex 32)" >> secrets.env
```

`secrets.env` に、控えたトークンを足します。

```text
HOME_BOT_TOKEN=（ボットのトークン）
```

`config.yaml` に、ボットと宛先を書きます。番号は引用符で囲んでください。

```yaml
bots:
  - {name: home, type: discord, token_env: HOME_BOT_TOKEN}
destinations:                       # チャンネルへの宛先
  - {name: 家族, bot: home, channel_id: "100000000000000001"}
members:                            # 個人への宛先（なくてもよい）
  - name: 花子
    accounts: [{type: discord, user_id: "200000000000000001"}]
    message_bot: home
```

- 個人へ送れるのは、ボットと同じサーバーにいて、ダイレクトメッセージを受け取る設定にしている人だけです。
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
