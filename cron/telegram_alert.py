"""
telegram_alert.py — Fire-and-forget Telegram notifications for NopeRi.

Uses the raw Bot API over requests (no extra library needed).
Activated only when both TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are set in .env,
AND config.json has  telegram.enabled = true.

Silence individual alert types in config.json under telegram.alerts.
"""
from __future__ import annotations

import os
import logging
import time
import threading
from datetime import datetime

import requests

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _bot_token() -> str:
    return os.getenv("TELEGRAM_BOT_TOKEN", "")

def _chat_id() -> str:
    return os.getenv("TELEGRAM_CHAT_ID", "")

def _is_ready() -> bool:
    return bool(_bot_token() and _chat_id())


def send(text: str) -> bool:
    """
    Send a Markdown message to the configured Telegram chat.
    Returns True on success, False on any failure (never raises).
    """
    if not _is_ready():
        return False
    try:
        res = requests.post(
            f"https://api.telegram.org/bot{_bot_token()}/sendMessage",
            json={
                "chat_id":    _chat_id(),
                "text":       text,
                "parse_mode": "Markdown",
            },
            timeout=10,
        )
        if not res.ok:
            logger.debug("Telegram send failed: %s %s", res.status_code, res.text[:100])
        return res.ok
    except Exception as exc:
        logger.debug("Telegram send error: %s", exc)
        return False


# ---------------------------------------------------------------------------
# Typed alert helpers  — import and call these from your code
# ---------------------------------------------------------------------------

def alert_run_started(mode: str = "manual") -> bool:
    ts = datetime.now().strftime("%d %b %Y  %H:%M")
    return send(f"🚀 *NopeRi started* `[{mode}]`\n_{ts}_")


def alert_apply(job_title: str, company: str, score: int | None, job_id: str) -> bool:
    score_str = f"{score}/100" if score is not None else "?"
    return send(
        f"✅ *Applied*\n"
        f"*{job_title}*\n"
        f"_{company}_\n"
        f"Score: `{score_str}`  |  ID: `{job_id}`"
    )


def alert_failed(job_title: str, company: str, error: str) -> bool:
    return send(
        f"❌ *Apply failed*\n"
        f"*{job_title}*  _{company}_\n"
        f"`{str(error)[:200]}`"
    )


def alert_questionnaire(job_title: str, company: str) -> bool:
    return send(
        f"📝 *Questionnaire handled*\n"
        f"*{job_title}*  _{company}_"
    )


def alert_run_summary(
    total_found:  int,
    applied:      int,
    skipped_ext:  int,
    skipped_dup:  int,
    failed:       int,
) -> bool:
    ts = datetime.now().strftime("%d %b  %H:%M")
    return send(
        f"📊 *Run Summary*  _{ts}_\n"
        f"Found `{total_found}` jobs\n"
        f"✅ Applied: `{applied}`\n"
        f"⏭ Skipped ext: `{skipped_ext}`  |  dup: `{skipped_dup}`\n"
        f"❌ Failed: `{failed}`"
    )


def alert_profile_updated(headline: str = "") -> bool:
    ts   = datetime.now().strftime("%d %b  %H:%M")
    body = f"\n_{headline}_" if headline else ""
    return send(f"👤 *Profile updated*  _{ts}_{body}")


def alert_error(message: str) -> bool:
    return send(f"🚨 *NopeRi error*\n`{str(message)[:300]}`")


def alert_scheduler_started(job_names: list[str]) -> bool:
    jobs_str = "\n".join(f"  • {n}" for n in job_names)
    return send(f"🕐 *Scheduler running*\n{jobs_str}")


def alert_scheduler_stopped() -> bool:
    return send("⏹ *Scheduler stopped*")


# ---------------------------------------------------------------------------
# Inbound Telegram command listener
# ---------------------------------------------------------------------------

def _listen_for_commands(sched=None) -> None:
    """Long-polling loop for incoming Telegram bot commands from the authorized user."""
    if not _is_ready():
        return
    token = _bot_token()
    auth_chat = str(_chat_id()).strip()
    offset = 0
    logger.info("Telegram command listener started (chat_id: %s)", auth_chat)

    while True:
        try:
            res = requests.get(
                f"https://api.telegram.org/bot{token}/getUpdates",
                params={"offset": offset, "timeout": 20},
                timeout=30,
            )
            if not res.ok:
                time.sleep(5)
                continue

            updates = res.json().get("result", [])
            for upd in updates:
                offset = max(offset, upd.get("update_id", 0) + 1)
                msg = upd.get("message") or {}
                chat_id = str(msg.get("chat", {}).get("id", "")).strip()
                text = (msg.get("text") or "").strip().lower()

                # Guard: strictly accept commands only from the authorized user
                if chat_id != auth_chat or not text.startswith("/"):
                    continue

                cmd = text.split()[0].split("@")[0]

                if cmd == "/apply":
                    send("🚀 *Starting apply agent in background...*")
                    from apply_agent import run_agent
                    from src.utils.config_manager import ConfigManager
                    from src.utils.dbhandler import AppliedJobsDB
                    threading.Thread(
                        target=lambda: run_agent(ConfigManager(), AppliedJobsDB()),
                        daemon=True,
                    ).start()

                elif cmd in ("/bump", "/profile"):
                    send("🔄 *Starting profile & CV update in background...*")
                    from cron.profile_updater import run_profile_update
                    threading.Thread(target=run_profile_update, daemon=True).start()

                elif cmd == "/status":
                    from src.utils.dbhandler import AppliedJobsDB
                    db = AppliedJobsDB()
                    total = db.total()
                    recent = db.list_applied(3)
                    recent_str = (
                        "\n".join(
                            f"• *{r['title']}* at _{r['company']}_ (`{r['ai_score']}/100`)"
                            for r in recent
                        )
                        if recent else "None"
                    )
                    send(f"📊 *NopeRi Status*\nTotal Applied: `{total}`\n\n*Recent:*\n{recent_str}")

                elif cmd == "/reload":
                    from src.utils.config_manager import ConfigManager
                    cfg = ConfigManager()
                    labels = []
                    if sched is not None:
                        from cron.scheduler import sync_scheduler_jobs
                        labels = sync_scheduler_jobs(sched, cfg.config)
                    send(f"⚡ *Config reloaded!*\nSchedules: {', '.join(labels) or 'Unchanged'}")

                elif cmd in ("/help", "/start"):
                    send(
                        "🤖 *NopeRi Telegram Bot Commands:*\n\n"
                        "• `/apply` — Run job search & auto-apply now\n"
                        "• `/bump` — Update resume headline & upload fresh CV\n"
                        "• `/status` — View total applications & recent jobs\n"
                        "• `/reload` — Reload config.json & schedules on the fly\n"
                        "• `/help` — Show this command menu"
                    )
        except Exception as exc:
            logger.debug("Telegram command polling error: %s", exc)
            time.sleep(5)


def start_telegram_command_listener(sched=None) -> None:
    """Start the inbound command poller in a background daemon thread."""
    if _is_ready():
        t = threading.Thread(target=_listen_for_commands, kwargs={"sched": sched}, daemon=True)
        t.start()
