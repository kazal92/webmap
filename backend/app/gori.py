"""Gori의 로컬 조회 명령만 호출한다."""

import json
import subprocess
from functools import cached_property


def list_projects(executable="gori"):
    try:
        result = subprocess.run(
            [executable, "run", "project", "list", "--all", "--format=json"],
            capture_output=True, timeout=10, check=True,
        )
        rows = json.loads(result.stdout)
        if not isinstance(rows, list) or any(
            not isinstance(row, dict)
            or any(not isinstance(row.get(key), str) or not row[key] for key in ("id", "name", "db_path"))
            for row in rows
        ):
            raise ValueError
        return rows
    except FileNotFoundError:
        raise RuntimeError("Gori 실행 파일을 찾을 수 없습니다. 설치 경로를 PATH에서 확인하세요.") from None
    except (OSError, ValueError, subprocess.SubprocessError):
        raise RuntimeError("Gori 프로젝트 목록을 읽지 못했습니다. 설치된 Gori 버전과 실행 상태를 확인하세요.") from None


def read_project(source, command, *options, lines=False, executable="gori"):
    fmt = "jsonl" if lines else "openapi" if command == "sitemap export" else "json"
    args = [executable, "run", *command.split(), f"--db={source}", *options, f"--format={fmt}"]
    try:
        result = subprocess.run(args, capture_output=True, timeout=90, check=True)
        if lines:
            return [json.loads(line) for line in result.stdout.splitlines()]
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise RuntimeError(f"Gori {command} 조회 실패") from None


class Gori:
    def __init__(self, config):
        self.config = config
        self.executable = getattr(config, "gori_executable", "gori")

    def read(self, command, *options, lines=False):
        return read_project(
            self.config.source, command, *options, lines=lines,
            executable=self.executable,
        )

    @cached_property
    def supports_since(self):
        try:
            help_output = subprocess.check_output(
                [self.executable, "run", "history", "--help"], timeout=10
            )
        except (OSError, subprocess.SubprocessError):
            raise RuntimeError("Gori History 기능 확인 실패") from None
        return b"--since=ID" in help_output and b"--before-id=ID" in help_output

    def history_since(self, cursor, limit):
        return self.read("history", f"--since={cursor}", f"--limit={limit}", lines=True)

    def history_at(self, fid):
        rows = self.read("history", f"--before-id={fid + 1}", "--limit=1", lines=True)
        return rows[0] if rows and rows[0]["id"] == fid else None

    def lookup_flow(self, fid):
        if self.supports_since:
            return self.history_at(fid)
        return next(
            (row for row in self.history(self.config.cap) if row["id"] == fid), None
        )

    def history(self, limit):
        return self.read("history", f"--limit={limit}", lines=True)

    def javascript_references(self):
        return self.read("sitemap js", "--in-scope", "--all")

    def parameter_metadata(self):
        scope = self.read("project scope")
        scoped = ("--in-scope",) if scope["enabled"] else ()
        return self.read("sitemap params", *scoped, "--samples=1")

    def javascript_capture(self, fid, limit):
        return self.read("show", str(fid), "--response-only", f"--max-body={limit}")

    def sourcemap_candidates(self, path):
        return self.read("history", "--query=path:" + path, "--limit=25", lines=True)

    def asset_digest(self, fid):
        import hashlib

        body = self.read("show", str(fid), "--max-body=65536")["response"].get(
            "body", {}
        )
        if body.get("encoding") == "text" and body.get("truncated") is False:
            return hashlib.sha256(body["text"].encode()).hexdigest()
        return None

    def supplements(self):
        params = self.read("sitemap params", "--in-scope", "--samples=1")
        options = ["--scan"] if self.config.scan else []
        refs = (
            self.read("sitemap js", "--in-scope", "--all", *options)
            if options
            else self.javascript_references()
        )
        sitemap = self.read("sitemap", "--in-scope")
        try:
            export = self.read("sitemap export", "--in-scope")
        except RuntimeError:
            export = None  # 참고 자료 실패는 상태 화면에 표시한다.
        if not all(isinstance(x, list) for x in (params, refs, sitemap)) or (
            export is not None and export.get("openapi") != "3.0.3"
        ):
            raise ValueError("지원하지 않는 Gori 출력")
        return params, refs, sitemap, export
