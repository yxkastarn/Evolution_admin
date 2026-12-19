"""Explainable rule-based priority scoring.

The score is a starting point. The MCP client (an LLM) sees the reasons and
the message snippet and can override the result with ``set_priority``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .config import PriorityConfig
from .mail import MessageSummary


@dataclass
class PriorityResult:
    score: int
    bucket: str  # high | normal | low
    reasons: list[str]


def _matches_sender(address: str, patterns: list[str]) -> str | None:
    address = address.lower()
    for pat in patterns:
        p = pat.lower().strip()
        if not p:
            continue
        if p.startswith("@") and address.endswith(p):
            return pat
        if "@" not in p and address.endswith("@" + p):
            return pat
        if address == p:
            return pat
    return None


def _find_keyword(text: str, keywords: list[str]) -> str | None:
    low = text.lower()
    for kw in keywords:
        if kw and kw.lower() in low:
            return kw
    return None


def score_message(msg: MessageSummary, cfg: PriorityConfig, my_addresses: list[str],
                  now: datetime | None = None) -> PriorityResult:
    now = now or datetime.now(timezone.utc)
    score = 40
    reasons: list[str] = []
    mine = {a.lower() for a in my_addresses if a}

    vip = _matches_sender(msg.from_address, cfg.vip_senders)
    if vip:
        score += 35
        reasons.append(f"VIP sender ({vip})")

    kw = _find_keyword(msg.subject, cfg.urgent_keywords)
    if kw:
        score += 20
        reasons.append(f"urgent word in subject: '{kw}'")
    else:
        kw = _find_keyword(msg.snippet, cfg.urgent_keywords)
        if kw:
            score += 8
            reasons.append(f"urgent word in body: '{kw}'")

    to_bare = {a.split("<")[-1].rstrip(">").lower() for a in msg.to}
    cc_bare = {a.split("<")[-1].rstrip(">").lower() for a in msg.cc}
    if mine & to_bare:
        score += 10
        reasons.append("sent directly to you")
    elif mine & cc_bare:
        reasons.append("you are on CC")
    elif mine:
        score -= 5
        reasons.append("you are not in To/CC")

    prio = msg.headers.get("x-priority", "")[:1]
    importance = (msg.headers.get("importance", "") + msg.headers.get("priority", "")).lower()
    if prio in ("1", "2") or "high" in importance or "urgent" in importance:
        score += 10
        reasons.append("sender marked it high priority")
    elif prio in ("4", "5") or "low" in importance or "non-urgent" in importance:
        score -= 10
        reasons.append("sender marked it low priority")

    if msg.flagged:
        score += 10
        reasons.append("already flagged")
    if msg.unread:
        score += 5
        reasons.append("unread")
    if msg.headers.get("in-reply-to"):
        score += 5
        reasons.append("part of an ongoing conversation")

    if msg.is_mailing_list:
        score -= 25
        reasons.append("mailing list / bulk mail")
    if msg.is_automated:
        score -= 15
        reasons.append("automated sender")
    low = _find_keyword(msg.subject + " " + msg.snippet[:300], cfg.low_keywords)
    if low:
        score -= 15
        reasons.append(f"low-priority word: '{low}'")

    if msg.date and now - msg.date > timedelta(days=14):
        score -= 10
        reasons.append("older than 14 days")

    score = max(0, min(100, score))
    if score >= cfg.high_threshold:
        bucket = "high"
    elif score <= cfg.low_threshold:
        bucket = "low"
    else:
        bucket = "normal"
    return PriorityResult(score=score, bucket=bucket, reasons=reasons)
