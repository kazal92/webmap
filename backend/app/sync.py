import hashlib
import json
import secrets
import sqlite3
import time
from collections import Counter
from datetime import UTC, datetime
from threading import Lock
from urllib.parse import parse_qsl, urlsplit

from .gori import Gori
from .observed_schema import update_samples
from .reconcile import comparison
from .resources import is_static_path
from .settings import origin
from .store import bump, connect, event, init, put

PARAMETER_LOCATIONS = {
    "path": "path",
    "query": "query",
    "form": "form",
    "multipart": "multipart",
    "json": "json",
    "header": "headers",
    "headers": "headers",
    "cookie": "cookies",
    "cookies": "cookies",
}
HTTP_METHODS = {
    "GET",
    "POST",
    "PUT",
    "PATCH",
    "DELETE",
    "HEAD",
    "OPTIONS",
    "TRACE",
    "CONNECT",
}


def digest(*values):
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def utc(value):
    return datetime.fromisoformat(value).astimezone(UTC).isoformat()


def identity(row):
    return digest(row["id"], row["created_at"], row["source"], row["method"])


def parameter(db, ep, location, name, source):
    if (location := PARAMETER_LOCATIONS.get(location)) is None:
        return
    if name:
        added = db.execute(
            "INSERT OR IGNORE INTO parameters VALUES(?,?,?)", (ep, location, name)
        ).rowcount
        changed = db.execute(
            "INSERT OR IGNORE INTO parameter_sources VALUES(?,?,?,?)",
            (ep, location, name, source),
        ).rowcount
        if added:
            event(db, "PARAMETER_ADDED", ep, location + "." + name)
    else:
        changed = db.execute(
            "INSERT OR IGNORE INTO parameter_filters VALUES(?,?,?)",
            (ep, location, source),
        ).rowcount
    if changed:
        bump(db, "map_revision")


def route_observation(p, r):
    try:
        u = urlsplit(r["url"])
        org = origin(r["url"])
    except ValueError:
        return None, None, "invalid_url"
    if org not in p.origins:
        return org, u, "out_of_scope"
    if r["source"] not in p.sources:
        return org, u, "other_source"
    if is_static_path(u.path):
        return org, u, "static"
    if r["method"] not in HTTP_METHODS:
        return org, u, "other_method"
    return org, u, None


def observe(db, p, gen, r, secret):
    org, u, exclusion = route_observation(p, r)
    if exclusion:
        return exclusion
    method = r["method"]
    path = p.path(u.path, secret)
    known = db.execute(
        "SELECT 1 FROM endpoints WHERE origin=? AND method=? AND path=?",
        (org, method, path),
    ).fetchone()
    stamp = utc(r["created_at_iso"])
    status = r["status"]
    if status is not None and (type(status) is not int or not 100 <= status <= 599):
        raise ValueError("상태 코드 오류")
    media = (r.get("content_type") or "").split(";")[0].lower().strip()
    if media not in {
        "application/json",
        "application/javascript",
        "application/ecmascript",
        "text/ecmascript",
        "text/javascript",
        "text/html",
        "text/plain",
        "text/css",
        "application/xml",
        "text/xml",
        "application/octet-stream",
        "application/pdf",
        "image/png",
        "image/jpeg",
        "application/x-www-form-urlencoded",
        "multipart/form-data",
    }:
        media = "other" if media else ""
    ep = db.execute(
        """INSERT INTO endpoints(origin,method,path,first_seen,last_seen) VALUES(?,?,?,?,?)
      ON CONFLICT(origin,method,path) DO UPDATE SET first_seen=min(first_seen,excluded.first_seen),
      last_seen=max(last_seen,excluded.last_seen) RETURNING id""",
        (org, method, path, stamp, stamp),
    ).fetchone()[0]
    candidate = p.candidate(u.path, path)
    if candidate:
        db.execute(
            "INSERT OR IGNORE INTO route_candidates VALUES(?,?)", (ep, candidate)
        )
    event(db, "ENDPOINT_ADDED", ep)
    old = db.execute(
        "SELECT ep,stamp,status,media,pending,missing FROM flows WHERE gen=? AND source=? AND fid=?",
        (gen, r["source"], r["id"]),
    ).fetchone()
    if old and (old["stamp"] != stamp or old["ep"] != ep):
        raise RuntimeError("Flow ID 재사용: generation 확인 필요")
    db.execute(
        """INSERT INTO flows VALUES(?,?,?,?,?,?,?,?,0) ON CONFLICT(gen,source,fid)
      DO UPDATE SET status=excluded.status,media=excluded.media,pending=excluded.pending,missing=0""",
        (
            gen,
            r["source"],
            r["id"],
            ep,
            stamp,
            status,
            media,
            int(r["state"] == "pending"),
        ),
    )
    if status is not None:
        event(db, "STATUS_FIRST_OBSERVED", ep, status)
    if media:
        event(db, "MEDIA_TYPE_CHANGED", ep, media)
    query_names = {key for key, _ in parse_qsl(u.query, keep_blank_values=True) if key}
    keys = sorted(key for key in query_names if p.key(key))
    db.execute(
        """INSERT INTO flow_match_keys VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(gen,source,fid) DO UPDATE SET query_keys=excluded.query_keys,path=excluded.path,
        stamp_ms=excluded.stamp_ms""",
        (
            gen,
            r["source"],
            r["id"],
            org,
            method,
            p.browser_path(u.path),
            int(datetime.fromisoformat(stamp).timestamp() * 1000),
            json.dumps(keys),
        ),
    )
    for key in keys:
        parameter(db, ep, "query", key, "HTTP_REQUEST")
    if len(keys) < len(query_names):
        parameter(db, ep, "query", None, "HTTP_REQUEST")
    if old:
        return (
            "updated"
            if tuple(old)[2:] != (status, media, int(r["state"] == "pending"), 0)
            else "existing"
        )
    return "repeat" if known else "new"


class Sync:
    def __init__(self, p, adapter=None):
        self.p = p
        self.gori = adapter or Gori(p)
        self.lock = Lock()
        init(p)
        # 범위 축소 후 이전 자료가 노출되지 않도록 다른 정책에는 새 프로젝트를 사용한다.
        policy = [str(p.source), sorted(p.origins), sorted(p.words), sorted(p.sources)]
        if p.unmasked_paths:
            policy.append(sorted(p.unmasked_paths))
        signature = digest(*policy)
        with connect(p) as db:
            meta = dict(db.execute("SELECT k,v FROM meta"))
            if meta.get("policy", signature) != signature:
                raise ValueError("범위 또는 원본 변경: 새 프로젝트 ID 필요")
            if "path_key" not in meta:
                put(db, "path_key", secrets.token_hex(32))
            put(db, "policy", signature)
            current = {
                r[0]: (r[1], r[2])
                for r in db.execute(
                    "SELECT path,version,label FROM route_overrides ORDER BY version"
                )
            }
            for path in current.keys() | p.groups.keys():
                version, previous = current.get(path, (0, None))
                label = p.groups.get(path)
                if label != previous:
                    db.execute(
                        "INSERT INTO route_overrides VALUES(?,?,?)",
                        (path, version + 1, label),
                    )
                    event(db, "ROUTE_GROUPING_CHANGED", path, version + 1)
                    bump(db, "map_revision")

    def run(self, manual=False):
        with self.lock:
            try:
                self.collect(manual)
            except (
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                OSError,
                RuntimeError,
                sqlite3.Error,
            ) as exc:
                # 원본 stdout, stderr, URL, 파싱 예외 문자열은 로그·API에 전달하지 않는다.
                reason = (
                    str(exc)
                    if isinstance(exc, RuntimeError)
                    else "데이터 계약 또는 저장 오류"
                )
                with connect(self.p) as db:
                    put(db, "error", reason)
                raise RuntimeError(reason) from None

    def collect(self, manual):
        p = self.p
        try:
            stat = p.source.stat()
        except FileNotFoundError:
            raise RuntimeError("설정한 Gori 프로젝트 DB를 찾을 수 없습니다.") from None
        except PermissionError:
            raise RuntimeError(
                "설정한 Gori 프로젝트 DB를 읽을 권한이 없습니다."
            ) from None
        fingerprint = f"{stat.st_dev}:{stat.st_ino}"
        counts = Counter()
        with connect(p) as db:
            db.execute("BEGIN IMMEDIATE")
            meta = dict(db.execute("SELECT k,v FROM meta"))
            oldgen = int(meta.get("generation", p.generation))
            if oldgen > p.generation or (
                p.generation == oldgen and meta.get("file", fingerprint) != fingerprint
            ):
                raise RuntimeError("원본 교체: generation 확인 필요")
            newgen = oldgen < p.generation
            if newgen:
                bump(db, "capture_revision")
            pending = db.execute(
                "SELECT 1 FROM flows WHERE gen=? AND pending=1 AND missing=0 LIMIT 1",
                (p.generation,),
            ).fetchone()
            reconcile = (
                manual
                or newgen
                or time.time() - float(meta.get("reconciled", 0)) >= p.reconcile
            )
            anchor = None if newgen else meta.get("anchor")
            cursor_mode = getattr(self.gori, "supports_since", False)
            previous_cursor_mode = meta.get("history_mode") == "since"
            if (
                cursor_mode
                and previous_cursor_mode
                and anchor
                and not reconcile
                and not pending
            ):
                current = self.gori.history_at(int(anchor))
                if current is not None:
                    if identity(current) != meta["anchor_hash"]:
                        raise RuntimeError("기준 Flow 변경: generation 확인 필요")
                    self.tail(db, meta, int(anchor), counts)
                    self.finish(db, p.generation, fingerprint, counts)
                    return
            if cursor_mode and not anchor and not pending:
                if newgen:
                    db.execute(
                        "DELETE FROM meta WHERE k IN ('anchor','anchor_hash','secondary_hash')"
                    )
                self.tail(db, meta, 0, counts)
                if reconcile:
                    self.reconcile(db, meta["path_key"])
                    put(db, "reconciled", time.time())
                self.finish(db, p.generation, fingerprint, counts)
                return
            limit = 1000
            while True:
                rows = self.gori.history(limit)
                if any(type(r["id"]) is not int for r in rows) or len(
                    {r["id"] for r in rows}
                ) != len(rows):
                    raise ValueError("ID 오류")
                full = len(rows) < limit
                found = next(
                    (i for i, r in enumerate(rows) if str(r["id"]) == anchor), None
                )
                if found is not None and identity(rows[found]) != meta["anchor_hash"]:
                    raise RuntimeError("기준 Flow 변경: generation 확인 필요")
                if full or (
                    found is not None
                    and not reconcile
                    and not pending
                    and not cursor_mode
                ):
                    break
                if limit >= p.cap:
                    raise RuntimeError("조회 한도 도달: max_rows 확인 필요")
                limit = min(p.cap, limit * 2)
            if (
                anchor
                and found is None
                and (
                    cursor_mode or not rows or max(r["id"] for r in rows) < int(anchor)
                )
            ):
                # 이전 기준점만 삭제된 경우, 직전 페이지의 다음 Flow로 연속성을 증명한다.
                previous = meta.get("secondary_hash")
                if not previous or not any(identity(r) == previous for r in rows):
                    raise RuntimeError("Flow ID 리셋 또는 삭제: generation 확인 필요")
            batch = rows if full else rows[: found + 1]
            for r in reversed(batch):
                counts[observe(db, p, p.generation, r, meta["path_key"])] += 1
            if full:
                present = {(r["source"], r["id"]) for r in rows}
                for r in db.execute(
                    "SELECT source,fid FROM flows WHERE gen=? AND missing=0",
                    (p.generation,),
                ).fetchall():
                    if tuple(r) not in present:
                        counts["missing"] += 1
                        db.execute(
                            "UPDATE flows SET missing=1 WHERE gen=? AND source=? AND fid=?",
                            (p.generation, *r),
                        )
                        event(
                            db,
                            "SOURCE_EVIDENCE_MISSING",
                            f"{p.generation}/{r[0]}/{r[1]}",
                        )
            if reconcile:
                self.reconcile(db, meta["path_key"])
                put(db, "reconciled", time.time())
            if cursor_mode:
                rows.sort(key=lambda row: row["id"], reverse=True)
            if rows:
                put(db, "anchor", rows[0]["id"])
                put(db, "anchor_hash", identity(rows[0]))
                put(db, "secondary_hash", identity(rows[1]) if len(rows) > 1 else "")
            elif newgen:
                db.execute("DELETE FROM meta WHERE k IN ('anchor','anchor_hash')")
            put(db, "history_mode", "since" if cursor_mode else "window")
            self.finish(db, p.generation, fingerprint, counts)

    def tail(self, db, meta, cursor, counts):
        limit = 1000
        accepted = 0
        previous_hash = meta.get("anchor_hash", "") if cursor else ""
        for _ in range(self.p.cap // limit + 1):
            page = self.gori.history_since(cursor, limit)
            if not page:
                break
            ids = [row["id"] for row in page]
            if (
                len(ids) > limit
                or any(type(fid) is not int for fid in ids)
                or any(a >= b for a, b in zip([cursor, *ids[:-1]], ids, strict=True))
            ):
                raise ValueError("Gori 커서 페이지 순서 오류")
            accepted += len(page)
            if accepted > self.p.cap:
                raise RuntimeError("조회 한도 도달: max_rows 확인 필요")
            for row in page:
                counts[
                    observe(db, self.p, self.p.generation, row, meta["path_key"])
                ] += 1
                secondary_hash, previous_hash = previous_hash, identity(row)
            cursor = ids[-1]
            put(db, "anchor", cursor)
            put(db, "anchor_hash", previous_hash)
            put(db, "secondary_hash", secondary_hash)
            if len(page) < limit:
                break
        else:
            raise RuntimeError("조회 한도 도달: max_rows 확인 필요")
        put(db, "history_mode", "since")

    @staticmethod
    def finish(db, generation, fingerprint, counts):
        put(db, "generation", generation)
        put(db, "file", fingerprint)
        put(db, "last_success", datetime.now(UTC).isoformat())
        put(db, "last_cycle", json.dumps(counts))
        if counts:
            put(db, "last_nonempty_cycle", json.dumps(counts))
        if any(counts[key] for key in ("new", "repeat", "updated", "missing")):
            bump(db, "capture_revision")
        put(db, "error", "")

    def reconcile(self, db, secret):
        p = self.p
        params, refs, sitemap, export = self.gori.supplements()
        for r in params:
            if is_static_path(urlsplit(r["path"]).path):
                continue
            host = r["host"]
            if ":" in host and not host.startswith("["):
                host = "[" + host + "]"
            org = origin(f"{r['scheme']}://{host}:{int(r['port'])}")
            if org not in p.origins:
                continue
            ep = db.execute(
                """SELECT e.id FROM endpoints e JOIN flows f ON f.ep=e.id
                WHERE e.origin=? AND e.method=? AND e.path=? AND f.gen=? AND f.missing=0
                AND f.fid IN (?,?) LIMIT 1""",
                (
                    org,
                    r["method"],
                    p.path(r["path"], secret),
                    p.generation,
                    r["first_flow_id"],
                    r.get("last_flow_id", r["first_flow_id"]),
                ),
            ).fetchone()
            if ep:
                parameter(db, ep[0], r["location"], p.key(r["name"]), "GORI_PARAMS")
        for row in db.execute(
            """SELECT f.fid,e.origin,e.path FROM flows f JOIN endpoints e ON e.id=f.ep
            WHERE f.gen=? AND f.pending=0 AND f.missing=0 AND f.media IN ('application/javascript','text/javascript')
            AND NOT EXISTS(SELECT 1 FROM assets a WHERE a.gen=f.gen AND a.fid=f.fid)""",
            (p.generation,),
        ).fetchall():
            asset = row["origin"] + row["path"]
            content_hash = self.gori.asset_digest(row["fid"])
            db.execute(
                "INSERT INTO assets VALUES(?,?,?,?)",
                (p.generation, row["fid"], asset, content_hash),
            )
            if content_hash:
                event(db, "JS_ASSET_NEW_VERSION", asset, content_hash)
        for r in refs:
            if is_static_path(urlsplit(r["url"]).path):
                continue
            org = origin(r["url"])
            asset = r.get("source_url")
            if org not in p.origins or not asset or origin(asset) not in p.origins:
                continue
            fid = r["flow_id"]
            if not db.execute(
                "SELECT 1 FROM flows WHERE gen=? AND fid=?", (p.generation, fid)
            ).fetchone():
                continue
            path = p.path(urlsplit(r["url"]).path, secret)
            asset = origin(asset) + p.path(urlsplit(asset).path, secret)
            new_ref = db.execute(
                "INSERT OR IGNORE INTO refs VALUES(?,?,?,?,?)",
                (org, path, asset, p.generation, fid),
            ).rowcount
            if new_ref:
                event(db, "JS_REFERENCE_ADDED", org + path, asset)
                bump(db, "map_revision")
        put(
            db,
            "inventory_note",
            comparison(db, p, secret, sitemap, export)
            + ". Params 최대 2000 Flow, Export 최대 5000 Flow/1000 operation. 표본 부재로 삭제를 판정하지 않습니다.",
        )
        update_samples(db, p, secret, export)
