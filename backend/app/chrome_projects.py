"""Store each Chrome project in its own directory beside the launcher."""

import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unicodedata import normalize
from uuid import uuid4

from .chrome_store import DEFAULT_PROJECT, ChromeStore

PROJECTS_DIR = Path(__file__).resolve().parents[2] / "projects"
DATABASE_NAME = "chrome-map.sqlite3"
WINDOWS_RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.I)


def folder_name(name):
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", normalize("NFC", name)).strip(" .")
    if WINDOWS_RESERVED.match(safe):
        safe = "_" + safe
    return safe[:55].rstrip(" .") or "project"


class ChromeProjects:
    def __init__(self, root, legacy):
        self.root = root
        self.legacy = legacy
        self.ready = False
        self.opened = {}

    @contextmanager
    def locked(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        state = self.root / ".chrome-projects.sqlite3"
        with closing(sqlite3.connect(state, timeout=30)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS migrated(source TEXT PRIMARY KEY)")
            if not self.ready:
                self.initialize(db)
            yield
        self.ready = True

    def entries(self):
        for folder in sorted(self.root.iterdir()):
            if folder.name.startswith(".") or folder.is_symlink() or not folder.is_dir():
                continue
            path = folder / DATABASE_NAME
            if path.is_symlink() or not path.is_file():
                continue
            if path not in self.opened:
                self.opened[path] = ChromeStore(path, seed=False, create=False)
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                project = db.execute("SELECT id,name FROM chrome_projects").fetchone()
            if project is not None:
                yield {"id": project[0], "name": project[1]}, self.opened[path]

    def initialize(self, state):
        source = str(self.legacy)
        if self.legacy.is_file() and not state.execute("SELECT 1 FROM migrated WHERE source=?", (source,)).fetchone():
            self.migrate(source, list(self.entries()))
            state.execute("INSERT INTO migrated VALUES (?)", (source,))
        elif not state.execute("SELECT 1 FROM migrated LIMIT 1").fetchone() and not list(self.entries()):
            self.publish({"id": DEFAULT_PROJECT, "name": "기본 프로젝트"})
        state.execute("INSERT OR IGNORE INTO migrated VALUES ('@initialized')")

    def migrate(self, source, entries):
        with TemporaryDirectory(prefix=".chrome-import-", dir=self.root) as working:
            snapshot = Path(working) / DATABASE_NAME
            with closing(sqlite3.connect(self.legacy.as_uri() + "?mode=ro", uri=True)) as original, \
                    closing(sqlite3.connect(snapshot)) as copy:
                original.backup(copy)
            legacy = ChromeStore(snapshot)
            existing = {project["id"]: store for project, store in entries}
            for project in legacy.projects():
                current = existing.get(project["id"])
                if current:
                    with current.database() as db:
                        if db.execute("SELECT 1 FROM chrome_import WHERE source=?", (source,)).fetchone():
                            continue
                    raise sqlite3.IntegrityError("기존 Chrome 프로젝트 ID와 충돌합니다.")
                self.publish(project, snapshot, source)

    def publish(self, project, snapshot=None, source=None):
        name = folder_name(project["name"])
        used = {entry.name.casefold() for entry in self.root.iterdir()}
        target = self.root / name
        copy = 2
        while target.name.casefold() in used:
            target = self.root / f"{name}-{copy}"
            copy += 1
        with TemporaryDirectory(prefix=".chrome-project-", dir=self.root) as working:
            staged = Path(working) / "data"
            staged.mkdir(mode=0o700)
            store = ChromeStore(staged / DATABASE_NAME, seed=False)
            with store.database(write=True) as db:
                if snapshot is not None:
                    db.execute("ATTACH DATABASE ? AS prior", (str(snapshot),))
                db.execute("INSERT INTO chrome_projects VALUES (?,?)", (project["id"], project["name"]))
                if snapshot is not None:
                    self.copy_project(db, project["id"])
                    db.execute("INSERT INTO chrome_import VALUES (?)", (source,))
            staged.rename(target)

    @staticmethod
    def copy_project(db, project):
        db.execute("INSERT INTO chrome_sites SELECT id,origin,revision,project FROM prior.chrome_sites WHERE project=?",
                   (project,))
        for table in ("chrome_routes", "chrome_script_bodies", "chrome_scripts", "chrome_records",
                      "chrome_privacy_scans", "chrome_secret_scans", "chrome_privacy_cache"):
            # Records refer to routes. Copy routes first and keep the original IDs.
            db.execute(f"INSERT INTO {table} SELECT * FROM prior.{table} WHERE site IN (SELECT id FROM chrome_sites)")
        for table in ("chrome_sources", "chrome_statuses", "chrome_locations", "chrome_reviews", "chrome_runtime_links"):
            db.execute(f"INSERT INTO {table} SELECT * FROM prior.{table} WHERE route IN (SELECT id FROM chrome_routes)")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise sqlite3.IntegrityError("Chrome 프로젝트 이관 검증에 실패했습니다.")

    def projects(self):
        return sorted((project for project, _ in self.stores()), key=lambda project: project["name"])

    def create_project(self, name):
        name = name.strip()
        if not name:
            raise ValueError("프로젝트 이름을 입력하세요.")
        with self.locked():
            if any(project["name"] == name for project, _ in self.entries()):
                raise ValueError("같은 이름의 프로젝트가 있습니다.")
            project = {"id": uuid4().hex, "name": name}
            self.publish(project)
            return project

    def delete_project(self, project):
        with self.locked():
            for entry, store in self.entries():
                if entry["id"] == project:
                    if store.delete_project(project):
                        store.path.unlink()
                        self.opened.pop(store.path, None)
                        # A project folder may also contain a user's own files.
                        if not any(store.path.parent.iterdir()):
                            store.path.parent.rmdir()
                        return True
            return False

    def stores(self):
        if not self.ready:
            with self.locked():
                return list(self.entries())
        return list(self.entries())

    def project(self, project):
        return next((store for entry, store in self.stores() if entry["id"] == project), None)

    def site(self, site):
        return next((store for _, store in self.stores() if store.has_site(site)), None)

    def sites(self):
        return sorted((site for _, store in self.stores() for site in store.sites()), key=lambda site: site["origin"])
