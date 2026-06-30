"""WebClassのセッションを使って課題(レポート)一覧を取得するクライアント。

対象のWebClassはMicrosoft Entra ID (SAML SSO, MFAあり) でログインするため、
ID/パスワードの自動入力ではログインできない。そのため `tools/login_helper.py` で
事前に手動ログインして保存した `storage_state.json` (Playwright形式のCookie情報)を
読み込み、それを使ってWebClassのページをHTTPで直接取得する。

抽出対象は各コースの教材一覧ページにある「レポート」種別の教材
(`<section data-contents-id=... data-contents-name=... data-end-date=...>`)で、
`data-end-date` (UNIXエポック秒) を締切として使う。`data-exec-count` は
提出回数ではなく単なる閲覧回数(「利用回数」)であることを実機で確認済みのため、
提出済みかどうかの判定には使用していない。
提出済みかどうかは教材一覧だけからは判定できないため、現状は
「期間内かどうか」のみをステータスとして扱う(README記載の既知の制限)。

コースのトップページURLは `/course.php/<id>/login?acs_=...` を返してくる場合があり、
これは中身が `window.location.href = "..."` だけのJSリダイレクトページなので、
`_get` 側でこれを検知して実際のURLへ追従する。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin

PERIOD_PATTERN = re.compile(
    r"利用可能期間\s*"
    r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})\s+(\d{1,2}):(\d{1,2})"
    r"\s*-\s*"
    r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})\s+(\d{1,2}):(\d{1,2})"
)

JS_REDIRECT_PATTERN = re.compile(r'window\.location\.href\s*=\s*"([^"]+)"')


class SessionNotFoundError(Exception):
    pass


class SessionExpiredError(Exception):
    pass


@dataclass
class Assignment:
    course_name: str
    title: str
    opens_at: Optional[datetime]
    due_at: Optional[datetime]
    status: str  # "受付中" / "期限切れ" / "未公開" / "不明"
    url: Optional[str]

    @property
    def key(self) -> str:
        return f"{self.course_name}::{self.title}::{self.due_at}"


def load_cookies_from_storage_state_data(data: dict, domain_substring: str) -> dict[str, str]:
    cookies = {}
    for c in data.get("cookies", []):
        if domain_substring in c.get("domain", ""):
            cookies[c["name"]] = c["value"]
    if not cookies:
        raise SessionNotFoundError(
            f"セッションデータに {domain_substring} 向けのCookieが含まれていません。"
        )
    return cookies


def load_cookies_from_storage_state(path: Path, domain_substring: str) -> dict[str, str]:
    if not path.exists():
        raise SessionNotFoundError(f"セッションファイルが見つかりません: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    return load_cookies_from_storage_state_data(data, domain_substring)


class WebClassClient:
    def __init__(self, base_url: str, session_data: dict, timeout: int = 20):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        domain = self.base_url.split("//", 1)[-1].split("/", 1)[0]
        cookies = load_cookies_from_storage_state_data(session_data, domain)

        self.session = requests.Session()
        self.session.headers.update(
            {"User-Agent": "Mozilla/5.0 (compatible; WebClassDiscordBot/1.0)"}
        )
        for name, value in cookies.items():
            self.session.cookies.set(name, value, domain=domain)

    def _get(self, url: str, _redirect_depth: int = 0) -> str:
        resp = self.session.get(url, timeout=self.timeout, allow_redirects=True)
        resp.raise_for_status()
        if "login.php" in resp.url or "id=\"username\"" in resp.text:
            raise SessionExpiredError(
                "WebClassのセッションが切れています。tools/login_helper.py で再ログインし、"
                "セッションファイルを更新してください。"
            )
        # 一部のページは中身が window.location.href = "..." だけのJSリダイレクト
        if len(resp.text) < 500:
            m = JS_REDIRECT_PATTERN.search(resp.text)
            if m and _redirect_depth < 5:
                next_url = urljoin(resp.url, m.group(1))
                return self._get(next_url, _redirect_depth + 1)
        return resp.text

    def fetch_course_links(self) -> list[tuple[str, str]]:
        """(コース名, コースURL) のリストを返す。"""
        html = self._get(f"{self.base_url}/")
        soup = BeautifulSoup(html, "html.parser")
        courses: list[tuple[str, str]] = []
        seen_urls = set()
        for a in soup.find_all("a"):
            href = a.get("href", "")
            text = a.get_text(strip=True).lstrip("»").strip()
            if not href or not text:
                continue
            if "course_id" not in href and "/course/" not in href and "course.php" not in href:
                continue
            url = urljoin(self.base_url + "/", href)
            if url in seen_urls:
                continue
            seen_urls.add(url)
            courses.append((text, url))
        return courses

    def fetch_assignments(self) -> list[Assignment]:
        assignments: list[Assignment] = []
        for course_name, course_url in self.fetch_course_links():
            try:
                html = self._get(course_url)
            except SessionExpiredError:
                raise
            except requests.RequestException:
                continue
            assignments.extend(self._extract_assignments_from_course_html(html, course_name, course_url))

        seen = set()
        unique: list[Assignment] = []
        for a in assignments:
            if a.key in seen:
                continue
            seen.add(a.key)
            unique.append(a)
        return unique

    @classmethod
    def _extract_assignments_from_course_html(
        cls, html: str, course_name: str, course_url: str
    ) -> list[Assignment]:
        soup = BeautifulSoup(html, "html.parser")
        results: list[Assignment] = []
        now = datetime.now()

        for section in soup.find_all("section", attrs={"data-contents-id": True}):
            category_el = section.find(class_="cl-contentsList_categoryLabel")
            category = category_el.get_text(strip=True) if category_el else ""
            if category != "レポート":
                continue

            title = section.get("data-contents-name", "").strip()
            if not title:
                name_el = section.find(class_="cm-contentsList_contentName")
                title = name_el.get_text(strip=True) if name_el else ""
            if not title:
                continue

            end_date_raw = section.get("data-end-date", "0")
            due_at = None
            if end_date_raw and end_date_raw != "0":
                try:
                    due_at = datetime.fromtimestamp(int(end_date_raw))
                except (ValueError, OSError):
                    due_at = None

            opens_at = None
            period_text = section.get_text(" ", strip=True)
            m = PERIOD_PATTERN.search(period_text)
            if m:
                g = [int(x) for x in m.groups()]
                opens_at = datetime(g[0], g[1], g[2], g[3], g[4])
                if due_at is None:
                    due_at = datetime(g[5], g[6], g[7], g[8], g[9])

            detail_link = None
            for a in section.find_all("a"):
                if a.get_text(strip=True) == "詳細" and a.get("href"):
                    detail_link = urljoin(course_url, a["href"])
                    break

            if due_at is None:
                status = "不明"
            elif opens_at and now < opens_at:
                status = "未公開"
            elif now <= due_at:
                status = "受付中"
            else:
                status = "期限切れ"

            results.append(
                Assignment(
                    course_name=course_name,
                    title=title,
                    opens_at=opens_at,
                    due_at=due_at,
                    status=status,
                    url=detail_link or course_url,
                )
            )
        return results
