"""Gori의 원본 URL에서 경로만 읽어 로컬 화면 표시에 사용한다."""

import json
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

from .settings import origin
from .store import connect

REFRESH_SECONDS = 15


class PathDisplay:
    def __init__(self, project, gori):
        self.project = project
        self.gori = gori
        self.paths = {}
        self.expires = 0
        self.revision = None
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
            pass  # Gori를 읽을 수 없으면 DB의 마스킹된 경로를 표시한다.
        try:
            for row in self.gori.javascript_references():
                if isinstance(row, dict):
                    remember(row.get("url"))
                    remember(row.get("source_url"))
        except (AttributeError, RuntimeError):
            pass
        return paths


def shown(paths, org, path):
    return paths.get((org, path), path)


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
    elif paths and item.get("file", "").startswith(("http://", "https://")):
        uri = urlsplit(item["file"])
        org = origin(item["file"])
        item["file"] = org + shown(paths, org, uri.path)
