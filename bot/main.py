from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from datetime import datetime, time as dtime
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

from . import storage
from .webclass_client import Assignment, SessionExpiredError, SessionNotFoundError, WebClassClient

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
log = logging.getLogger("webclass_bot")

DISCORD_TOKEN = os.environ.get("DISCORD_TOKEN", "")
WEBCLASS_BASE_URL = os.environ.get("WEBCLASS_BASE_URL", "https://webclass.kosen-k.go.jp/webclass")
CHECK_INTERVAL_MINUTES = int(os.environ.get("CHECK_INTERVAL_MINUTES", "30"))
DAILY_NOTIFY_TIME = os.environ.get("DAILY_NOTIFY_TIME", "07:30")
HEALTHCHECK_PORT = int(os.environ.get("PORT", "8000"))


class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):  # noqa: D401
        pass


def _start_healthcheck_server():
    """KoyebなどWebサービス前提のホスティング向けに、HTTPヘルスチェックに応答するだけのサーバーを立てる。"""
    server = HTTPServer(("0.0.0.0", HEALTHCHECK_PORT), _HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    log.info("Healthcheck server listening on :%s", HEALTHCHECK_PORT)

intents = discord.Intents.default()
bot = commands.Bot(command_prefix="!webclass-unused!", intents=intents)


def _parse_daily_time(value: str) -> dtime:
    h, m = value.split(":")
    return dtime(hour=int(h), minute=int(m))


async def _fetch_assignments_for_guild(guild_id: int) -> tuple[list[Assignment], Optional[str]]:
    cfg = storage.get_guild_config(guild_id)
    if not cfg.has_session:
        return [], (
            "WebClassのセッションが未登録です。`tools/login_helper.py` で手動ログインして"
            "生成した `storage_state.json` を `/login` コマンドに添付してアップロードしてください。"
        )

    try:
        client = WebClassClient(WEBCLASS_BASE_URL, cfg.session_data)
        assignments = await asyncio.to_thread(client.fetch_assignments)
    except (SessionNotFoundError, SessionExpiredError) as e:
        return [], str(e)
    except Exception as e:  # noqa: BLE001
        log.exception("Failed to fetch assignments for guild %s", guild_id)
        return [], f"課題情報の取得中にエラーが発生しました: {e}"
    return assignments, None


def _format_assignment_line(a: Assignment) -> str:
    due = a.due_at.strftime("%Y/%m/%d %H:%M") if a.due_at else "期限不明"
    line = f"・**{a.title}** ({a.course_name}) — 締切: {due} [{a.status}]"
    if a.url:
        line += f"\n  {a.url}"
    return line


@bot.event
async def on_ready():
    log.info("Logged in as %s (id=%s)", bot.user, bot.user.id if bot.user else "?")
    try:
        synced = await bot.tree.sync()
        log.info("Synced %d application commands", len(synced))
    except Exception:
        log.exception("Failed to sync application commands")
    if not daily_notify_loop.is_running():
        daily_notify_loop.start()
    if not periodic_check_loop.is_running():
        periodic_check_loop.start()


@bot.tree.command(
    name="login",
    description="WebClassのセッションファイル(storage_state.json)を登録します",
)
@app_commands.describe(session_file="tools/login_helper.py で生成した storage_state.json")
async def login_cmd(interaction: discord.Interaction, session_file: discord.Attachment):
    await interaction.response.defer(ephemeral=True, thinking=True)
    if interaction.guild_id is None:
        await interaction.followup.send("このコマンドはサーバー内で実行してください。", ephemeral=True)
        return

    if not session_file.filename.endswith(".json"):
        await interaction.followup.send("JSONファイル(storage_state.json)を添付してください。", ephemeral=True)
        return

    content = await session_file.read()
    try:
        session_data = json.loads(content.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        await interaction.followup.send("JSONとして読み込めませんでした。正しいファイルか確認してください。", ephemeral=True)
        return

    try:
        client = WebClassClient(WEBCLASS_BASE_URL, session_data)
        await asyncio.to_thread(client.fetch_assignments)
    except (SessionNotFoundError, SessionExpiredError) as e:
        await interaction.followup.send(f"セッションの検証に失敗しました: {e}", ephemeral=True)
        return
    except Exception as e:  # noqa: BLE001
        log.exception("login_cmd validation failed")
        await interaction.followup.send(f"セッションの検証中にエラーが発生しました: {e}", ephemeral=True)
        return

    storage.save_session_data(interaction.guild_id, session_data)
    await interaction.followup.send(
        "セッションを登録し、有効であることを確認しました。\n"
        "通知先チャンネルを `/set_channel` で設定してください。",
        ephemeral=True,
    )


@bot.tree.command(name="logout", description="登録されているWebClassセッションを削除します")
async def logout_cmd(interaction: discord.Interaction):
    if interaction.guild_id is None:
        await interaction.response.send_message("このコマンドはサーバー内で実行してください。", ephemeral=True)
        return
    storage.clear_session_file(interaction.guild_id)
    await interaction.response.send_message("セッション情報を削除しました。", ephemeral=True)


@bot.tree.command(name="session_status", description="WebClassセッションが有効か確認します")
async def session_status_cmd(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True, thinking=True)
    if interaction.guild_id is None:
        await interaction.followup.send("このコマンドはサーバー内で実行してください。", ephemeral=True)
        return
    _, error = await _fetch_assignments_for_guild(interaction.guild_id)
    if error:
        await interaction.followup.send(f"問題があります: {error}", ephemeral=True)
    else:
        await interaction.followup.send("セッションは有効です。", ephemeral=True)


@bot.tree.command(name="set_channel", description="課題通知を送るチャンネルを設定します")
async def set_channel_cmd(interaction: discord.Interaction, channel: discord.TextChannel):
    if interaction.guild_id is None:
        await interaction.response.send_message("このコマンドはサーバー内で実行してください。", ephemeral=True)
        return
    storage.set_notify_channel(interaction.guild_id, channel.id)
    await interaction.response.send_message(f"通知先チャンネルを {channel.mention} に設定しました。", ephemeral=True)


@bot.tree.command(name="assignments", description="現在の課題一覧を表示します")
async def assignments_cmd(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    if interaction.guild_id is None:
        await interaction.followup.send("このコマンドはサーバー内で実行してください。")
        return
    assignments, error = await _fetch_assignments_for_guild(interaction.guild_id)
    if error:
        await interaction.followup.send(error)
        return
    pending = [a for a in assignments if a.status == "受付中"]
    if not pending:
        await interaction.followup.send("現在、受付中の課題は見つかりませんでした。")
        return
    pending.sort(key=lambda a: a.due_at or datetime.max)
    lines = [_format_assignment_line(a) for a in pending[:20]]
    await interaction.followup.send(
        "**受付中の課題一覧**(提出済みかどうかは判定できません。各自WebClassのマイレポートで確認してください)\n"
        + "\n".join(lines)
    )


@bot.tree.command(name="today", description="今日が締切の提出物を表示します")
async def today_cmd(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    if interaction.guild_id is None:
        await interaction.followup.send("このコマンドはサーバー内で実行してください。")
        return
    assignments, error = await _fetch_assignments_for_guild(interaction.guild_id)
    if error:
        await interaction.followup.send(error)
        return
    today = datetime.now().date()
    todays = [a for a in assignments if a.due_at and a.due_at.date() == today and a.status == "受付中"]
    if not todays:
        await interaction.followup.send("本日が締切の提出物はありません。")
        return
    todays.sort(key=lambda a: a.due_at)
    lines = [_format_assignment_line(a) for a in todays]
    await interaction.followup.send("**本日が締切の提出物**\n" + "\n".join(lines))


@bot.tree.command(name="check", description="新着課題を今すぐチェックして通知します")
async def check_cmd(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    if interaction.guild_id is None:
        await interaction.followup.send("このコマンドはサーバー内で実行してください。")
        return
    count = await _check_and_notify_guild(interaction.guild_id, force_reply_interaction=interaction)
    if count == 0:
        await interaction.followup.send("新着の課題はありませんでした。")


async def _check_and_notify_guild(guild_id: int, force_reply_interaction: discord.Interaction | None = None) -> int:
    cfg = storage.get_guild_config(guild_id)
    if not cfg.has_session:
        return 0
    assignments, error = await _fetch_assignments_for_guild(guild_id)
    if error:
        log.warning("guild %s: %s", guild_id, error)
        return 0

    channel = None
    if cfg.notify_channel_id:
        channel = bot.get_channel(cfg.notify_channel_id)

    new_count = 0
    new_lines = []
    for a in assignments:
        if a.status != "受付中":
            continue
        if storage.is_assignment_notified(guild_id, a.key):
            continue
        storage.mark_assignment_notified(guild_id, a.key)
        new_lines.append(_format_assignment_line(a))
        new_count += 1

    if new_lines:
        message = "**新しい課題が見つかりました**\n" + "\n".join(new_lines)
        if channel is not None:
            await channel.send(message)
        elif force_reply_interaction is not None:
            await force_reply_interaction.followup.send(message)

    return new_count


@tasks.loop(minutes=CHECK_INTERVAL_MINUTES)
async def periodic_check_loop():
    for guild_id in storage.all_guild_ids_with_session():
        try:
            await _check_and_notify_guild(guild_id)
        except Exception:
            log.exception("periodic check failed for guild %s", guild_id)


@tasks.loop(time=_parse_daily_time(DAILY_NOTIFY_TIME))
async def daily_notify_loop():
    today = datetime.now().date()
    for guild_id in storage.all_guild_ids_with_session():
        cfg = storage.get_guild_config(guild_id)
        if not cfg.daily_notify_enabled or not cfg.notify_channel_id:
            continue
        channel = bot.get_channel(cfg.notify_channel_id)
        if channel is None:
            continue
        assignments, error = await _fetch_assignments_for_guild(guild_id)
        if error:
            log.warning("daily notify guild %s: %s", guild_id, error)
            if "セッション" in error:
                await channel.send(f"WebClassセッション切れです。再ログインしてください: {error}")
            continue
        todays = [a for a in assignments if a.due_at and a.due_at.date() == today and a.status == "受付中"]
        if not todays:
            await channel.send("おはようございます。本日が締切の提出物はありません。")
            continue
        todays.sort(key=lambda a: a.due_at)
        lines = [_format_assignment_line(a) for a in todays]
        await channel.send("おはようございます。**本日が締切の提出物**\n" + "\n".join(lines))


def main():
    if not DISCORD_TOKEN:
        raise SystemExit("DISCORD_TOKEN が設定されていません。.env を確認してください。")
    _start_healthcheck_server()
    bot.run(DISCORD_TOKEN)


if __name__ == "__main__":
    main()
