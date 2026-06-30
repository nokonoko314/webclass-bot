"""WebClassのセッションを使って課題(レポート)一覧を取得するクライアント。

対象のWebClassはMicrosoft Entra ID (SAML SSO, MFAあり) でログインするため、
ID/パスワードの自動入力ではログインできない。そのため `tools/login_helper.py` で
事前に手動ログインして保存した `storage_state.json` (Playwright形式のCookie情報)を
読み込み、それを使ってWebClassのページをHTTPで直接取得する。

抽出対象は各コースの教材一覧ページにある「レポート」種別の教材で、
「利用可能期間 YYYY/MM/DD HH:MM - YYYY/MM/DD HH:MM」という表記から締切を判定する。
提出済みかどうかは教材一覧だけからは判定できないため、現状は
「期間内かどうか」のみをステータスとして扱う(README記載の既知の制限)。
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


def load_cookies_from_storage_state(path: Path, domain_substring: str) -> dict[str, str]:
    if not path.exists():
        raise SessionNotFoundError(f"セッションファイルが見つかりません: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    cookies = {}
    for c in data.get("cookies", []):
        if domain_substring in c.get("domain", ""):
            cookies[c["name"]] = c["value"]
    if not cookies:
        raise SessionNotFoundError(
            f"セッションファイルに {domain_substring} 向けのCookieが含まれていません。"
        )
    return cookies


class WebClassClient:
    def __init__(self, base_url: str, session_file: Path, timeout: int = 20):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        domain = self.base_url.split("//", 1)[-1].split("/", 1)[0]
        cookies = load_cookies_from_storage_state(session_file, domain)

        self.session = requests.Session()
        self.session.headers.update(
            {"User-Agent": "Mozilla/5.0 (compatible; WebClassDiscordBot/1.0)"}
        )
        for name, value in cookies.items():
            self.session.cookies.set(name, value, domain=domain)

    def _get(self, url: str) -> str:
        resp = self.session.get(url, timeout=self.timeout, allow_redirects=True)
        resp.raise_for_status()
        if "login.php" in resp.url or "id=\"username\"" in resp.text:
            raise SessionExpiredError(
                "WebClassのセッションが切れています。tools/login_helper.py で再ログインし、"
                "セッションファイルを更新してください。"
            )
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

        # 「利用可能期間 ... - ...」というテキストを含む要素ごとに、
        # 直前にあるリンク(教材タイトル)を対応するタイトルとして扱う。
        for el in soup.find_all(string=PERIOD_PATTERN):
            m = PERIOD_PATTERN.search(el)
            if not m:
                continue
            g = [int(x) for x in m.groups()]
            opens_at = datetime(g[0], g[1], g[2], g[3], g[4])
            due_at = datetime(g[5], g[6], g[7], g[8], g[9])

            container = el.parent
            title = None
            link_url = None
            node = container
            for _ in range(6):
                if node is None:
                    break
                link = node.find_previous("a") if hasattr(node, "find_previous") else None
                if link and link.get_text(strip=True):
                    title = link.get_text(strip=True)
                    href = link.get("href")
                    if href:
                        link_url = urljoin(course_url, href)
                    break
                node = node.parent
            if not title:
                continue
            if "レポート" not in (container.get_text(" ", strip=True) if container else "") and \
               "レポート" not in (title or ""):
                # レポート系教材以外(資料・SCORM等)は提出物ではないため除外
                continue

            if now < opens_at:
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
                    url=link_url or course_url,
                )
            )
        return results
