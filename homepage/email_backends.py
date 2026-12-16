"""
Zero-dependency Django email backend for Brevo (formerly Sendinblue) v3 HTTP API.

Sends transactional emails over HTTPS (port 443) via https://api.brevo.com/v3/smtp/email.
Works reliably on hosting platforms like Render's free tier where outbound SMTP ports
(25, 465, 587) are blocked at the network level.
"""
import json
import logging
import urllib.error
import urllib.request
from email.utils import parseaddr
from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

logger = logging.getLogger(__name__)

BREVO_API_URL = "https://api.brevo.com/v3/smtp/email"


def _parse_address(raw_address):
    """Parse 'Display Name <user@example.com>' into {'email': ..., 'name': ...}."""
    name, email = parseaddr((raw_address or "").strip())
    entry = {"email": email or (raw_address or "").strip()}
    if name:
        entry["name"] = name
    return entry


class BrevoAPIEmailBackend(BaseEmailBackend):
    """Django EmailBackend that delivers messages using Brevo's v3 Transactional Email REST API."""

    def __init__(self, api_key=None, timeout=None, fail_silently=False, **kwargs):
        super().__init__(fail_silently=fail_silently, **kwargs)
        self.api_key = (
            api_key
            or getattr(settings, "BREVO_REST_API_KEY", "")
            or getattr(settings, "BREVO_API_KEY", "")
        ).strip()
        self.timeout = timeout or getattr(settings, "EMAIL_TIMEOUT", 10)

    def send_messages(self, email_messages):
        if not email_messages:
            return 0
        if not self.api_key:
            msg = "Brevo HTTP API key is not configured (set BREVO_API_KEY to your xkeysib-... key)."
            logger.error(msg)
            if not self.fail_silently:
                raise ValueError(msg)
            return 0

        sent_count = 0
        for message in email_messages:
            if self._send_single(message):
                sent_count += 1
        return sent_count

    def _build_payload(self, message):
        sender = _parse_address(message.from_email or getattr(settings, "DEFAULT_FROM_EMAIL", ""))
        to_list = [_parse_address(addr) for addr in (message.to or []) if addr]

        payload = {
            "sender": sender,
            "to": to_list,
            "subject": message.subject or "",
        }

        if message.cc:
            payload["cc"] = [_parse_address(addr) for addr in message.cc if addr]
        if message.bcc:
            payload["bcc"] = [_parse_address(addr) for addr in message.bcc if addr]
        if message.reply_to:
            payload["replyTo"] = _parse_address(message.reply_to[0])

        html_content = None
        if getattr(message, "content_subtype", "plain") == "html":
            html_content = message.body
        else:
            if message.body:
                payload["textContent"] = message.body
            for alt_content, mimetype in getattr(message, "alternatives", []):
                if mimetype == "text/html" and alt_content:
                    html_content = alt_content
                    break

        if html_content:
            payload["htmlContent"] = html_content
        elif "textContent" not in payload:
            payload["textContent"] = ""

        return payload

    def _send_single(self, message):
        payload = self._build_payload(message)
        if not payload["to"]:
            logger.warning("Skipping email with no recipients (subject: %s).", payload["subject"])
            return False

        body_bytes = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            BREVO_API_URL,
            data=body_bytes,
            method="POST",
            headers={
                "accept": "application/json",
                "content-type": "application/json",
                "api-key": self.api_key,
                "User-Agent": "CSS-Challenge-Django/1.0",
            },
        )

        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                resp_body = resp.read().decode("utf-8", errors="replace")
                logger.info(
                    "Brevo API accepted email to %s (status=%s, response=%s).",
                    [r["email"] for r in payload["to"]],
                    resp.status,
                    resp_body,
                )
                return True
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            logger.error(
                "Brevo API HTTP %s error sending email from '%s' to %s: %s",
                exc.code,
                payload["sender"].get("email"),
                [r["email"] for r in payload["to"]],
                err_body or exc.reason,
            )
            if not self.fail_silently:
                raise RuntimeError(f"Brevo API error ({exc.code}): {err_body or exc.reason}") from exc
            return False
        except Exception as exc:
            logger.error(
                "Brevo API request failed sending email to %s: %s",
                [r["email"] for r in payload["to"]],
                exc,
            )
            if not self.fail_silently:
                raise
            return False
