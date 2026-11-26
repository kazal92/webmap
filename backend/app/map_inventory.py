"""전체 엔드포인트 사이트맵과 선택한 API의 근거를 제공한다."""

import json
from collections import defaultdict

from fastapi import HTTPException

from .map_references import catalog, reference_key
from .observed_schema import api_sample
from .path_display import UNKNOWN_PATH, path_label, show_asset_path, shown
from .store import connect
from .sync import PARAMETER_LOCATIONS
from .url_filter import bind_target

MEMBER_IDS = "SELECT id FROM current_routes WHERE origin=? AND method=? AND canonical=? AND webmap_target(origin,path)"
MAX_CALLERS = 40
PARAMETER_ORDER = {
    key: rank
    for rank, key in enumerate(
        ("path", "query", "json", "form", "multipart", "headers", "cookies")
    )
}


def sitemap_index(p, paths, target=None, limit=None, offset=0, query=""):
    with connect(p) as db:
        bind_target(db, p, paths, target)
        data = sitemap_rows(db, p, paths, target, limit, offset, query)
    result = {
        "origins": sitemap_origins(p, target),
        "endpoints": [dict(r, path=shown(paths, r["origin"], r["canonical"])) for r in data[:limit]],
    }
    if limit is not None:
        result["more"] = len(data) > limit
    return result


def sitemap_origins(p, target):
    return sorted(org for org in p.origins if target is None or target.includes_origin(org))


def sitemap_rows(db, p, paths, target, limit=None, offset=0, query=""):
    term = query.casefold()
    db.create_function(
        "webmap_search", 4,
        lambda org, method, path, label: not term or term in " ".join(
            (method, shown(paths, org, path), label or "")
        ).casefold(),
        deterministic=True,
    )
    return db.execute(
            """WITH counts AS (
                SELECT ep,sum(gen=? AND missing=0) observations,
                  max(media NOT IN ('application/javascript','text/javascript','application/ecmascript','text/ecmascript')) has_http
                FROM flows GROUP BY ep
            ), labels AS (
                SELECT r.path,r.label FROM route_overrides r
                WHERE r.version = (SELECT max(version) FROM route_overrides WHERE path=r.path)
                  AND r.label<>'' AND r.label NOT LIKE '/%'
            ), route_ids AS (
                SELECT origin,method,canonical,min(id) AS id FROM current_routes WHERE ?
                GROUP BY origin,method,canonical
            )
            SELECT coalesce(min(r.id),min(e.id)) id,
                   e.origin,e.method,e.canonical,
                   min(e.first_seen) first_seen,max(e.last_seen) last_seen,
                   coalesce(sum(c.observations),0) observations,
                   CASE WHEN count(DISTINCT l.label)=1 THEN min(l.label) END label
            FROM current_routes e JOIN counts c ON c.ep=e.id LEFT JOIN labels l ON l.path=e.path
            LEFT JOIN route_ids r ON (r.origin,r.method,r.canonical)=(e.origin,e.method,e.canonical)
            WHERE webmap_target(e.origin,e.path)
            GROUP BY e.origin,e.method,e.canonical HAVING max(c.has_http)=1
              AND webmap_search(e.origin,e.method,e.canonical,max(l.label))
            ORDER BY e.origin,e.canonical,e.method LIMIT ? OFFSET ?""",
            (p.generation, target is not None, limit + 1 if limit is not None else -1, offset),
    ).fetchall()


SITEMAP_BRANCH_PAGE = 16
SITEMAP_PREVIEW_LIMIT = 120


def sitemap_tree(p, paths, target, request):
    with connect(p) as db:
        db.execute("BEGIN")
        matches = bind_target(db, p, paths, target)
        rows = [
            dict(r, path=shown(paths, r["origin"], r["canonical"]))
            for r in sitemap_rows(db, p, paths, target)
            if not request.observed or r["observations"]
        ]
        if request.javascript and not request.observed:
            references, _ = catalog(db, p)
            identities = {(r["origin"], r["canonical"], r["method"]) for r in rows}
            for ref in references.values():
                org, path, method = ref["origin"], ref["path"], ref["method"]
                if ref["js_only"] and matches(org, path) and (org, path, method) not in identities:
                    rows.append(dict(
                        id="js:" + ref["key"], reference_key=ref["key"], origin=org,
                        canonical=path, path=shown(paths, org, path),
                        method=method or "?", observations=0,
                    ))

    groups, children, leaves = {}, defaultdict(list), defaultdict(list)

    def group_key(org, path):
        return json.dumps([org, path], ensure_ascii=False, separators=(",", ":"))

    for row in rows:
        org, path = row["origin"], row["canonical"]
        parent = group_key(org, "/")
        groups.setdefault(parent, dict(
            key=parent, origin=org, path="/", label=org, parent_key=None,
            total=0, observations=0, latest=0,
        ))
        pieces, visible = path[1:].split("/"), row["path"].split("/")[1:]
        prefix = ""
        for index, piece in enumerate(pieces[:-1]):
            prefix += "/" + piece
            if prefix == "/":
                continue
            key = group_key(org, prefix)
            if key not in groups:
                label = "/" + "/".join(visible[:index + 1]) if visible else row["path"]
                groups[key] = dict(
                    key=key, origin=org, path=label, label=label, parent_key=parent,
                    total=0, observations=0, latest=0,
                )
                children[parent].append(key)
            parent = key
        row["parent_key"] = parent

    for row in rows:
        direct = groups.get(group_key(row["origin"], row["canonical"]))
        if direct:
            row["parent_key"] = direct["key"]
            if row.get("label") and direct["parent_key"]:
                direct["label"] = row["label"] + " · " + direct["path"]
        leaves[row["parent_key"]].append(row)
        parent = row["parent_key"]
        while parent is not None:
            group = groups[parent]
            group["total"] += 1
            group["observations"] += bool(row["observations"])
            if row["observations"]:
                group["latest"] = max(group["latest"], row["id"])
            parent = group["parent_key"]

    origins = sitemap_origins(p, target)
    roots = [key for org in origins if (key := group_key(org, "/")) in groups]
    index = {row["id"]: row for row in rows}
    selected = index.get(request.selected)
    if selected is None and isinstance(request.selected, str) and request.selected.startswith("js:"):
        selected = next((row for row in rows if row["observations"] and
                         "js:" + reference_key(row["origin"], row["canonical"], row["method"]) == request.selected), None)
    pinned = set()
    for key in [*request.branches, request.group, selected["parent_key"] if selected else None]:
        while key in groups and key not in pinned:
            pinned.add(key)
            key = groups[key]["parent_key"]

    output_groups, output_rows = [], []
    preview = SITEMAP_PREVIEW_LIMIT

    def walk(key, depth):
        nonlocal preview
        group = groups[key]
        child_keys = sorted(children[key], key=lambda child: (groups[child]["path"], child))
        child_rows = sorted(leaves[key], key=lambda row: (row["path"], row["method"], str(row["id"])))
        limit = request.branches.get(key, min(SITEMAP_BRANCH_PAGE, max(preview, 0)) if depth < 2 else 0)
        visible_groups = [child for i, child in enumerate(child_keys) if i < limit or child in pinned]
        visible_rows = [row for i, row in enumerate(child_rows, len(child_keys)) if i < limit or row is selected]
        remaining = len(child_keys) + len(child_rows) - len(visible_groups) - len(visible_rows)
        output_groups.append(dict(group, remaining=remaining))
        output_rows.extend(visible_rows)
        preview -= len(visible_groups) + len(visible_rows)
        for child in visible_groups:
            walk(child, depth + 1)

    if request.all_paths:
        output_groups = [dict(group, remaining=0) for group in groups.values()]
        output_rows = rows
    else:
        for root in roots:
            walk(root, 0)

    term = request.q.strip().casefold()
    found = [
        row for row in rows if term and any(term in text.casefold() for text in (
            row["origin"] + row["path"], row["method"] + " " + row["path"], row.get("label") or "",
        ))
    ]
    return {
        "origins": origins, "groups": output_groups, "endpoints": output_rows,
        "total": len(rows), "observed": sum(bool(row["observations"]) for row in rows),
        "results": found[:request.search_limit], "result_count": len(found),
        "selected": selected["id"] if selected else None,
    }


def route(db, eid):
    ep = db.execute("SELECT * FROM current_routes WHERE id=?", (eid,)).fetchone()
    if ep is None:
        raise HTTPException(404)
    return ep, (ep["origin"], ep["method"], ep["canonical"])


def all_rows(db, sql, values):
    return [dict(r) for r in db.execute(sql, values)]


def parameter_details(db, key, schema, observed):
    merged = {}
    for r in db.execute(
        f"""SELECT DISTINCT p.location,p.name,s.source FROM parameters p
            LEFT JOIN parameter_sources s USING(ep,location,name)
            WHERE p.ep IN ({MEMBER_IDS}) ORDER BY p.location,p.name,s.source""",
        key,
    ):
        sources = merged.setdefault((r["location"], r["name"]), set())
        sources.add(r["source"] or "LEGACY")

    if observed:
        for (eid,) in db.execute(MEMBER_IDS, key):
            for loc, name in observed.get(eid, ()):
                merged.setdefault((loc, name), set()).add("GORI_PARAMS")

    if schema:
        sample = schema["payload"]
        for item in sample.get("parameters", []):
            if location := PARAMETER_LOCATIONS.get(item["location"]):
                merged.setdefault((location, item["name"]), set()).add("OPENAPI")
        for content, shape in sample.get("request", {}).items():
            location = {
                "application/json": "json",
                "application/x-www-form-urlencoded": "form",
                "multipart/form-data": "multipart",
            }.get(content)
            if location:
                for name in shape.get("properties", {}):
                    merged.setdefault((location, name), set()).add("OPENAPI")

    parameters = [
        {"location": loc, "name": name, "sources": sorted(sources) or ["LEGACY"]}
        for (loc, name), sources in sorted(
            merged.items(),
            key=lambda item: (
                PARAMETER_ORDER.get(item[0][0], 99),
                item[0][1].casefold(),
            ),
        )
    ]
    filtered = all_rows(
        db,
        f"""SELECT DISTINCT location,source FROM parameter_filters
            WHERE ep IN ({MEMBER_IDS}) ORDER BY location,source""",
        key,
    )
    return parameters, filtered


def endpoint_detail(p, eid, paths, target=None, observed=None):
    with connect(p) as db:
        db.execute("BEGIN")
        matches = bind_target(db, p, paths, target)
        ep, key = route(db, eid)
        members = all_rows(
            db,
            f"""SELECT e.path,c.pattern AS candidate FROM endpoints e
                LEFT JOIN route_candidates c ON c.ep=e.id WHERE e.id IN ({MEMBER_IDS})
                ORDER BY e.path""",
            key,
        )
        if not members:
            raise HTTPException(404)
        sample = api_sample(db, p, key[0], ep["path"], key[1]) if matches(key[0], ep["path"]) else None
        if sample is None:
            for member in members:
                sample = api_sample(db, p, key[0], member["path"], key[1])
                if sample is not None:
                    break
        parameters, filtered = parameter_details(db, key, sample, observed)
        observations = db.execute(
            f"SELECT count(*) FROM flows WHERE ep IN ({MEMBER_IDS}) AND gen=? AND missing=0",
            (*key, p.generation),
        ).fetchone()[0]
        statuses = all_rows(
            db,
            f"""SELECT status,count(*) AS observations FROM flows WHERE ep IN ({MEMBER_IDS})
                AND gen=? AND missing=0 GROUP BY status ORDER BY status""",
            (*key, p.generation),
        )
        recent = all_rows(
            db,
            f"""SELECT f.*,e.path FROM flows f JOIN endpoints e ON e.id=f.ep
                WHERE f.ep IN ({MEMBER_IDS}) ORDER BY (f.gen=? AND f.missing=0) DESC,
                f.stamp DESC,f.fid DESC,f.source LIMIT 100""",
            (*key, p.generation),
        )
        override = db.execute(
            "SELECT label,version FROM route_overrides WHERE path=? ORDER BY version DESC LIMIT 1",
            (ep["path"],),
        ).fetchone()

    for item in [*members, *recent]:
        item["path"] = shown(paths, key[0], item["path"])
        item["raw_path_missing"] = item["path"] == UNKNOWN_PATH
        if "candidate" in item:
            item["candidate"] = path_label(item["candidate"])
    canonical = shown(paths, key[0], key[2])
    return dict(ep) | {
        "path": shown(paths, key[0], ep["path"]),
        "canonical": canonical,
        "raw_path_missing": canonical == UNKNOWN_PATH,
        "generation": p.generation,
        "members": members,
        "parameters": parameters,
        "parameter_filters": filtered,
        "observations": observations,
        "statuses": statuses,
        "recent_evidence": recent,
        "route_group": dict(override) if override else None,
        "openapi_sample": sample,
    }


def endpoint_callers(p, eid, session, paths, target=None):
    with connect(p) as db:
        db.execute("BEGIN")
        matches = bind_target(db, p, paths, target)
        ep, key = route(db, eid)
        org, method, canonical = key
        refs, _ = catalog(db, p, session)
        targets = [
            r["path"]
            for r in db.execute(
                """SELECT path FROM current_routes WHERE (origin,method,canonical)=(?,?,?)
                   AND webmap_target(origin,path) ORDER BY path""",
                key,
            )
        ]
        if not targets:
            raise HTTPException(404)
        javascript = []
        review_key = reference_key(org, ep["path"], method) if matches(org, ep["path"]) else None
        if review_key not in refs:
            review_key = None
        for path in targets:
            ref = refs.get(reference_key(org, path, method))
            if not ref:
                continue
            if review_key is None:
                review_key = ref["key"]
            for evidence in ref["evidence"]:
                item = dict(evidence, target=shown(paths, org, path))
                show_asset_path(paths, item)
                javascript.append(item)
        javascript.sort(
            key=lambda item: (
                item["kind"] != "STATIC_REFERENCE",
                item["file"],
                item.get("line") or 0,
            )
        )
        browser = all_rows(
            db,
            f"""SELECT c.session,c.request,s.feature,s.role,f.fid,f.status,
                  json_extract(c.payload,'$.state') AS state,
                  json_extract(c.payload,'$.at') AS at,
                  json_extract(c.payload,'$.temporal.label') AS action
                FROM correlations c JOIN browser_sessions s ON s.id=c.session
                  JOIN flows f ON f.gen=json_extract(c.payload,'$.selected.gen')
                    AND f.source=json_extract(c.payload,'$.selected.source')
                    AND f.fid=json_extract(c.payload,'$.selected.fid')
                WHERE f.ep IN ({MEMBER_IDS}) AND f.gen=? AND f.missing=0
                  AND (? IS NULL OR c.session=?) ORDER BY at DESC LIMIT ?""",
            (*key, p.generation, session, session, MAX_CALLERS + 1),
        )
    return {
        "path": shown(paths, org, canonical),
        "review_key": review_key,
        "javascript": javascript[:MAX_CALLERS],
        "javascript_more": len(javascript) > MAX_CALLERS,
        "browser": browser[:MAX_CALLERS],
        "browser_more": len(browser) > MAX_CALLERS,
    }
