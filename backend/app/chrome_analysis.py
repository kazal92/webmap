"""캡처한 Chrome 청크의 경로, 문자열 및 호출 근거를 세션에서 조회한다."""

import json
import re
from collections import defaultdict
from html.parser import HTMLParser
from urllib.parse import parse_qsl, quote, urldefrag, urljoin, urlsplit

from .js_parser import SOURCE_MAP, parser
from .resources import is_static_path
from .sensitive_hints import scan
from .settings import origin

DYNAMIC = "{dynamic}"
EXCLUDED_TYPES = {"Script", "Stylesheet", "Image", "Font", "Media", "Manifest"}
URL_TEXT = re.compile(r"(?:https?://|//|/|\.\.?/)[^\s<>\"'\\]+\Z")
_NOISE_ORIGINS = frozenset({
    "www.w3.org", "w3.org", "svgjs.dev", "schemas.openxmlformats.org",
    "schemas.microsoft.com", "purl.org", "xmlns.com", "ns.adobe.com",
})
_NOISE_DIR_PATH = re.compile(
    r"(?:^|/)(?:imgs?|images?|icons?|fonts?|css|styles?|skins?|codebase/(?:imgs?|icon))(?:/.*)?\Z",
    re.IGNORECASE,
)
_VENDOR_SCRIPT = re.compile(
    r"(?:^|/)(?:vendors?(?:\.min)?\.js|node_modules/|lib/(?:jquery|dhtmlx|dhx|bootstrap)|"
    r"(?:jquery|bootstrap|dhtmlx|dhx[A-Z]|sweetalert2?|fancytree|icheck|sparkline|ckeditor|tinymce|"
    r"echarts|highcharts|lodash|underscore|moment|dayjs|popper|tippy|select2|datatables|"
    r"fullcalendar|dropzone|codemirror|gibberish-aes|crypto-js|sha256|json2|jqbootstrapvalidation|"
    r"metroalert|showmodaldialog)[\w.-]*\.js)",
    re.IGNORECASE,
)


def is_vendor_script(url):
    path = urlsplit(url or "").path
    return bool(_VENDOR_SCRIPT.search(path))


def is_noise_string(address_origin, address_path):
    if not address_path or address_path == "/":
        return True
    host = (urlsplit(address_origin or "").hostname or "").lower()
    if host in _NOISE_ORIGINS:
        return True
    if _NOISE_DIR_PATH.search(address_path) and address_path.endswith("/"):
        return True
    return False
URL_PATH_SAFE = "/!$%&'()*+,-.:;=@[]_|~"
SENSITIVE_RULES = {
    "HARDCODED_CREDENTIAL": "인증정보 이름에 할당된 문자열",
    "PRIVATE_KEY_HEADER": "개인 키 헤더 형식",
}
HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}


def resource_type(row):
    path = urlsplit(row.url).path.lower()
    media = row.media.split(";", 1)[0].strip().lower()
    if path.endswith(".map"):
        return "map"
    if row.resource == "Script" or path.endswith((".js", ".mjs", ".cjs")):
        return "script"
    if media.endswith(("/javascript", "/ecmascript", "/x-javascript")):
        return "script"
    return "other"


def request_fields(row):
    fields = [{"source": "HTTP 요청", "kind": "query", "names": sorted(
        {key for key, _ in parse_qsl(urlsplit(row.url).query, keep_blank_values=True)}
    )}]
    headers = row.wire_request_headers or row.request_headers
    media = next((value for name, value in headers.items()
                  if name.lower() == "content-type"), "").lower().split(";")[0].strip()
    try:
        if media == "application/json" or media.endswith("+json"):
            data = json.loads(row.request_body.text or "")
            if isinstance(data, dict):
                fields.append({"source": "HTTP 요청", "kind": "JSON 본문", "names": sorted(data)})
        elif media == "application/x-www-form-urlencoded" and row.request_body.state == "available":
            fields.append({"source": "HTTP 요청", "kind": "폼 본문", "names": sorted(
                {key for key, _ in parse_qsl(row.request_body.text or "", keep_blank_values=True)}
            )})
    except (ValueError, RecursionError):
        pass
    return fields


def js_fields(call):
    fields = []
    query_names = set()
    try:
        query = urlsplit(call.get("target") or "").query
        query_names.update(name for name, _ in parse_qsl(query, keep_blank_values=True) if DYNAMIC not in name)
    except ValueError:
        pass
    for name in call.get("queryFields") or []:
        if name and DYNAMIC not in name:
            query_names.add(name)
    if query_names:
        fields.append({"kind": "query", "names": sorted(query_names), "source": "JS 호출식"})
    if call.get("fields"):
        fields.append({"kind": "JSON 본문", "names": sorted(set(call["fields"])), "source": "JS 호출식"})
    return fields


def browser_path(path, *, dynamic=False):
    parts = path.split(DYNAMIC) if dynamic else [path]
    return DYNAMIC.join(quote(part, safe=URL_PATH_SAFE) for part in parts) or "/"


def url_reference(base_url, value, base=None, *, known_call=False, dynamic=False):
    if not value or len(value) > 2048:
        return None
    if not known_call and not URL_TEXT.fullmatch(value):
        return None
    if known_call:
        value = value.strip(" \t\r\n").translate({9: None, 10: None, 13: None})
        path, sep, suffix = value.partition("?")
        value = path.replace("\\", "/") + sep + suffix
    if not value or (dynamic and value.startswith(DYNAMIC)):
        return None
    try:
        if base and not value.lower().startswith(("http://", "https://", "//")):
            if DYNAMIC in base:
                return None
            value = base.rstrip("/") + "/" + value.lstrip("/")
        absolute = urljoin(base_url, value)
        parts = urlsplit(absolute)
        return origin(absolute), browser_path(parts.path, dynamic=dynamic)
    except ValueError:
        return None


def bundle_documents(url, documents):
    chunk_origin = origin(url)
    directory = urlsplit(url).path.rpartition("/")[0]
    return {(document, chunk_origin, directory) for document in documents}


def linked_references(assets, cache=None):
    exports = defaultdict(dict)
    calls = defaultdict(list)
    for asset, url, documents, bundle in assets:
        if not bundle or not documents:
            continue
        contexts = bundle_documents(url, documents)
        for item in bundle["exports"]:
            for context in contexts:
                key = (context, item["module"], item["name"])
                position = item["definition"]
                exports[key][asset, position["line"], position["column"]] = (asset, url, item["summary"])
        for item in bundle["calls"]:
            for context in contexts:
                calls[context, item["module"], item["name"]].append((asset, url, item))

    def position(where, asset, url):
        return {**where, "asset": asset, "url": url}

    def value(descriptor, arguments):
        if "index" not in descriptor:
            return descriptor
        index = descriptor["index"]
        return (arguments[index] or {}) if index < len(arguments) else {}

    results = {}
    updated = {}
    for group, callsites in sorted(calls.items()):
        definitions = exports.get(group, {})
        if len(definitions) != 1:
            continue
        wrapper_asset, wrapper_url, summary = next(iter(definitions.values()))
        if summary is None:
            continue
        cached = cache.get(group) if cache is not None else None
        if cached and cached[:2] == (definitions, callsites):
            updated[group] = cached
            results.update(cached[2])
            continue
        group_results = {}
        document = group[0][0]
        for asset, url, call in callsites:
            items = {name: value(summary[name], call["arguments"]) for name in ("method", "base", "target")}
            method = items["method"].get("value", "").upper()
            method = method if method in HTTP_METHODS else None
            base, target = items["base"].get("value"), items["target"].get("value")
            if target is None:
                continue
            # An absolute request URL can be resolved even if the client base is dynamic.
            absolute = re.match(r"(?i)^(?:https?://|//)", target.strip())
            complete = base is not None or absolute
            address = url_reference(document, target, base, known_call=True) if complete else None
            evidence = []
            for name in ("base", "target"):
                if where := items[name].get("position"):
                    local = "index" in summary[name]
                    proof = position(where, asset, url) if local else position(where, wrapper_asset, wrapper_url)
                    evidence.append({**proof, "role": name})
            for name in ("setup", "request"):
                evidence.append({**position(summary[name], wrapper_asset, wrapper_url), "role": name})
            raw = url_reference(document, target)
            fragment = raw[1] if address and base and not absolute and raw and raw[1] != address[1] else None
            ref = position({name: call[name] for name in ("line", "column", "range", "original") if name in call}, asset, url)
            ref.update(kind="CALL" if address else "DYNAMIC", method=method, target=target,
                       origin=address[0] if address else None, path=address[1] if address else None,
                       dynamic=not bool(address), linked=True, base_unknown=base is None and not absolute,
                       fragment=fragment, evidence=evidence, fields=js_fields({"target": target}))
            key = (asset, ref["line"], ref["column"], ref["origin"], ref["path"], method)
            group_results.setdefault(key, ref)
        updated[group] = (definitions, callsites, group_results)
        results.update(group_results)
    if cache is not None:
        cache.clear()
        cache.update(updated)
    return list(results.values())


def source_map_for(row, maps):
    urls = SOURCE_MAP.findall(row.response_body.text or "")
    if not urls:
        return None, "NO_MAP"
    try:
        url = urldefrag(urljoin(row.url, urls[-1]))[0]
    except ValueError:
        return None, "MAP_INVALID"
    versions = maps.get(url, {})
    if len(versions) > 1:
        return None, "MAP_AMBIGUOUS"
    candidate = next(iter(versions.values()), None)
    if candidate is None:
        return None, "MAP_UNAVAILABLE"
    try:
        data = json.loads(candidate.response_body.text)
        if data.get("version") != 3 or not isinstance(data.get("mappings"), str):
            raise ValueError
        if not isinstance(data.get("sources"), list):
            raise ValueError
        return data, "CAPTURED_MAP"
    except (AttributeError, ValueError, RecursionError):
        return None, "MAP_INVALID"


def parse_asset(text, source_map):
    parsed = parser(text, source_map, strings=True)
    if parsed["status"] == "OK":
        parsed["sensitive"] = scan(text)
    return parsed


def analyze_asset(row, documents, parsed):
    if parsed["status"] != "OK":
        return parsed
    functions = {entry["id"]: entry for entry in parsed["functions"]}
    callers = defaultdict(list)
    for edge in parsed["edges"]:
        if len(callers[edge["to"]]) < 20:
            callers[edge["to"]].append({
                "function": functions[edge["from"]]["name"],
                **{name: edge[name] for name in ("line", "column", "range") if name in edge},
            })

    def position(entry):
        position = {name: entry[name] for name in ("line", "column", "original", "range") if name in entry}
        position.update(asset=str(row.id), url=row.url)
        func = functions.get(entry.get("function"))
        if func:
            position.update(function=func["name"], callers=callers.get(func["id"], []))
        return position

    references = []
    for call in parsed["calls"]:
        library = call["library"]
        is_call = library not in {"navigation", "comment"}
        addresses = {
            url_reference(document, call["target"], call["base"], known_call=is_call, dynamic=call["dynamic"])
            for document in documents
        }
        for address in sorted(addresses - {None}) or [(None, None)]:
            kind = {"navigation": "NAVIGATION", "comment": "COMMENT"}.get(library, "CALL")
            if is_call and (not address[1] or DYNAMIC in address[1]):
                kind = "DYNAMIC"
            references.append({
                **position(call), "kind": kind, "method": call["method"], "target": call["target"],
                "origin": address[0], "path": address[1],
                "dynamic": call["dynamic"], "fields": js_fields(call) if is_call else [],
            })
    strings = []
    vendor = is_vendor_script(row.url)
    for item in parsed["strings"]:
        value = item["value"]
        addresses = {
            address for document in documents
            if (address := url_reference(document, value, dynamic=item["dynamic"]))
        }
        pos = position(item)
        strings.append({
            "value": value, "kind": "URL" if addresses else "TEXT", "dynamic": item["dynamic"],
            "position": pos,
        })
        if vendor:
            continue
        for address in sorted(addresses):
            if is_static_path(address[1]) or address[1].endswith((".js", ".mjs", ".cjs")) or is_noise_string(address[0], address[1]):
                continue
            references.append({
                **pos, "kind": "STRING", "method": None, "target": value,
                "origin": address[0], "path": address[1],
                "dynamic": item["dynamic"],
            })
    return {
        "status": "OK", "references": references, "strings": strings,
        "limited": parsed["stringsLimited"] or parsed["callsLimited"] or parsed.get("bundle", {}).get("limited", False),
        "sensitive": [
            {**position(hint), "kind": hint["kind"], "reason": SENSITIVE_RULES[hint["kind"]]}
            for hint in parsed["sensitive"]
        ],
    }


def path_template_matches(pattern, path):
    template = pattern.split("/")
    actual = path.split("/")
    if DYNAMIC not in pattern or len(template) != len(actual):
        return False
    for segment, value in zip(template, actual):
        if DYNAMIC not in segment:
            if segment != value:
                return False
            continue
        prefix, *middle, suffix = segment.split(DYNAMIC)
        if not value.startswith(prefix) or not value.endswith(suffix):
            return False
        cursor = len(prefix)
        end = len(value) - len(suffix)
        for part in middle:
            index = value.find(part, cursor + 1, end)
            if index < 0:
                return False
            cursor = index + len(part)
        if cursor >= end:
            return False
    return True


def find_references(row, references):
    url = urlsplit(row.url)
    path, scope = browser_path(url.path), origin(row.url)
    results = []
    for entry in references:
        if entry["origin"] != scope or not entry["path"]:
            continue
        if entry["method"] and entry["method"] != row.method:
            continue
        if entry["path"] == path:
            match = entry["kind"]
            if match == "CALL":
                match = "EXACT" if entry["method"] else "CALL_METHOD_UNKNOWN"
        elif entry["dynamic"] and path_template_matches(entry["path"], path):
            match = "TEMPLATE" if entry["kind"] == "DYNAMIC" else entry["kind"]
        else:
            continue
        results.append({**entry, "match": match})
    return sorted(results, key=lambda row: (
        {"EXACT": 0, "TEMPLATE": 1}.get(row["match"], 2), row["url"], row["line"], row["column"]
    ))


def observed_route_path(row):
    path = browser_path(urlsplit(row.url).path)
    if resource_type(row) != "other" or row.resource in EXCLUDED_TYPES or is_static_path(path):
        return None
    return path


def record_summary(row):
    return {
        "id": str(row.id), "status": row.status, "wire_status": row.wire_status,
        "url": row.url, "failed": row.failed, "interrupted": row.interrupted, "at": row.at,
    }


def script_key(row):
    body = row.response_body
    return row.url, body.state, body.text


def catalog(rows, references, scope):
    routes = {}
    for row in rows:
        path = observed_route_path(row)
        if path is None:
            continue
        key = (path, row.method)
        group = routes.setdefault(key, {
            "path": path, "method": row.method, "records": [], "sources": set(),
        })
        group["records"].append(record_summary(row))
        group["sources"].add("HTTP")
    scope_refs = [ref for ref in references if ref["origin"] == scope and ref["path"]
                  and DYNAMIC not in ref["path"] and not is_static_path(ref["path"])]
    for ref in scope_refs:
        if ref["kind"] not in {"CALL", "NAVIGATION"}:
            continue
        key = (ref["path"], ref["method"] or "")
        group = routes.setdefault(key, {
            "path": key[0], "method": key[1] or None, "records": [], "sources": set(),
        })
        group["sources"].add(ref["kind"])
    groups_by_path = defaultdict(list)
    for group in routes.values():
        groups_by_path[group["path"]].append(group)
    for path in {ref["path"] for ref in scope_refs if ref["kind"] == "STRING"}:
        if path in groups_by_path:
            for group in groups_by_path[path]:
                group["sources"].add("STRING")
        else:
            routes[path, ""] = {"path": path, "method": None, "records": [], "sources": {"STRING"}}
    for group in routes.values():
        group["sources"] = sorted(group["sources"])
        group["records"].sort(key=lambda row: row["at"], reverse=True)
    return sorted(routes.values(), key=lambda item: (item["path"].casefold(), item["method"] or ""))


_IGNORED_SCHEMES = ("#", "javascript:", "mailto:", "tel:", "data:", "blob:")
_SCRIPT_TYPES = {"", "text/javascript", "application/javascript", "application/ecmascript", "text/ecmascript", "module"}


def is_html_document(row):
    body = getattr(row, "response_body", None)
    if not body or not body.text or body.state not in {"available", "truncated"}:
        return False
    media = (getattr(row, "media", "") or "").lower()
    return getattr(row, "resource", "") == "Document" or media.startswith("text/html")


class _DocumentParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms = []
        self.links = []
        self.scripts = []
        self._current_form = None
        self._in_script = False
        self._script_pos = (1, 1)
        self._script_buf = []

    def handle_starttag(self, tag, attrs):
        name = tag.lower()
        attr = {k.lower(): (v or "") for k, v in attrs if k}
        line, col = self.getpos()
        if name == "form":
            action = attr.get("action", "").strip()
            if action and not action.lower().startswith(_IGNORED_SCHEMES):
                method = attr.get("method", "GET").strip().upper() or "GET"
                form = {
                    "action": action,
                    "method": method if method in HTTP_METHODS else "GET",
                    "line": line,
                    "col": col + 1,
                    "fields": set(),
                }
                self.forms.append(form)
                self._current_form = form
            else:
                self._current_form = None
        elif name in {"input", "select", "textarea", "button"} and self._current_form is not None:
            field_name = attr.get("name", "").strip()
            if field_name:
                self._current_form["fields"].add(field_name)
        elif name == "a":
            href = attr.get("href", "").strip()
            if href and not href.lower().startswith(_IGNORED_SCHEMES):
                self.links.append((href, line, col + 1))
        elif name == "script" and "src" not in attr:
            script_type = attr.get("type", "").split(";", 1)[0].strip().lower()
            if script_type in _SCRIPT_TYPES:
                self._in_script = True
                self._script_pos = (line, col + 1)
                self._script_buf = []

    def handle_endtag(self, tag):
        name = tag.lower()
        if name == "form":
            self._current_form = None
        elif name == "script" and self._in_script:
            self._in_script = False
            code = "".join(self._script_buf)
            if code.strip():
                self.scripts.append((self._script_pos[0], self._script_pos[1], code))
            self._script_buf = []

    def handle_data(self, data):
        if self._in_script:
            self._script_buf.append(data)


def analyze_html_document(row):
    if not is_html_document(row):
        return []
    parser_inst = _DocumentParser()
    try:
        parser_inst.feed(row.response_body.text)
        parser_inst.close()
    except Exception:
        return []
    doc_url = urlsplit(row.url)._replace(query="", fragment="").geturl()
    references = []
    for form in parser_inst.forms:
        action = form["action"]
        method = form["method"]
        address = url_reference(doc_url, action, known_call=True)
        if address and address[1]:
            field_names = sorted(form["fields"])
            fields = [{
                "kind": "query" if method == "GET" else "폼 본문",
                "names": field_names,
                "source": "HTML 폼",
            }] if field_names else []
            references.append({
                "asset": str(row.id), "url": row.url, "line": form["line"], "column": form["col"],
                "kind": "CALL", "method": method, "target": action,
                "origin": address[0], "path": address[1], "dynamic": False, "fields": fields,
            })
    for href, line, col in parser_inst.links:
        address = url_reference(doc_url, href, known_call=False)
        if address and address[1] and not is_static_path(address[1]):
            references.append({
                "asset": str(row.id), "url": row.url, "line": line, "column": col,
                "kind": "NAVIGATION", "method": None, "target": href,
                "origin": address[0], "path": address[1], "dynamic": False, "fields": [],
            })
    for start_line, _start_col, code in parser_inst.scripts:
        parsed = parse_asset(code, None)
        if parsed.get("status") != "OK":
            continue
        analyzed = analyze_asset(row, [doc_url], parsed)
        for ref in analyzed.get("references", []):
            ref["line"] = start_line + ref["line"] - 1
            references.append(ref)
    return references
