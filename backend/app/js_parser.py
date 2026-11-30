"""Run the local JavaScript parser on captured Chrome sources."""

import hashlib
import json
import re
import subprocess
from pathlib import Path

FILE = Path(__file__).with_name("js-analysis.cjs")
SOURCE_MAP = re.compile(r"(?m)//[#@]\s*sourceMappingURL=([^\s]+)[ \t]*$")


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def parser(text, source_map, *, strings=False, position=None, bundle_only=False):
    payload = {"text": text, "map": source_map, "strings": strings}
    if bundle_only:
        payload["bundleOnly"] = True
    if position is not None:
        payload["position"] = position
    try:
        result = subprocess.run(
            ["node", "--max-old-space-size=1536", str(FILE)],
            input=json.dumps(payload),
            encoding="utf-8",
            capture_output=True,
            timeout=20,
            check=True,
        )
        return json.loads(result.stdout)
    except (ValueError, OSError, subprocess.SubprocessError):
        return {"status": "ANALYZER_ERROR"}
