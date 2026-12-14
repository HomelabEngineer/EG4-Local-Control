"""Alert delivery: webhooks, SMTP e-mail and Gotify."""

from __future__ import annotations

import asyncio
import json
import logging
import smtplib
import ssl
import time
from email.message import EmailMessage

import aiohttp

from .config import NotifyChannel

_LOGGER = logging.getLogger("eg4local.notify")
LEVELS = {"info": 0, "warning": 1, "critical": 2}


class SafeDict(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def render(template: str, values: dict) -> str:
    try:
        return template.format_map(SafeDict({k: ("" if v is None else v) for k, v in values.items()}))
    except Exception:  # noqa: BLE001
        return template


class Notifier:
    def __init__(self) -> None:
        self.channels: list[NotifyChannel] = []
        self.history: list[dict] = []

    def configure(self, channels: list[NotifyChannel]) -> None:
        self.channels = channels

    async def send(self, title: str, message: str, level: str = "info",
                   channel_ids: list[str] | None = None, extra: dict | None = None) -> dict:
        targets = [c for c in self.channels if c.enabled and (not channel_ids or c.id in channel_ids)
                   and LEVELS[level] >= LEVELS[c.min_level]]
        results = {}
        for c in targets:
            try:
                await asyncio.wait_for(self._send_one(c, title, message, level, extra or {}), 30)
                results[c.name or c.id] = "ok"
            except Exception as err:  # noqa: BLE001
                results[c.name or c.id] = f"error: {err}"
                _LOGGER.warning("Notification via %s failed: %s", c.name or c.type, err)
        self.history.append({"ts": time.time(), "title": title, "message": message, "level": level, "results": results})
        self.history = self.history[-200:]
        _LOGGER.info("Alert [%s] %s — %s", level, title, message)
        return results

    async def _send_one(self, c: NotifyChannel, title: str, message: str, level: str, extra: dict) -> None:
        if c.type == "webhook":
            payload = {"title": title, "message": message, "level": level, "ts": int(time.time()), **extra}
            if c.body_template:
                vals = {"title": title, "message": message, "level": level,
                        **{k: v for k, v in extra.items() if not isinstance(v, dict)}}
                # values are JSON-escaped so templates like {"text":"{message}"} stay valid
                body = render(c.body_template, {k: json.dumps(v)[1:-1] if isinstance(v, str) else v for k, v in vals.items()})
                data, ctype = body.encode(), "application/json" if body.strip().startswith(("{", "[")) else "text/plain"
            else:
                data, ctype = json.dumps(payload).encode(), "application/json"
            headers = {"Content-Type": ctype, **c.headers}
            async with aiohttp.ClientSession() as s, s.request(c.method or "POST", c.url, data=data, headers=headers,
                                                                timeout=aiohttp.ClientTimeout(total=20)) as r:
                if r.status >= 400:
                    raise RuntimeError(f"HTTP {r.status}: {(await r.text())[:200]}")
        elif c.type == "gotify":
            pr = c.gotify_priority + (3 if level == "critical" else 0)
            url = c.gotify_url.rstrip("/") + "/message"
            async with aiohttp.ClientSession() as s, s.post(url, params={"token": c.gotify_token},
                                                            json={"title": title, "message": message, "priority": pr},
                                                            timeout=aiohttp.ClientTimeout(total=20)) as r:
                if r.status >= 400:
                    raise RuntimeError(f"HTTP {r.status}: {(await r.text())[:200]}")
        elif c.type == "smtp":
            await asyncio.to_thread(self._smtp, c, title, message, level)

    @staticmethod
    def _smtp(c: NotifyChannel, title: str, message: str, level: str) -> None:
        msg = EmailMessage()
        msg["Subject"] = f"[EG4 {level}] {title}"
        msg["From"] = c.smtp_from or c.smtp_user
        msg["To"] = c.smtp_to
        msg.set_content(message)
        ctx = ssl.create_default_context()
        if c.smtp_security == "ssl":
            srv = smtplib.SMTP_SSL(c.smtp_host, c.smtp_port or 465, context=ctx, timeout=20)
        else:
            srv = smtplib.SMTP(c.smtp_host, c.smtp_port or 587, timeout=20)
            if c.smtp_security == "starttls":
                srv.starttls(context=ctx)
        try:
            if c.smtp_user:
                srv.login(c.smtp_user, c.smtp_password)
            srv.send_message(msg)
        finally:
            srv.quit()
