"""캡처한 JS의 노출 후보 위치만 만든다."""

import re

ASSIGNMENT = re.compile(
    r"""(?i)(?<![\w$])["']?(api[_-]?key|client[_-]?secret|access[_-]?token|password)["']?\s*[:=]\s*(["'])([^"'\r\n]{12,240})\2"""
)
PRIVATE_KEY = re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")


def scan(text):
    hints = []
    for kind, pattern in (
        ("HARDCODED_CREDENTIAL", ASSIGNMENT),
        ("PRIVATE_KEY_HEADER", PRIVATE_KEY),
    ):
        for match in pattern.finditer(text):
            hints.append(
                {
                    "kind": kind,
                    "line": text.count("\n", 0, match.start()) + 1,
                    "column": match.start() - text.rfind("\n", 0, match.start()),
                }
            )
            if len(hints) >= 50:
                return hints
    return hints
