"""Safe, idempotent responder for inbound Divar chats.

The adapter deliberately shares the authenticated Chromium profile used by the
other collectors, but always works in a fresh automation tab.  It never sends
a message unless a narrow delivery gate has been deliberately enabled.
"""
from __future__ import annotations

import logging
import os
import uuid
from dataclasses import dataclass
from datetime import datetime

from playwright.sync_api import sync_playwright
from sqlalchemy import text


log = logging.getLogger(__name__)

DEFAULT_REPLY = """سلام و درود
این پیام به صورت خودکار از طرف agent هوش مصنوعی ارسال شده
در صورت مطالعه شرایط شرکت و تمایل برای همکاری با شماره ی زیر تماس بگیرید
شماره تماس شرکت
با تشکر"""
# Real company name/phone number must come from DIVAR_CHAT_REPLY_TEXT in .env,
# never hardcoded here (this file is committed to the repo).


@dataclass(frozen=True)
class DivarChatSettings:
    enabled: bool
    send_enabled: bool
    auto_reply_enabled: bool
    auto_reply_after: str
    test_conversation_id: str
    cdp_url: str
    chat_url: str
    reply_text: str

    @classmethod
    def from_env(cls) -> "DivarChatSettings":
        get = os.environ.get
        return cls(
            enabled=get("DIVAR_CHAT_ENABLED", "false").lower() == "true",
            send_enabled=get("DIVAR_CHAT_SEND_ENABLED", "false").lower() == "true",
            auto_reply_enabled=get("DIVAR_CHAT_AUTO_REPLY_ENABLED", "false").lower() == "true",
            auto_reply_after=get("DIVAR_CHAT_AUTO_REPLY_AFTER", "").strip(),
            test_conversation_id=get("DIVAR_CHAT_TEST_CONVERSATION_ID", "").strip(),
            cdp_url=get("BROWSER_CDP_URL", "http://127.0.0.1:9222"),
            chat_url=get("DIVAR_CHAT_URL", "https://divar.ir/chat/").strip(),
            reply_text=get("DIVAR_CHAT_REPLY_TEXT", DEFAULT_REPLY).replace("\\n", "\n").strip(),
        )


def _schema(session) -> None:
    session.execute(text("""CREATE TABLE IF NOT EXISTS divar_chat_conversations (
      conversation_id TEXT PRIMARY KEY,
      chat_url TEXT NOT NULL,
      state TEXT NOT NULL CHECK (state IN ('baseline','pending','reserved','completed','manual_review')),
      first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
      last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
      replied_at TIMESTAMPTZ,
      failure_code TEXT
    )"""))
    # Read by the panel app only; which company's container owns this chat.
    session.execute(text("ALTER TABLE divar_chat_conversations ADD COLUMN IF NOT EXISTS company TEXT"))
    session.execute(text("""CREATE TABLE IF NOT EXISTS divar_chat_adapter_state (
      state_key TEXT PRIMARY KEY, state_value TEXT NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )"""))
    session.commit()


def _baseline_completed(session) -> bool:
    return session.execute(
        text("SELECT 1 FROM divar_chat_adapter_state WHERE state_key='baseline_completed'")
    ).scalar() is not None


def _conversation_ids(page) -> list[tuple[str, str]]:
    """Return only UUID-backed conversation routes, excluding /chat/postchi."""
    routes = page.locator("a[href^='/chat/']").evaluate_all(
        "(links) => links.map(link => link.getAttribute('href'))"
    )
    found: list[tuple[str, str]] = []
    for route in routes:
        if not isinstance(route, str):
            continue
        candidate = route.removeprefix("/chat/").split("/", 1)[0]
        try:
            conversation_id = str(uuid.UUID(candidate))
        except ValueError:
            continue
        found.append((conversation_id, "https://divar.ir/chat/" + conversation_id))
    return found


def _record_conversations(session, conversations: list[tuple[str, str]], baseline: bool, company: str) -> int:
    state = "baseline" if baseline else "pending"
    for conversation_id, chat_url in conversations:
        session.execute(text("""INSERT INTO divar_chat_conversations (conversation_id, chat_url, state, company)
          VALUES (:id, :url, :state, :company)
          ON CONFLICT (conversation_id) DO UPDATE SET chat_url=EXCLUDED.chat_url, company=EXCLUDED.company, last_seen_at=now()"""),
          {"id": conversation_id, "url": chat_url, "state": state, "company": company})
    session.commit()
    return len(conversations)


def _reserve(session, conversation_id: str) -> bool:
    return session.execute(text("""UPDATE divar_chat_conversations SET state='reserved', failure_code=NULL
      WHERE conversation_id=:id AND state='pending' RETURNING conversation_id"""),
      {"id": conversation_id}).scalar() is not None


def _complete(session, conversation_id: str) -> None:
    session.execute(text("""UPDATE divar_chat_conversations
      SET state='completed', replied_at=now(), failure_code=NULL WHERE conversation_id=:id"""),
      {"id": conversation_id})
    session.commit()


def _manual_review(session, conversation_id: str, code: str) -> None:
    session.execute(text("""UPDATE divar_chat_conversations
      SET state='manual_review', failure_code=:code WHERE conversation_id=:id"""),
      {"id": conversation_id, "code": code[:200]})
    session.commit()


def _delivery_allowed(settings: DivarChatSettings, conversation_id: str, first_seen_at: datetime) -> bool:
    if not settings.send_enabled:
        return False
    if settings.test_conversation_id:
        return conversation_id == settings.test_conversation_id
    if not (settings.auto_reply_enabled and settings.auto_reply_after):
        return False
    try:
        cutoff = datetime.fromisoformat(settings.auto_reply_after.replace("Z", "+00:00"))
    except ValueError:
        log.warning("divar_chat_auto_reply_paused_invalid_cutoff")
        return False
    return first_seen_at >= cutoff


def _send_reply(context, conversation_id: str, settings: DivarChatSettings) -> None:
    page = context.new_page()
    try:
        page.goto(settings.chat_url.rstrip("/") + "/" + conversation_id, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(1500)
        input_box = page.locator("#chat-input")
        if not input_box.count():
            raise RuntimeError("chat_input_missing_or_manual_login_required")
        input_box.fill(settings.reply_text)
        # Divar documents Enter as the send action in the input's aria-description.
        input_box.press("Enter")
        page.wait_for_timeout(1200)
        if input_box.input_value().strip():
            raise RuntimeError("message_send_not_confirmed")
    finally:
        page.close()


def _dispatch(context, session_factory, settings: DivarChatSettings) -> None:
    if not settings.send_enabled:
        return
    if not settings.test_conversation_id and not (settings.auto_reply_enabled and settings.auto_reply_after):
        log.warning("divar_chat_auto_reply_paused_missing_gate")
        return
    with session_factory() as session:
        rows = session.execute(text("""SELECT conversation_id, first_seen_at
          FROM divar_chat_conversations WHERE state='pending' ORDER BY first_seen_at""")).mappings().all()
        for row in rows:
            conversation_id = row["conversation_id"]
            if not _delivery_allowed(settings, conversation_id, row["first_seen_at"]):
                continue
            if not _reserve(session, conversation_id):
                continue
            session.commit()
            try:
                _send_reply(context, conversation_id, settings)
                _complete(session, conversation_id)
                log.info("divar_chat_reply_completed conversation=%s", conversation_id)
            except Exception as exc:
                _manual_review(session, conversation_id, type(exc).__name__)
                log.warning("divar_chat_reply_manual_review conversation=%s error=%s", conversation_id, type(exc).__name__)


def run_once(session_factory) -> int:
    """Discover Divar chats; first successful run makes the existing list a baseline."""
    settings = DivarChatSettings.from_env()
    if not settings.enabled:
        return 0
    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(settings.cdp_url)
        context = browser.contexts[0]
        page = context.new_page()
        try:
            page.goto(settings.chat_url, wait_until="domcontentloaded", timeout=60000)
            # Divar renders the conversation list after its initial SPA shell.
            # Ignore /chat/postchi: it appears before the actual UUID-backed
            # conversations, so waiting for any /chat route is too early.
            try:
                page.wait_for_function("""() => Array.from(document.querySelectorAll("a[href^='/chat/']"))
                  .some(link => /^\\/chat\\/[0-9a-f]{8}-[0-9a-f-]{27,}$/i.test(link.getAttribute('href') || ''))""",
                  timeout=10000)
            except Exception:
                pass
            conversations = _conversation_ids(page)
            if not conversations:
                log.warning("divar_chat_paused_manual_login_required_or_no_conversations")
                return 0
            company = os.environ.get("COMPANY_SLUG", "main").strip() or "main"
            with session_factory() as session:
                _schema(session)
                baseline = not _baseline_completed(session)
                count = _record_conversations(session, conversations, baseline, company)
                if baseline:
                    session.execute(text("""INSERT INTO divar_chat_adapter_state (state_key, state_value)
                      VALUES ('baseline_completed', now()::text)
                      ON CONFLICT (state_key) DO NOTHING"""))
                    session.commit()
                    log.info("divar_chat_baseline_completed conversations=%s", count)
                    return count
            log.info("divar_chat_collected conversations=%s", count)
            _dispatch(context, session_factory, settings)
            return count
        finally:
            page.close()
