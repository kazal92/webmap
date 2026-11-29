"""캡처한 JS의 노출 후보 위치만 만든다."""

import re
from itertools import islice

ASSIGNMENT = re.compile(
    r"""(?i)(?<![\w$])["']?(api[_-]?key|client[_-]?secret|access[_-]?token|password)["']?\s*[:=]\s*(["'])([^"'\r\n]{12,240})\2"""
)
PRIVATE_KEY = re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")


def spans(text):
    for kind, pattern in (
        ("HARDCODED_CREDENTIAL", ASSIGNMENT),
        ("PRIVATE_KEY_HEADER", PRIVATE_KEY),
    ):
        for match in pattern.finditer(text):
            start, end = match.span(3) if kind == "HARDCODED_CREDENTIAL" else match.span()
            yield kind, match.start(), start, end


def scan(text):
    return [
        {
            "kind": kind,
            "line": text.count("\n", 0, start) + 1,
            "column": start - text.rfind("\n", 0, start),
        }
        for kind, start, _, _ in islice(spans(text), 50)
    ]
