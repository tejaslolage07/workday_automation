"""Read-only IMAP: find the Workday "verify your email" message and its link.

Privacy rules (the app promises the same to users who opt in):
  * connect read-only (EXAMINE) - never delete, flag or move anything
  * list headers first; download the body ONLY of messages from Workday senders
  * never log message bodies or the password
"""
from __future__ import annotations

import email
import imaplib
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime

from bs4 import BeautifulSoup

WORKDAY_SENDER_RE = re.compile(r"myworkday(jobs)?\.com|workday\.com", re.I)
VERIFY_HINT_RE = re.compile(r"verif|activat|confirm|validate|reset", re.I)
FOLDERS = ("INBOX", "[Gmail]/Spam")


@dataclass
class WorkdayMail:
    sender: str
    subject: str
    date: datetime
    links: list[str]
    folder: str
    to: str = ""   # the To header: tells two accounts' mails apart (also plus-addressed ones)


@dataclass
class ImapConfig:
    host: str
    user: str
    password: str  # app password; spaces are stripped


def _decode(value: str | None) -> str:
    return str(make_header(decode_header(value or ""))) if value else ""


def _links(msg: email.message.Message) -> list[str]:
    found: list[str] = []
    for part in msg.walk():
        if part.get_content_type() not in ("text/html", "text/plain"):
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        if part.get_content_type() == "text/html":
            soup = BeautifulSoup(text, "lxml")
            for a in soup.find_all("a", href=True):
                href, label = a["href"], a.get_text(" ", strip=True)
                if href.startswith("http") and (VERIFY_HINT_RE.search(href) or VERIFY_HINT_RE.search(label)):
                    found.append(href)
            text = soup.get_text(" ", strip=True)  # some tenants put the link in the text, not an <a>
        found += [u.rstrip(".,;)>\"'") for u in re.findall(r"https?://[^\s<>\"']+", text) if VERIFY_HINT_RE.search(u)]
    return list(dict.fromkeys(found))


def connect(cfg: ImapConfig) -> imaplib.IMAP4_SSL:
    m = imaplib.IMAP4_SSL(cfg.host, 993)
    m.login(cfg.user, cfg.password.replace(" ", ""))
    return m


def fetch_workday_mail(cfg: ImapConfig, since: datetime) -> list[WorkdayMail]:
    out: list[WorkdayMail] = []
    m = connect(cfg)
    try:
        for folder in FOLDERS:
            typ, _ = m.select(f'"{folder}"', readonly=True)
            if typ != "OK":
                continue
            typ, data = m.search(None, "SINCE", (since - timedelta(days=1)).strftime("%d-%b-%Y"))
            for num in (data[0].split() if typ == "OK" and data and data[0] else []):
                typ, hdr = m.fetch(num, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE TO DELIVERED-TO)])")
                if typ != "OK":
                    continue
                h = email.message_from_bytes(hdr[0][1])
                sender = _decode(h.get("From"))
                if not WORKDAY_SENDER_RE.search(sender):
                    continue  # not Workday -> its body is never downloaded
                try:
                    date = parsedate_to_datetime(h.get("Date"))
                    date = date if date.tzinfo else date.replace(tzinfo=timezone.utc)
                except Exception:
                    continue
                if date < since:
                    continue
                typ, body = m.fetch(num, "(BODY.PEEK[])")
                out.append(WorkdayMail(sender, _decode(h.get("Subject")), date,
                                       _links(email.message_from_bytes(body[0][1])), folder,
                                       f'{_decode(h.get("To"))} {_decode(h.get("Delivered-To"))}'.lower()))
    finally:
        try:
            m.logout()
        except Exception:
            pass
    return sorted(out, key=lambda x: x.date, reverse=True)


def wait_for_verification(cfg: ImapConfig, since: datetime, tenant_hint: str = "",
                          timeout: int = 150, poll: int = 8, recipient: str = "") -> WorkdayMail | None:
    """Newest verification mail for the tenant. With ``recipient`` a mail addressed to that
    address wins; a tenant mail addressed elsewhere (a forwarding setup rewrites To) is only
    accepted after half the timeout, so we never activate someone else's account if we can help it."""
    start = time.time()
    want = recipient.strip().lower()
    while time.time() - start < timeout:
        cands = []
        for mail in fetch_workday_mail(cfg, since):
            blob = (mail.sender + mail.subject + " ".join(mail.links)).lower()
            if mail.links and (not tenant_hint or tenant_hint.lower() in blob):
                cands.append(mail)
        exact = [c for c in cands if want and want in c.to]
        if exact:
            return exact[0]
        if cands and (not want or time.time() - start > timeout / 2):
            return cands[0]
        time.sleep(poll)
    return None
