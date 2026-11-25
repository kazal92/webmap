"""Gori의 원본 URL에서 경로만 읽어 로컬 화면 표시에 사용한다."""

import json
import re
from collections import defaultdict
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

from .settings import origin
from .store import connect
from .sync import PARAMETER_LOCATIONS, parameter_endpoint

REFRESH_SECONDS = 15
UNKNOWN_PATH = "경로 미확인"
INTERNAL_PATH = re.compile(r"\{masked(?:-[0-9a-f]{20})?\}")


class PathDisplay:
    def __init__(self, project, gori):
        self.project = project
        self.gori = gori
        self.paths = {}
        self.expires = 0
        self.revision = None
        self.parameters = {}
        self.parameters_expire = 0
        self.lock = Lock()

    def read(self):
        if not self.project.show_raw_paths:
            return {}
        with self.lock:
            with connect(self.project) as db:
                revision = db.execute(
                    "SELECT v FROM meta WHERE k='capture_revision'"
                ).fetchone()
            revision = revision[0] if revision else "0"
            if revision != self.revision or monotonic() >= self.expires:
                self.paths = self.collect()
                self.expires = monotonic() + REFRESH_SECONDS
                self.revision = revision
            return self.paths

    def invalidate(self):
        if self.project.show_raw_paths:
            with self.lock:
                self.paths = {}
                self.expires = 0
                self.parameters_expire = 0

    def read_parameters(self):
        """근거 Flow에 해당하는 이름만 표시용으로 잠시 보관한다."""
        p = self.project
        if not p.show_raw_paths or not p.source.is_file():
            return {}
        with self.lock:
            if monotonic() >= self.parameters_expire:
                self.parameters = self.collect_parameters()
                self.parameters_expire = monotonic() + REFRESH_SECONDS
            return self.parameters

    def collect_parameters(self):
        try:
            rows = self.gori.parameter_metadata()
        except (AttributeError, KeyError, TypeError, RuntimeError):
            return {}
        if not isinstance(rows, list):
            return {}
        result = defaultdict(set)
        with connect(self.project) as db:
            secret, *_ = db.execute("SELECT v FROM meta WHERE k='path_key'").fetchone()
            for row in rows:
                try:
                    name = row["name"]
                    loc = PARAMETER_LOCATIONS.get(row["location"])
                    if loc and isinstance(name, str) and 0 < len(name) <= 128 and all(
                        ch.isalnum() or ch in "_-.[]:" for ch in name
                    ):
                        if ep := parameter_endpoint(db, self.project, secret, row):
                            result[ep].add((loc, name))
                except (KeyError, ValueError, TypeError):
                    continue
        return result

    def collect(self):
        p = self.project
        if not p.source.is_file():
            return {}
        with connect(p) as db:
            secret, *_ = db.execute("SELECT v FROM meta WHERE k='path_key'").fetchone()
        paths = {}

        def remember(url):
            try:
                uri = urlsplit(url)
                org = origin(url)
            except (ValueError, TypeError):
                return
            if org in p.origins and uri.path.startswith("/"):
                paths[org, p.path(uri.path, secret)] = uri.path

        try:
            for row in self.gori.history(p.cap):
                if isinstance(row, dict) and row.get("source") in p.sources:
                    remember(row.get("url"))
        except RuntimeError:
            pass  # 원본을 확인할 수 없는 경로는 화면에서 미확인으로 표시한다.
        try:
            for row in self.gori.javascript_references():
                if isinstance(row, dict):
                    remember(row.get("url"))
                    remember(row.get("source_url"))
        except (AttributeError, RuntimeError):
            pass
        return paths


def shown(paths, org, path):
    return paths.get((org, path), path_label(path))


def path_label(value):
    return UNKNOWN_PATH if isinstance(value, str) and INTERNAL_PATH.search(value) else value


def shown_location(paths, value):
    """변경 이력의 URL이나 Origin 없는 경로를 화면용으로 해석한다."""
    if not isinstance(value, str):
        return value
    if value.startswith(("http://", "https://")):
        try:
            uri = urlsplit(value)
            org = origin(value)
        except ValueError:
            return UNKNOWN_PATH
        path = shown(paths, org, uri.path)
        return path if path == UNKNOWN_PATH else org + path
    if value.startswith("/") and INTERNAL_PATH.search(value):
        candidates = {raw for (_, stored), raw in paths.items() if stored == value}
        if len(candidates) == 1:
            return candidates.pop()
    return path_label(value)


def shown_label(paths, org, label):
    method, _, path = label.partition(" ")
    return f"{method} {shown(paths, org, path)}" if path else label


def search_aliases(paths, query):
    return json.dumps(
        [
            [org, masked]
            for (org, masked), raw in paths.items()
            if query and query in raw
        ]
    )


def show_reference_paths(paths, ref):
    ref["path"] = shown(paths, ref["origin"], ref["path"])
    for item in ref["evidence"] + ref["previous_evidence"]:
        show_asset_path(paths, item)
    return ref


def show_asset_path(paths, item):
    if item.get("asset_origin"):
        item["file"] = shown(paths, item["asset_origin"], item["file"])
    elif item.get("file"):
        item["file"] = shown_location(paths, item["file"])
