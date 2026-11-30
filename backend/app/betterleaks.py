"""Read Betterleaks findings from locally supplied text."""

import bisect
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.request import urlopen

ENTITY = "SECRET_CANDIDATE"
FINDINGS_EXIT_CODE = 23
VERSION = re.compile(r"betterleaks version (1\.\d+\.\d+)\s*", re.ASCII)
INSTALL_VERSION = "1.10.1"
RELEASE = "https://github.com/betterleaks/betterleaks/releases/download/v" + INSTALL_VERSION
MAX_RELEASE_BYTES = 20 * 1024 * 1024
RELEASE_ASSETS = {
    ("Windows", "x64"): ("windows_x64.zip", "53d4b37635a999992fb8e1d79f8215279315cbb3b4139314289b69407e79143d"),
    ("Windows", "arm64"): ("windows_arm64.zip", "f93d26dfc7b939f967c74e3f908b44faec1b1cb6ffb29c75c0a1d7e713ab8f70"),
    ("Linux", "x64"): ("linux_x64.tar.gz", "c174b42d7aa60caf58c0c3e555c0e4bed01fe6b0d99a412bce777b5af4ce913e"),
    ("Linux", "arm64"): ("linux_arm64.tar.gz", "62a63199f9f61a6b5e5a6f58f048493db20fbc8c770014f4d903a4d97886e1bf"),
}


@dataclass(frozen=True)
class Scanner:
    path: str
    version: str

    @property
    def key(self):
        return self.version + "/1"


def scanner_environment():
    return {key: value for key, value in os.environ.items()
            if not key.upper().startswith(("BETTERLEAKS_", "GITLEAKS_"))}


@lru_cache(maxsize=4)
def identify(path, mtime, size):
    try:
        result = subprocess.run(
            [path, "--version"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env=scanner_environment(), timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = VERSION.fullmatch(result.stdout.decode("ascii", errors="replace"))
    if result.returncode == 0 and match and tuple(map(int, match[1].split("."))) >= (1, 10, 1):
        return Scanner(path, match[1])
    return None


def installation_asset():
    machine = platform.machine().casefold()
    architecture = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64"}.get(machine, machine)
    return RELEASE_ASSETS.get((platform.system(), architecture))


def managed_executable(config):
    name = "betterleaks.exe" if os.name == "nt" else "betterleaks"
    return Path(config).resolve().parent / "tools" / "betterleaks" / INSTALL_VERSION / name


def probe(executable):
    try:
        path = Path(executable).resolve()
        stat = path.stat()
    except OSError:
        return "unavailable", None
    scanner = identify(str(path), stat.st_mtime_ns, stat.st_size)
    return ("ready", scanner) if scanner else ("unsupported", None)


def discover(managed=None):
    managed_status = probe(managed) if managed and managed.is_file() else ("missing", None)
    if managed_status[1]:
        return managed_status
    executable = shutil.which("betterleaks")
    return probe(executable) if executable else managed_status


def install(managed):
    asset = installation_asset()
    if asset is None:
        raise ValueError("현재 서버 환경은 Betterleaks 버튼 설치를 지원하지 않습니다.")
    suffix, expected = asset
    url = f"{RELEASE}/betterleaks_{INSTALL_VERSION}_{suffix}"
    with urlopen(url, timeout=20) as reply:
        archive = reply.read(MAX_RELEASE_BYTES + 1)
    if len(archive) > MAX_RELEASE_BYTES or hashlib.sha256(archive).hexdigest() != expected:
        raise ValueError("Betterleaks 다운로드 파일의 체크섬이 올바르지 않습니다.")
    managed.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="install-", dir=managed.parent) as temporary:
        staged = Path(temporary) / managed.name
        try:
            if suffix.endswith(".zip"):
                with zipfile.ZipFile(io.BytesIO(archive)) as package, package.open(managed.name) as source:
                    staged.write_bytes(source.read())
            else:
                with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as package:
                    member = package.getmember(managed.name)
                    if not member.isfile():
                        raise ValueError("Betterleaks 실행 파일 형식이 올바르지 않습니다.")
                    with package.extractfile(member) as source:
                        staged.write_bytes(source.read())
        except (KeyError, tarfile.TarError, zipfile.BadZipFile) as error:
            raise ValueError("Betterleaks 실행 파일을 압축 파일에서 열 수 없습니다.") from error
        staged.chmod(0o700)
        _, scanner = probe(staged)
        if scanner is None or scanner.version != INSTALL_VERSION:
            raise ValueError("설치한 Betterleaks를 실행할 수 없습니다.")
        staged.replace(managed)


def read_report(scanner, data):
    with tempfile.TemporaryDirectory(prefix="webmap-betterleaks-") as cwd:
        result = subprocess.run(
            [scanner.path, "stdin", "--report-format=json", "--report-path=-", "--no-banner",
             "--no-color", "--log-level=error", "--exit-code=" + str(FINDINGS_EXIT_CODE),
             "--validation=false", "--ignore-gitleaks-allow"],
            input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=cwd, env=scanner_environment(), timeout=15,
        )
    if result.returncode not in (0, FINDINGS_EXIT_CODE):
        raise ValueError("Betterleaks scan failed")
    findings = json.loads(result.stdout)
    if not isinstance(findings, list) or any(not isinstance(finding, dict) for finding in findings):
        raise ValueError("Invalid Betterleaks report")
    return findings


def reported_range(hit, line_offsets):
    line, end_line = hit.get("StartLine"), hit.get("EndLine")
    column, end_column = hit.get("StartColumn"), hit.get("EndColumn")
    if any(type(value) is not int or value < 1 for value in (line, end_line, column, end_column)):
        return None
    if not line <= end_line < len(line_offsets):
        return None
    start = line_offsets[line - 1] + column - 1
    end = line_offsets[end_line - 1] + end_column
    return (start, end) if start < line_offsets[line] and start < end <= line_offsets[end_line] else None


def locate_secret(data, token, start, end):
    position = data.find(token, start, end)
    if token and position >= 0 and data.find(token, position + 1, end) < 0:
        return position, position + len(token), True
    return start, end, False


def report_locations(data, hits):
    lines = [0, *(match.end() for match in re.finditer(b"\n", data)), len(data)]
    groups = defaultdict(list)
    unresolved = 0
    for hit in hits:
        rule, match, secret = (hit.get(key) for key in ("RuleID", "Match", "Secret"))
        line, last = hit.get("StartLine"), hit.get("EndLine")
        if (not all(isinstance(value, str) for value in (rule, match, secret))
                or not rule or not match or type(line) is not int or type(last) is not int
                or not 1 <= line <= last < len(lines)):
            unresolved += 1
            continue
        key = (rule, lines[line - 1], lines[last], match.encode("utf-8"), secret.encode("utf-8"))
        groups[key].append(reported_range(hit, lines))
    located = []
    for (rule, line_start, line_end, match, token), ranges in groups.items():
        confirmed = {region for region in ranges if region and data[slice(*region)] == match}
        missing = len(ranges) - len(confirmed)
        if missing:
            other = {(line_start + hit.start(), line_start + hit.end())
                     for hit in re.finditer(re.escape(match), data[line_start:line_end])} - confirmed
            if len(other) == missing:
                confirmed.update(other)
            else:
                unresolved += missing
        located.extend((rule, *locate_secret(data, token, start, end)) for start, end in sorted(confirmed))
    return unresolved, sorted(located, key=lambda item: (item[1], item[2], item[0]))


def scan(scanner, texts):
    if not texts:
        return "complete", []
    blobs = [text.encode("utf-8", errors="replace") for text in texts]
    starts = [0]
    for blob in blobs:
        starts.append(starts[-1] + len(blob) + 2)
    data = b"\n\n".join(blobs)
    try:
        hits = read_report(scanner, data)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return "error", []

    unresolved, locations = report_locations(data, hits)
    state = "partial" if unresolved else "complete"
    findings = []
    for rule, start, end, exact in locations:
        index = bisect.bisect_right(starts, start) - 1
        offset = starts[index]
        if end > offset + len(blobs[index]):
            state = "partial"
            continue
        try:
            first = len(data[offset:start].decode("utf-8"))
            length = len(data[start:end].decode("utf-8"))
        except UnicodeDecodeError:
            state = "partial"
            continue
        findings.append((index, first, first + length, rule, exact))
    return state, findings
