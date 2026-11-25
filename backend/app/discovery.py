"""Gori 목록을 브라우저에 표시하고, 승인한 프로젝트를 로컬 지도에 연결한다."""

import json
from dataclasses import replace
from pathlib import Path
from tempfile import NamedTemporaryFile

from .gori import list_projects, read_project
from .settings import Project
from .sync import digest
from .url_filter import approved_origin


class Discovery:
    def __init__(self, folder, configured, executable="gori", interval=None):
        self.folder = folder / "gori-projects"
        self.configured = configured
        self.executable = executable
        self.interval = interval
        self.sources = {}
        self.profiles = self.folder / "scopes.json"
        self.site_lists = {}

    def refresh(self):
        configured_paths = {p.source: pid for pid, p in self.configured.items()}
        sources = {}
        for row in list_projects(self.executable):
            source = Path(row["db_path"])
            if not source.is_absolute():
                raise RuntimeError("Gori 프로젝트 목록에 절대 DB 경로가 필요합니다.")
            source = source.resolve()
            pid = configured_paths.get(source, "gori-" + digest(row["id"])[:32])
            if pid in sources or (pid in self.configured and source not in configured_paths):
                raise RuntimeError("Gori 프로젝트 식별자가 중복됩니다.")
            sources[pid] = (source, row["name"])
        return sources

    def sites(self, pid):
        if pid in self.configured:
            return {"origins": sorted(self.configured[pid].origins), "limited": False}
        source, _ = self.sources[pid]
        if not source.is_file():
            return {"origins": [], "limited": False}
        if source not in self.site_lists:
            limit = 10000
            scope = read_project(source, "project scope", executable=self.executable)
            if not isinstance(scope, dict) or type(scope.get("enabled")) is not bool:
                raise RuntimeError("Gori 범위 설정을 읽을 수 없습니다.")
            flags = ("--in-scope",) if scope["enabled"] else ()
            rows = read_project(
                source, "sitemap", *flags, "--hide-static", f"--limit={limit}",
                executable=self.executable,
            )
            try:
                if not isinstance(rows, list):
                    raise ValueError
                self.site_lists[source] = {
                    "origins": sorted({approved_origin(row["origin"]) for row in rows}),
                    "limited": sum(int(row["endpoints"]) for row in rows) >= limit,
                }
            except (TypeError, KeyError, ValueError):
                raise RuntimeError("Gori 사이트맵 응답을 해석할 수 없습니다.") from None
        return self.site_lists[source]

    def read_scopes(self):
        try:
            return json.loads(self.profiles.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}

    def approved(self, pid, scopes):
        profile = scopes.get(pid)
        if isinstance(profile, dict) and profile.get("source") == str(self.sources[pid][0]):
            origins = profile.get("origins")
            if isinstance(origins, list) and all(isinstance(value, str) for value in origins):
                return origins
        return []

    def listing(self, projects, selection=False):
        scopes = (
            self.read_scopes()
            if not selection and self.sources.keys() - self.configured.keys()
            else {}
        )
        labels = {source: name for source, name in self.sources.values()}
        items = [
            {"id": pid, "name": labels.get(p.source, pid),
             "state": "ready" if pid in projects else "scope", "editable": False}
            for pid, p in self.configured.items()
        ]
        for pid, (source, name) in self.sources.items():
            if pid in self.configured:
                continue
            approved = self.approved(pid, scopes)
            state = "open" if approved and not selection else "scope"
            if pid in projects:
                state = "ready"
            if not source.is_file():
                state = "empty"
            items.append(
                {"id": pid, "name": name, "state": state, "editable": not selection,
                 "origins": approved if not selection else []}
            )
        return items

    def prepare(self, pid, origins, selection=False):
        configured = self.configured.get(pid)
        source = configured.source if configured else self.sources[pid][0]
        if not configured and not source.is_file():
            raise ValueError("Gori에서 이 프로젝트에 요청을 먼저 기록하세요.")
        scopes = {} if selection else self.read_scopes()
        try:
            allowed = sorted(set(map(approved_origin, origins if selection else origins or self.approved(pid, scopes))))
        except ValueError:
            raise ValueError("http:// 또는 https://로 시작하는 사이트 Origin을 입력하세요.") from None
        if not allowed:
            raise ValueError("지도로 볼 사이트를 하나 이상 선택하세요.")
        if selection and set(allowed) - set(self.sites(pid)["origins"]):
            raise ValueError("현재 사이트 목록에서 범위를 다시 선택하세요.")
        # 수집 범위 변경 시 이전 범위의 지도 DB를 현재 프로젝트에 연결하지 않는다.
        version = digest(str(source), allowed)
        if configured:
            if set(allowed) == configured.origins:
                return replace(
                    configured, gori_executable=self.executable,
                    interval=self.interval or configured.interval,
                ), scopes
            version = digest(version, sorted(configured.words), sorted(configured.sources),
                             sorted(configured.unmasked_paths), configured.generation)
        db = self.folder / pid / (version + ".sqlite3")
        inputs = {path for path, _ in self.sources.values()} | {p.source for p in self.configured.values()}
        if db.resolve() in inputs:
            raise ValueError("Gori 원본과 지도 DB 경로가 겹칩니다.")
        if configured:
            return replace(
                configured, db=db, origins=frozenset(allowed), gori_executable=self.executable,
                interval=self.interval or configured.interval,
            ), scopes
        project = Project(
            id=pid, source=source, db=db, origins=frozenset(allowed),
            words=frozenset(), sources=frozenset({"proxy"}), interval=self.interval or 60,
            reconcile=300, cap=64000, scan=False, generation=1, groups={},
            gori_executable=self.executable,
        )
        scopes[pid] = {"source": str(source), "origins": allowed}
        return project, scopes

    def save(self, scopes):
        self.folder.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.folder, mode="w", encoding="utf-8", delete=False) as handle:
            temp = Path(handle.name)
            json.dump(scopes, handle, ensure_ascii=False)
        try:
            temp.replace(self.profiles)
        finally:
            temp.unlink(missing_ok=True)
