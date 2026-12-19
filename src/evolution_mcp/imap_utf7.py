"""IMAP modified UTF-7 (RFC 3501 section 5.1.3) for mailbox names and keywords."""

from __future__ import annotations

import base64


def _b64_encode(chunk: str) -> str:
    data = chunk.encode("utf-16-be")
    return "&" + base64.b64encode(data).decode("ascii").rstrip("=").replace("/", ",") + "-"


def encode(text: str) -> str:
    out: list[str] = []
    pending: list[str] = []
    for ch in text:
        code = ord(ch)
        if 0x20 <= code <= 0x7E:
            if pending:
                out.append(_b64_encode("".join(pending)))
                pending = []
            out.append("&-" if ch == "&" else ch)
        else:
            pending.append(ch)
    if pending:
        out.append(_b64_encode("".join(pending)))
    return "".join(out)


def decode(text: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch != "&":
            out.append(ch)
            i += 1
            continue
        end = text.find("-", i)
        if end == -1:  # malformed, keep as-is
            out.append(text[i:])
            break
        segment = text[i + 1:end]
        if not segment:
            out.append("&")
        else:
            b64 = segment.replace(",", "/")
            b64 += "=" * (-len(b64) % 4)
            try:
                out.append(base64.b64decode(b64).decode("utf-16-be"))
            except (ValueError, UnicodeDecodeError):
                out.append(text[i:end + 1])
        i = end + 1
    return "".join(out)
