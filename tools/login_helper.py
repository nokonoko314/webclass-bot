"""WebClassへ手動ログインしてセッション(Cookie)を保存するヘルパースクリプト。

対象のWebClassはMicrosoft Entra ID (Azure AD) のSAML SSO経由でログインするため、
このBotはID/パスワードを直接保持・自動入力することができません(MFAがあるため尚更)。
そのため「自分のPCのブラウザで一度だけ手動ログインし、そのセッションをファイルに保存して
Botサーバーに渡す」という方式を取ります。

使い方:
    pip install playwright
    playwright install chromium
    python tools/login_helper.py --base-url https://webclass.kosen-k.go.jp/webclass

ブラウザが開くので、普段どおりMicrosoftアカウントでログイン(MFA含む)してください。
WebClassのトップページ(コース一覧)が表示されたら自動的に検知してセッションを保存し、
ブラウザを閉じます。生成された `storage_state.json` を、Botサーバーの
`data/sessions/<このDiscordサーバーのID>.json` として配置するか、
Discord上で `/login` コマンドにこのファイルを添付してアップロードしてください。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="https://webclass.kosen-k.go.jp/webclass")
    parser.add_argument("--out", default="storage_state.json")
    parser.add_argument("--timeout-sec", type=int, default=300, help="手動ログインを待つ最大秒数")
    args = parser.parse_args()

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("playwright がインストールされていません。`pip install playwright` の後 "
              "`playwright install chromium` を実行してください。", file=sys.stderr)
        sys.exit(1)

    login_url = f"{args.base_url.rstrip('/')}/login.php?auth_mode=SAML"

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()
        page.goto(login_url)

        print("ブラウザでログインを完了してください(MFAがあれば承認してください)。")
        print(f"WebClassのコース一覧画面に戻るまで最大 {args.timeout_sec} 秒待機します...")

        try:
            page.wait_for_url(
                lambda url: "webclass.kosen-k.go.jp" in url and "login.php" not in url,
                timeout=args.timeout_sec * 1000,
            )
        except Exception:
            print("タイムアウトしました。ログインが完了しているか確認してから、もう一度実行してください。",
                  file=sys.stderr)
            browser.close()
            sys.exit(1)

        # コース一覧などページが完全に描画されるまで少し待つ
        page.wait_for_load_state("networkidle")

        out_path = Path(args.out)
        context.storage_state(path=str(out_path))
        browser.close()

    print(f"セッションを保存しました: {out_path.resolve()}")
    print("このファイルをBotサーバーの data/sessions/<DiscordサーバーID>.json に配置するか、")
    print("Discordで /login コマンドに添付してアップロードしてください。")
    print("※このファイルはログインセッション(=パスワード相当)です。第三者と共有しないでください。")


if __name__ == "__main__":
    main()
