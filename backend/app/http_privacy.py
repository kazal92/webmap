"""Map local Presidio findings back to captured HTTP and JavaScript."""

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import unquote_plus

import phonenumbers

from . import betterleaks
from .sensitive_hints import spans as sensitive_spans

RULE_VERSION = 3
EMAIL = "EMAIL_ADDRESS"
PHONE = "PHONE_NUMBER"
ENTITIES = {
    EMAIL: "이메일",
    PHONE: "한국 전화번호",
    "CREDIT_CARD": "카드번호",
    "KR_RRN": "주민등록번호",
    "KR_FRN": "외국인등록번호",
    "KR_DRIVER_LICENSE": "운전면허번호",
    "KR_PASSPORT": "여권번호",
    "IP_ADDRESS": "IP 주소",
    "MAC_ADDRESS": "MAC 주소",
    "URL": "URL",
    "UUID": "UUID",
    "DATE_TIME": "날짜·시간",
    "IBAN_CODE": "국제 계좌번호",
    "CRYPTO": "비트코인 주소",
    "MEDICAL_LICENSE": "의료 면허번호",
    "KR_BRN": "사업자등록번호",
    betterleaks.ENTITY: "비밀값 후보",
    "HARDCODED_CREDENTIAL": "하드코딩된 인증정보 후보",
    "PRIVATE_KEY_HEADER": "개인키 헤더 후보",
}
SECTIONS = {
    "request_query": "요청 쿼리",
    "request_headers": "요청 헤더",
    "request_body": "요청 본문",
    "response_headers": "응답 헤더",
    "response_body": "응답 본문",
    "script": "JS 원문",
}

JSON_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|[{}\[\]:,]|[^{}\[\]:,"\s]+')
STRING_UNIT = re.compile(
    r'\\u[dD][89aAbB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}|\\u[0-9a-fA-F]{4}|\\.|.'
)
QUERY_UNIT = re.compile(
    r'%[c-d][0-9a-f](?:%[89ab][0-9a-f])|%e[0-9a-f](?:%[89ab][0-9a-f]){2}'
    r'|%f[0-9a-f](?:%[89ab][0-9a-f]){3}|%[0-9a-f]{2}|.',
    re.IGNORECASE | re.DOTALL,
)
DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.IGNORECASE | re.ASCII)
FIELD_WORD = re.compile(r"[^\w]+|_+")
FIELD_SPLIT = re.compile(r"(?<=[a-z])(?=[A-Z])")
JS_LINE_BREAK = re.compile(r"\r\n|[\n\r\u2028\u2029]")
CONTEXT = {
    EMAIL: {"email", "mail", "이메일", "메일", "전자우편"},
    PHONE: {"phone", "mobile", "tel", "전화", "전화번호", "휴대폰", "연락처"},
    "CREDIT_CARD": {"card", "카드", "카드번호"},
    "KR_RRN": {"rrn", "resident", "주민번호", "주민등록번호"},
    "KR_FRN": {"frn", "foreigner", "외국인등록번호"},
    "KR_DRIVER_LICENSE": {"driver", "license", "운전면허번호"},
    "KR_PASSPORT": {"passport", "여권", "여권번호"},
    "KR_BRN": {"business", "brn", "사업자등록번호"},
    "IP_ADDRESS": {"ip", "아이피"},
}
IDENTIFIERS = {"id", "order", "sku", "identifier", "주문번호"}


@lru_cache(maxsize=1)
def analyzer():
    from presidio_analyzer import AnalyzerEngine, BatchAnalyzerEngine, RecognizerRegistry
    from presidio_analyzer.nlp_engine import NoOpNlpEngine
    from presidio_analyzer.predefined_recognizers import (
        CreditCardRecognizer, CryptoRecognizer, DateRecognizer, EmailRecognizer,
        IbanRecognizer, IpRecognizer, KrBrnRecognizer, KrDriverLicenseRecognizer,
        KrFrnRecognizer, KrPassportRecognizer, KrRrnRecognizer, MacAddressRecognizer,
        MedicalLicenseRecognizer, PhoneRecognizer, UrlRecognizer, UuidRecognizer,
    )

    class OfflineEmailRecognizer(EmailRecognizer):
        def validate_result(self, pattern_text):
            # Presidio's stock validation can fetch a public suffix list.
            # Check syntax locally and allow private DNS suffixes as well.
            local, domain = pattern_text.rsplit("@", 1)
            try:
                host = domain.encode("idna").decode("ascii")
                local_size = len(local.encode("utf-8"))
            except UnicodeError:
                return False
            return (local_size <= 64 and not local.startswith(".") and not local.endswith(".")
                    and ".." not in local and len(host) <= 253
                    and all(DNS_LABEL.fullmatch(label) for label in host.split(".")))

    languages = ["en", "ko"]
    registry = RecognizerRegistry(supported_languages=languages)
    for recognizer in (OfflineEmailRecognizer(), PhoneRecognizer(supported_regions=("KR",)),
                       CreditCardRecognizer(), IpRecognizer(), MacAddressRecognizer(), UrlRecognizer(),
                       UuidRecognizer(), DateRecognizer(), IbanRecognizer(), CryptoRecognizer(),
                       MedicalLicenseRecognizer(), KrRrnRecognizer(), KrFrnRecognizer(),
                       KrDriverLicenseRecognizer(), KrPassportRecognizer(), KrBrnRecognizer()):
        registry.add_recognizer(recognizer)
    engine = AnalyzerEngine(
        registry=registry, supported_languages=languages,
        nlp_engine=NoOpNlpEngine([{"lang_code": code, "model_name": ""} for code in languages]),
    )
    return BatchAnalyzerEngine(engine)


def json_values(raw):
    """Keep value order, duplicate keys, and the offsets of their raw tokens."""
    json.loads(raw, parse_int=str, parse_float=str)
    tokens = iter(JSON_TOKEN.finditer(raw))

    def walk(token, path):
        value = token.group()
        if value == "{":
            key = next(tokens)
            while key.group() != "}":
                next(tokens)  # :
                label = json.loads(key.group()).encode("utf-8", "backslashreplace").decode("utf-8")
                yield from walk(next(tokens), (*path, label))
                if next(tokens).group() == "}":
                    break
                key = next(tokens)
        elif value == "[":
            item = next(tokens)
            index = 0
            while item.group() != "]":
                yield from walk(item, (*path, index))
                if next(tokens).group() == "]":
                    break
                index += 1
                item = next(tokens)
        elif value.startswith('"'):
            yield json.loads(value), path, token.start() + 1, value[1:-1]
        elif value.isascii() and value.isdecimal():
            yield value, path, token.start(), value

    return list(walk(next(tokens), ()))


def priority(entity, path, score):
    key = next((part for part in reversed(path) if isinstance(part, str)), "")
    words = set(FIELD_WORD.split(FIELD_SPLIT.sub(" ", key).casefold()))
    if words.intersection(CONTEXT.get(entity, ())):
        return "high"
    return "low" if words & IDENTIFIERS or score < 0.3 else "normal"


def korean_phone(value):
    try:
        return phonenumbers.is_valid_number_for_region(phonenumbers.parse(value, "KR"), "KR")
    except phonenumbers.NumberParseException:
        return False


def url_range(text, start, end):
    if text[start] in "\"'" and text[end - 1] == text[start]:
        start, end = start + 1, end - 1
    suffix = text[end:end + 2]
    if suffix and (suffix[0].isalnum() or suffix[0] in "_-"
                   or suffix[0] == "." and len(suffix) > 1 and suffix[1].isalnum()):
        return None
    return start, end


def analyze_values(values, section, *, source=None, units=STRING_UNIT):
    # Each pass uses a registry for the relevant formats, including on mixed-language records.
    values = [item for item in values if item[0].strip()]
    if not values:
        return []
    batch = analyzer()
    texts = [item[0] for item in values]
    global_hits = batch.analyze_iterator(texts, language="en", batch_size=64)
    domestic_hits = batch.analyze_iterator(texts, language="ko", batch_size=64)
    findings = []
    for (value, path, offset, original), first, second in zip(values, global_hits, domestic_hits, strict=True):
        if not first and not second:
            continue
        boundaries = None
        if original != value:
            boundaries = [0, *(unit.end() for unit in units.finditer(original))]
        for result in (*first, *second):
            entity = result.entity_type
            start, end = result.start, result.end
            if entity == PHONE and not korean_phone(value[start:end]):
                continue
            if entity == "URL":
                location = url_range(value, start, end)
                if not location:
                    continue
                start, end = location
            if boundaries is not None:
                start, end = boundaries[start], boundaries[end]
            finding = {
                "entity": entity, "path": path, "section": section, "start": offset + start,
                "end": offset + end, "priority": priority(entity, path, result.score),
            }
            if source is not None:
                finding["source"] = source
            findings.append(finding)
    return sorted(findings, key=lambda item: (item["start"], item["end"], item["entity"]))


def analyze_response(body, media="", section="response_body"):
    state, raw = body["state"], body.get("text")
    if state not in {"available", "truncated"}:
        return state, []
    if not isinstance(raw, str):
        return "unavailable", []

    coverage = "partial" if state == "truncated" else "complete"
    values = [(raw, (), 0, raw)]
    media = media.partition(";")[0].strip().lower()
    if media == "application/json" or media.endswith("+json") or raw.lstrip().startswith(("{", "[")):
        try:
            values = json_values(raw)
        except (ValueError, RecursionError):
            if coverage == "complete":
                coverage = "text_fallback"

    return coverage, analyze_values(values, section)


def query_values(url):
    path, sep, query = url.partition("#")[0].partition("?")
    if not sep:
        return
    offset = len(path) + 1
    for field in query.split("&"):
        name, has_value, raw = field.partition("=")
        if has_value and raw:
            # Decode one Unicode character for each source range, even for invalid %-escapes.
            decoded = "".join(unquote_plus(unit.group()) for unit in QUERY_UNIT.finditer(raw))
            if len(decoded) != sum(1 for _ in QUERY_UNIT.finditer(raw)):
                decoded = raw
            yield decoded, (unquote_plus(name),), offset + len(name) + 1, raw
        offset += len(field) + 1


def header_values(message, side):
    section = side + "_headers"
    seen = set()
    for source in ("wire_" + section, section):
        values = []
        for name, value in (message.get(source) or {}).items():
            key = name.casefold(), value
            if key in seen:
                continue
            seen.add(key)
            values.append((value, (name,), 0, value))
        yield source, values


def header_findings(message, side):
    for source, values in header_values(message, side):
        yield from analyze_values(values, side + "_headers", source=source)


def request_media(message):
    headers = message.get("wire_request_headers") or message.get("request_headers") or {}
    return next((value for key, value in headers.items() if key.lower() == "content-type"), "")


def locate_script_findings(text, findings):
    line = column = 1
    offset = 0
    for finding in sorted(findings, key=lambda entry: entry["start"]):
        fragment = text[offset:finding["start"]]
        breaks = list(JS_LINE_BREAK.finditer(fragment))
        if breaks:
            line += len(breaks)
            column = 1
            fragment = fragment[breaks[-1].end():]
        column += len(fragment.encode("utf-16-le", "surrogatepass")) // 2
        finding.update(line=line, column=column)
        offset = finding["start"]


def analyze_record(message, *, script=False):
    coverage = {}
    findings = analyze_values(query_values(message["url"]), "request_query", units=QUERY_UNIT)
    findings.extend(header_findings(message, "request"))
    findings.extend(header_findings(message, "response"))
    coverage["request_body"], request = analyze_response(message["request_body"], request_media(message), "request_body")
    findings.extend(request)
    response_section = "script" if script else "response_body"
    coverage[response_section], response = analyze_response(message["response_body"], message.get("media", ""), response_section)
    if script and coverage["script"] in {"complete", "partial", "text_fallback"}:
        text = message["response_body"]["text"]
        for kind, _, start, end in sensitive_spans(text):
            response.append({
                "entity": kind, "section": "script", "path": (), "start": start, "end": end, "priority": "normal",
            })
        locate_script_findings(text, response)
    findings.extend(response)
    return coverage, findings


@dataclass(frozen=True)
class SecretInput:
    text: str
    section: str
    path: tuple = ()
    source: str | None = None
    prefix: int = 0
    offset: int = 0
    boundaries: tuple | None = None


def secret_inputs(message, script):
    for value, path, offset, original in query_values(message["url"]):
        prefix = path[0].replace("\r", " ").replace("\n", " ") + ': "'
        boundaries = None if original == value else (0, *(unit.end() for unit in QUERY_UNIT.finditer(original)))
        yield SecretInput(prefix + value + '"', "request_query", path, prefix=len(prefix),
                          offset=offset, boundaries=boundaries)
    for side in ("request", "response"):
        for source, values in header_values(message, side):
            for value, path, _, _ in values:
                prefix = path[0] + ": "
                yield SecretInput(prefix + value, side + "_headers", path, source, len(prefix))
        body = message[side + "_body"]
        if body["state"] in {"available", "truncated"} and body.get("text"):
            section = "script" if script and side == "response" else side + "_body"
            yield SecretInput(body["text"], section)


def analyze_secrets(scanner, message, *, script=False):
    parts = list(secret_inputs(message, script))
    state, hits = betterleaks.scan(scanner, [part.text for part in parts])
    by_location = {}
    json_paths = {}
    for index, start, end, rule, exact in hits:
        part = parts[index]
        end -= part.prefix
        start = max(0, start - part.prefix)
        length = len(part.text) - part.prefix - (part.section == "request_query")
        if end > length:
            if exact:
                continue
            end = length
        if not start < end:
            continue
        if part.boundaries:
            start, end = part.boundaries[start], part.boundaries[end]
        start, end = part.offset + start, part.offset + end
        path = part.path
        if part.section in {"request_body", "response_body"} and part.text.lstrip().startswith(("{", "[")):
            if index not in json_paths:
                try:
                    json_paths[index] = json_values(part.text)
                except (ValueError, RecursionError):
                    json_paths[index] = []
            path = next((key for _, key, base, raw in json_paths[index]
                         if base <= start < end <= base + len(raw)), ())
        key = (index, start, end)
        if key not in by_location:
            finding = {
                "entity": betterleaks.ENTITY, "section": part.section, "path": path, "start": start, "end": end,
                "priority": "normal", "rules": [], "exact": exact, "engine": "Betterleaks " + scanner.version,
            }
            if part.source:
                finding["source"] = part.source
            by_location[key] = finding
        finding = by_location[key]
        if rule not in finding["rules"]:
            finding["rules"].append(rule)
        finding["exact"] = finding["exact"] or exact
    if script:
        text = message["response_body"].get("text") or ""
        locate_script_findings(text, [item for item in by_location.values() if item["section"] == "script"])
    if state == "complete" and any(message[side + "_body"]["state"] not in {"none", "available"}
                                   for side in ("request", "response")):
        state = "partial"
    return state, list(by_location.values())
