"""캡처된 JS 근거와 HTTP 관찰을 대조한다."""

import hashlib
import json

from fastapi import HTTPException

from .javascript import asset_query

REFERENCE_STATES = {
    "STATIC_REFERENCE",
    "COMMENT_ONLY",
    "NAVIGATION",
    "DYNAMIC_UNRESOLVED",
}


def reference_key(origin, path, method):
    identity = json.dumps([origin, path, method], ensure_ascii=False)
    return hashlib.sha256(identity.encode()).hexdigest()


def catalog(db, project, session=None):
    gen = project.generation
    visited = {}
    if session:
        row = db.execute(
            "SELECT id,origin,started,ended FROM browser_sessions WHERE id=?",
            (session,),
        ).fetchone()
        if not row:
            raise HTTPException(404)
        visited = dict(row)
    observed = {
        (r["origin"], r["path"], r["method"]): r["last_seen"]
        for r in db.execute(
            """SELECT e.origin,e.path,e.method,max(f.stamp) last_seen
            FROM endpoints e JOIN flows f ON f.ep=e.id WHERE f.gen=? AND f.missing=0
            GROUP BY e.origin,e.path,e.method""",
            (gen,),
        )
    }
    session_requests = set()
    if session:
        for (payload,) in db.execute(
            "SELECT payload FROM browser_events WHERE session=? AND kind='NETWORK_REQUEST'",
            (session,),
        ):
            e = json.loads(payload)
            session_requests.add((e["origin"], e["path"], e["method"]))

    refs, gaps, versions = {}, [], {}
    reviewed = {
        r["key"]: dict(r)
        for r in db.execute(
            "SELECT r.*, coalesce(n.note,'') note FROM api_map_reviews r LEFT JOIN api_review_notes n USING(key)"
        )
    }

    def entry(origin, path, method):
        key = reference_key(origin, path, method)
        if key not in refs:
            target = (origin, path, method)
            refs[key] = {
                "key": key,
                "origin": origin,
                "path": path,
                "method": method,
                "last_seen": observed.get(target),
                "session_observed": target in session_requests if session else None,
                "evidence": [],
            }
        return refs[key]

    for org, path, method in observed:
        entry(org, path, method)
    assets = db.execute(
        "SELECT a.*,c.payload FROM ("
        + asset_query()
        + ") a LEFT JOIN js_analysis_cache c ON c.key=a.cache_key "
        "ORDER BY a.stamp DESC,a.fid DESC,a.source",
        (gen,),
    )
    analyzed = pending = failures = 0
    for a in assets:
        asset = (a["origin"], a["path"])
        if asset in versions:
            continue
        versions[asset] = a["fid"]
        location = {
            "file": a["path"],
            "asset_origin": a["origin"],
            "flow": a["fid"],
            "source": a["source"],
            "digest": a["digest"],
            "at": a["stamp"],
        }
        if a["status"] != "OK":
            if a["status"] is None:
                pending += 1
            else:
                failures += 1
            gaps.append(location | {"kind": a["status"] or "UNANALYZED"})
            continue
        analyzed += 1
        data = json.loads(a["payload"])
        functions = {f["id"]: f["name"] for f in data["functions"]}
        for call in data["calls"]:
            if call["state"] not in REFERENCE_STATES:
                continue
            evidence = location | {
                "kind": call["state"],
                "function": functions.get(call["function"]),
                "library": call.get("library"),
                "line": call["line"],
                "column": call["column"],
                "original": call.get("original"),
                "sensitive_count": len(data.get("sensitive_candidates", ())),
            }
            if call["state"] == "DYNAMIC_UNRESOLVED":
                gaps.append(evidence | {"path": call["path"]})
            elif call["origin"] in project.origins and call["path"]:
                entry(call["origin"], call["path"], call["method"])["evidence"].append(
                    evidence
                )
    resolved = {
        (r["origin"], r["path"])
        for r in refs.values()
        if r["last_seen"] or any(e["kind"] == "STATIC_REFERENCE" for e in r["evidence"])
    }
    calls_by_path = {}
    comment_assets = set()
    for r in refs.values():
        path_key = (r["origin"], r["path"])
        comment_assets.update(
            (path_key, e["asset_origin"] + e["file"])
            for e in r["evidence"]
            if e["kind"] in {"COMMENT_ONLY", "NAVIGATION"}
        )
        if any(e["kind"] == "STATIC_REFERENCE" for e in r["evidence"]):
            calls_by_path.setdefault(path_key, []).append(r)
    matching_assets = {org + path: fid for (org, path), fid in versions.items()}
    for r in db.execute(
        """SELECT r.*, max(f.stamp) stamp FROM refs r JOIN flows f ON f.gen=r.gen AND f.fid=r.fid
        WHERE r.gen=? AND f.missing=0 GROUP BY r.origin,r.path,r.asset,r.fid
        ORDER BY stamp DESC,r.asset,r.fid DESC""",
        (gen,),
    ):
        path_key = (r["origin"], r["path"])
        if matching_assets.get(r["asset"], r["fid"]) != r["fid"]:
            continue
        if (path_key, r["asset"]) in comment_assets:
            continue
        # AST 근거와 같은 번들에서 나온 Gori 문자열 참조를 해당 호출에 합친다.
        targets = [
            a
            for a in calls_by_path.get(path_key, [])
            if any(
                e.get("asset_origin", "") + e["file"] == r["asset"]
                for e in a["evidence"]
            )
        ]
        if not targets and path_key not in resolved:
            targets = [entry(*path_key, None)]
        evidence = {
            "kind": "GORI_REFERENCE",
            "file": r["asset"],
            "flow": r["fid"],
            "at": r["stamp"],
        }
        for a in targets:
            if not any(
                e["kind"] == "GORI_REFERENCE" and e["file"] == r["asset"]
                for e in a["evidence"]
            ):
                a["evidence"].append(evidence)

    for key, review in reviewed.items():
        saved = json.loads(review["evidence"])
        if key not in refs and isinstance(saved, dict):
            entry(saved["origin"], saved["path"], saved["method"])
    for key, r in refs.items():
        old = reviewed.get(key)
        r["review"] = old["state"] if old else "UNREVIEWED"
        r["note"] = old["note"] if old else ""
        r["reviewed_at"] = old["reviewed_at"] if old else None
        before = json.loads(old["evidence"]) if old else []
        if isinstance(before, dict):
            before = before["evidence"]
        r["previous_evidence"] = before
        r["evidence_changed"] = bool(
            old and evidence_signature(before) != evidence_signature(r["evidence"])
        )
        r["js_only"] = not r["last_seen"] and any(
            e["kind"] in {"STATIC_REFERENCE", "GORI_REFERENCE"} for e in r["evidence"]
        )
    return refs, {
        "session": visited or None,
        "origins": sorted(project.origins),
        "captured": len(versions),
        "analyzed": analyzed,
        "pending": pending,
        "failures": failures,
        "gaps": gaps,
    }


def evidence_signature(evidence):
    return sorted(
        {
            json.dumps(
                {k: v for k, v in item.items() if k not in {"flow", "at"}},
                sort_keys=True,
            )
            for item in evidence
        }
    )
