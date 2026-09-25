"""主動通知：Email（Gmail SMTP）與 LINE（Messaging API）。沒有設定的管道自動略過。

設定（.env 與 GitHub secrets；步驟見 docs/notify-setup.md）：
  Email：NOTIFY_EMAIL_TO、SMTP_USER、SMTP_PASSWORD（Gmail 應用程式密碼）、SMTP_HOST（預設 smtp.gmail.com）
  LINE ：LINE_CHANNEL_ACCESS_TOKEN、LINE_USER_ID
（LINE Notify 已於 2025-03-31 停止服務，因此改用 LINE 官方帳號的 Messaging API，免費方案每月約 200 則。）
"""
from __future__ import annotations

import logging
import os
import smtplib
import ssl
from email.message import EmailMessage

import requests

log = logging.getLogger(__name__)
LINE_PUSH = "https://api.line.me/v2/bot/message/push"
LINE_LIMIT = 4800            # LINE 單則上限 5,000 字


def _env(k: str, default: str = "") -> str:
    return os.getenv(k, default).strip()


def channels() -> list[str]:
    out = []
    if _env("NOTIFY_EMAIL_TO") and _env("SMTP_USER") and _env("SMTP_PASSWORD"):
        out.append("email")
    if _env("LINE_CHANNEL_ACCESS_TOKEN") and _env("LINE_USER_ID"):
        out.append("line")
    return out


def send_email(subject: str, text: str) -> None:
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, _env("SMTP_USER"), _env("NOTIFY_EMAIL_TO")
    msg.set_content(text)
    host, port = _env("SMTP_HOST", "smtp.gmail.com"), int(_env("SMTP_PORT", "465"))
    with smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=30) as s:
        s.login(_env("SMTP_USER"), _env("SMTP_PASSWORD"))
        s.send_message(msg)


def send_line(text: str) -> None:
    r = requests.post(LINE_PUSH, timeout=30,
                      headers={"Authorization": f"Bearer {_env('LINE_CHANNEL_ACCESS_TOKEN')}"},
                      json={"to": _env("LINE_USER_ID"),
                            "messages": [{"type": "text", "text": text[:LINE_LIMIT]}]})
    if r.status_code != 200:
        raise RuntimeError(f"LINE HTTP {r.status_code}: {r.text[:200]}")


def notify(subject: str, text: str) -> dict[str, str]:
    """送到所有已設定的管道；單一管道失敗不影響其他管道。回傳各管道結果。"""
    result = {}
    for ch in channels():
        try:
            send_email(subject, text) if ch == "email" else send_line(f"{subject}\n\n{text}")
            result[ch] = "ok"
        except Exception as e:           # 通知失敗不應讓每日流程失敗
            log.warning("%s 通知失敗：%s", ch, e)
            result[ch] = f"失敗：{e}"
    if not result:
        log.info("尚未設定任何通知管道（見 docs/notify-setup.md）")
    return result
