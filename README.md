# WebClass 課題通知 Discord Bot

WebClassの課題(レポート)をチェックして、未提出・本日締切の課題をDiscordに通知するBotです。
**各自デプロイ型**: このリポジトリをそのまま自分でホスティングし、自分のDiscordサーバーに招待して使います。

## ⚠️ ログイン方式についての重要な注意

このBotが対象とするWebClass(`webclass.kosen-k.go.jp`)は **Microsoft Entra ID (Azure AD) のSAML SSO** でログインする仕様で、
ID/パスワードを直接フォームに入力する方式では認証できません。さらにMFA(多要素認証)が
有効な場合があり、これはBotが完全自動で突破することは原理的に不可能です。

そのため本Botは以下の方式を採用しています。

1. 自分のPCで `tools/login_helper.py` を実行し、ブラウザでいつも通り手動ログイン(MFA含む)する
2. ログイン成功時のセッション情報(Cookie)が `storage_state.json` として保存される
3. そのファイルをDiscordの `/login` コマンドに添付してBotへ渡す(以後、コード編集やID/PW入力は不要)
4. Botはそのセッションを使ってWebClassのページを取得する
5. セッションが切れたら(目安: 数週間〜数ヶ月程度、Microsoft側のポリシーに依存)、
   Botが通知チャンネルに知らせるので、もう一度 1〜3 を行う

> セッションファイルはログイン済みCookie、つまり**パスワードと同程度に機密**です。
> 第三者と共有したり、公開リポジトリにコミットしないでください(`.gitignore`で除外済み)。

## できること

- `/login` — `storage_state.json` を添付してセッションを登録
- `/logout` — 登録セッションを削除
- `/session_status` — セッションが有効か確認
- `/set_channel` — 通知を送るチャンネルを設定
- `/assignments` — 現在の課題一覧(受付中・期限切れ)を表示
- `/today` — 本日が締切の課題を表示
- `/check` — 今すぐ新着課題をチェックして通知
- 毎朝指定時刻に「本日締切の課題」を自動通知
- 定期的に新着課題をチェックして自動通知

### 既知の制限

- 教材一覧の「利用可能期間」から締切を判定しているため、**提出済みかどうかは判定できません**。
  提出状況は各自WebClassの「マイレポート」タブで確認してください。
- WebClassのHTML構造は学校・コースによって差異があり得ます。うまく取得できない場合は
  [bot/webclass_client.py](bot/webclass_client.py) の `_extract_assignments_from_course_html` を調整してください。

## 1. Discord Botの作成

1. [Discord Developer Portal](https://discord.com/developers/applications) で `New Application` を作成
2. `Bot` タブで `Add Bot` → `Reset Token` でトークンを取得(あとで `.env` に設定)
3. `Privileged Gateway Intents` は特に有効化不要(スラッシュコマンドのみ使用)
4. `OAuth2 > URL Generator` で `bot` と `applications.commands` にチェックし、
   権限は `Send Messages` `Embed Links` `Read Message History` 程度を付与してURLを発行
5. 発行されたURLから自分のサーバーにBotを招待

## 2. デプロイ方法

データの永続化方法が2通りあります。**`DATABASE_URL` を設定するとPostgreSQL(Supabase等)に、
未設定ならローカルファイル(`data/`)に保存**されます。Koyebのように永続ディスクのない
ホスティングを使う場合は必ずPostgreSQLを使ってください。

### A. Koyeb + Supabase(永続ディスク不要・カード原則不要・推奨)

1. [Supabase](https://supabase.com/)で無料アカウント作成 → 「New Project」でプロジェクトを作成
2. プロジェクトの `Settings > Database` から接続文字列(URI形式、`postgresql://...`)をコピー
3. [Koyeb](https://www.koyeb.com/)で無料アカウント作成 → 「Create Web Service」→ GitHubでこのリポジトリを選択
4. ビルド方法は `Dockerfile` を選択
5. 環境変数(Environment Variables)に以下を設定
   - `DISCORD_TOKEN`
   - `WEBCLASS_BASE_URL`
   - `DATABASE_URL` (Supabaseの接続文字列)
   - `CHECK_INTERVAL_MINUTES` / `DAILY_NOTIFY_TIME` / `TZ` (任意)
6. ポートは `8000` を指定してデプロイ(ヘルスチェック応答用。Botの実体はDiscordゲートウェイで常時接続)

### B. Docker(自分のPCやVPSで常時起動)

```bash
git clone <このリポジトリ>
cd webclass_bot
cp .env.example .env
# .env を編集して DISCORD_TOKEN, WEBCLASS_BASE_URL を設定(DATABASE_URLは空のままでOK、ローカルファイルに保存される)
docker compose up -d --build
```

### C. Oracle Cloud Always Free / 他のVPS

1. このリポジトリをVMにclone
2. 上記Bと同じ手順(`DATABASE_URL`は空のままでローカル永続化、VMのディスクなので再起動しても消えません)

### D. ローカルでPython直接実行

```bash
python -m venv .venv
source .venv/bin/activate  # Windowsは .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env  # 編集する
python run.py
```

常時起動させたい場合は `systemd` や `pm2`、`screen`/`tmux` などを利用してください。

## 3. 初期セットアップ(Bot招待後)

### セッションの作成(自分のPCで一度だけ)

```bash
pip install -r tools/requirements.txt
playwright install chromium
python tools/login_helper.py --base-url https://webclass.kosen-k.go.jp/webclass
```

ブラウザが開くので、普段どおりMicrosoftアカウントでログイン(MFAがあれば承認)してください。
WebClassのコース一覧画面に戻ると自動的に `storage_state.json` が保存されます。

### Discordでの登録

1. Discordサーバーで `/login session_file:storage_state.json` を実行し、ファイルを添付する
   (返信は本人にしか見えません)
2. `/set_channel channel:#通知したいチャンネル` を実行
3. `/check` で動作確認

## 4. 設定項目(.env)

| 変数 | 説明 |
|---|---|
| `DISCORD_TOKEN` | Discord Botのトークン |
| `WEBCLASS_BASE_URL` | 利用しているWebClassのベースURL(例: `https://webclass.kosen-k.go.jp/webclass`) |
| `CHECK_INTERVAL_MINUTES` | 新着課題の自動チェック間隔(分)。10分未満は非推奨 |
| `DAILY_NOTIFY_TIME` | 毎朝の自動通知時刻(`HH:MM`) |
| `TZ` | タイムゾーン |

## 5. その他の注意点

- 利用規約・校内規定でスクレイピングや自動アクセスが禁止されていないか、事前に確認してください。
- セッションが他人に渡ると、その人があなたのWebClassアカウントとしてアクセス可能になります。
  Botサーバー(特にDocker volumeやRailwayの環境)へのアクセス権限は適切に管理してください。

## ディレクトリ構成

```
webclass_bot/
├── bot/
│   ├── main.py            # Discord Bot本体・スラッシュコマンド
│   ├── webclass_client.py # WebClassセッション利用・課題抽出
│   └── storage.py         # 設定・セッションファイルの管理
├── tools/
│   ├── login_helper.py    # 手動ログイン用Playwrightスクリプト(ローカルで実行)
│   └── requirements.txt   # login_helper.py 用の依存(playwright)
├── data/                  # DB・セッションファイルの保存先(.gitignore対象)
├── run.py                 # 起動エントリポイント
├── Dockerfile
├── docker-compose.yml
└── .env.example
```
