"""Remove HTTP credentials and personal data before writing capture records."""

import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

from .sensitive_hints import PRIVATE_KEY

REDACTED = "[가림]"
SENSITIVE_NAME = re.compile(
    r"auth|token|password|passwd|passphrase|secret|credential|cookie|session|apikey|privatekey|"
    r"signature|email|phone|mobile|address|birth|ssn|nationalid|passport|cardnumber|cvv|"
    r"fullname|firstname|lastname|username|userid|displayname|account|customer|recipient|contact|"
    r"otp|csrf|xsrf|이름|성명|이메일|전화|연락처|주소|비밀번호|인증|생년월일|주민등록|계좌|카드번호"
)
FREE_TEXT_SECRET = re.compile(
    r"(?i)(?:\b(?:bearer|basic)\s+[\w+/=.-]+|\b(?:sk|rk|ghp|gho|ghu|ghs|xoxb|xoxp)[_-][\w.-]+"
    r"|\beyJ[\w-]+\.[\w-]+\.[\w-]+|\b[\w.+-]+@[\w.-]+\.[A-Z]{2,}\b"
    r"|(?<!\w)(?:\+?\d[\s().-]?){8,}\d(?!\w))"
)
SAFE_HEADERS = {
    "accept", "accept-encoding", "accept-language", "age", "cache-control", "content-encoding",
    "content-length", "content-type", "date", "expires", "last-modified", "pragma",
    "server", "transfer-encoding", "vary",
}


def sensitive_name(name):
    normalized = re.sub(r"[\W_]+", "", name.casefold())
    return normalized in {"name", "user", "owner", "id", "key", "pin", "ip", "dob"} or bool(
        SENSITIVE_NAME.search(normalized)
    )


def clean_text(text):
    if PRIVATE_KEY.search(text):
        return REDACTED
    return FREE_TEXT_SECRET.sub(REDACTED, text)


def clean_headers(headers):
    if headers is None:
        return None
    return {
        clean_text(name): clean_text(value) if name.lower() in SAFE_HEADERS else REDACTED
        for name, value in headers.items()
    }


def clean_url(value, path):
    parsed = urlsplit(value)
    query = urlencode([(clean_text(key), REDACTED) for key, _ in parse_qsl(parsed.query, keep_blank_values=True)])
    return parsed._replace(netloc=parsed.netloc.rsplit("@", 1)[-1], path=path, query=query, fragment="").geturl()


def clean_json(value, scrub):
    if isinstance(value, dict):
        return {scrub(key): REDACTED if sensitive_name(key) else clean_json(item, scrub)
                for key, item in value.items()}
    if isinstance(value, list):
        return [clean_json(item, scrub) for item in value]
    if isinstance(value, str):
        return scrub(value)
    return value


def clean_body(body, headers, scrub, fallback=""):
    if body.text is None:
        return body.model_dump()
    media = next((value for name, value in headers.items() if name.lower() == "content-type"), fallback)
    media = media.split(";", 1)[0].strip().lower()
    try:
        if media == "application/json" or media.endswith("+json"):
            original = json.loads(body.text)
            cleaned = clean_json(original, scrub)
            text = body.text if cleaned == original else json.dumps(cleaned, ensure_ascii=False)
        elif media == "application/x-www-form-urlencoded":
            original = parse_qsl(body.text, keep_blank_values=True)
            cleaned = [(scrub(key), REDACTED if sensitive_name(key) else scrub(value))
                       for key, value in original]
            text = body.text if cleaned == original else urlencode(cleaned)
        else:
            text = REDACTED
    except (ValueError, RecursionError):
        text = REDACTED
    return {"state": body.state, "text": text}


def credentials(headers):
    for name, value in headers.items():
        lowered = name.lower()
        if lowered in {"cookie", "set-cookie"}:
            for line in value.splitlines():
                parts = line.split(";") if lowered == "cookie" else [line.partition(";")[0]]
                for part in parts:
                    yield part.partition("=")[2].strip().strip('"')
        elif sensitive_name(name):
            yield value.strip()
            if lowered in {"authorization", "proxy-authorization"}:
                yield value.partition(" ")[2].strip()


def archived_exchange(row, *, path, clean_path, script=False):
    values = {
        value for headers in (row.request_headers, row.wire_request_headers, row.response_headers, row.wire_response_headers)
        for value in credentials(headers or {}) if 8 <= len(value) <= 4096
    }
    values.update(value for key, value in parse_qsl(urlsplit(row.url).query)
                  if sensitive_name(key) and 8 <= len(value) <= 4096)
    secrets = re.compile("|".join(map(re.escape, sorted(values, key=lambda value: (-len(value), value))))) if values else None

    def scrub(text):
        return clean_text(secrets.sub(REDACTED, text) if secrets else text)

    return row.model_dump(mode="json") | {
        "url": clean_url(row.url, path),
        "document": clean_url(row.document, clean_path(urlsplit(row.document).path)),
        "request_headers": clean_headers(row.request_headers),
        "response_headers": clean_headers(row.response_headers),
        "wire_request_headers": clean_headers(row.wire_request_headers),
        "wire_response_headers": clean_headers(row.wire_response_headers),
        "request_body": clean_body(row.request_body, row.wire_request_headers or row.request_headers, scrub),
        # The original JS is stored once in chrome_script_bodies.
        "response_body": {"state": row.response_body.state, "text": None} if script else clean_body(
            row.response_body, row.wire_response_headers or row.response_headers, scrub, row.media
        ),
        "initiator": [
            frame.model_dump() | {"url": clean_url(frame.url, clean_path(urlsplit(frame.url).path)),
                                  "function": clean_text(frame.function)}
            for frame in row.initiator
        ],
    }
