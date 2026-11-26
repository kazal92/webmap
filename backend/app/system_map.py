"""P5 읽기 전용 통합 지도. 기존 관찰과 검토의 상태를 유지한다."""

import csv
import hashlib
import io
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from .map_cards import session_cards
from .url_filter import bind_target, parse_target
from .map_inventory import endpoint_callers, sitemap_index, sitemap_tree
from .map_references import catalog, reference_key
from .path_display import (
    UNKNOWN_PATH,
    path_label,
    search_aliases,
    show_asset_path,
    show_reference_paths,
    shown,
    shown_label,
)
from .role_comparison import compare_roles
from .sensitive_hints import redact_note
from .store import bump, connect

Filter = Literal[
    "all",
    "observed",
    "js-only",
    "js-references",
    "unmatched",
    "unknown-method",
    "stale",
    "ai-suggested",
]
APP = Path(__file__).parent
PAGE_SIZE = 12
JS_SAMPLES = 40
STALLED = {"AMBIGUOUS", "UNMATCHED", "REJECTED", "STALE_REVIEW"}


class Graph:
    def __init__(self):
        self.nodes = {}
        self.edges = {}

    def node(self, kind, key, label, **facts):
        uid = f"{kind}:{key}"
        self.nodes.setdefault(
            uid, {"id": uid, "kind": kind, "label": label, "facts": facts}
        )
        return uid

    def edge(self, a, b, kind, provenance, ref, at, version, state="OBSERVED"):
        identity = (a, b, kind, json.dumps(ref, sort_keys=True))
        self.edges[identity] = {
            "id": "edge:" + hashlib.sha256(json.dumps(identity).encode()).hexdigest(),
            "source": a,
            "target": b,
            "kind": kind,
            "provenance": provenance,
            "evidence_ref": ref,
            "verification_state": state,
            "first_seen": at,
            "source_version": version,
        }

    def result(self, more, **metadata):
        return {
            "nodes": list(self.nodes.values()),
            "edges": list(self.edges.values()),
            "more": more,
            **metadata,
        }


def flow(db, gen, source, fid):
    return db.execute(
        """SELECT f.*,e.origin,e.path,e.method,e.first_seen
        FROM flows f JOIN endpoints e ON e.id=f.ep
        WHERE f.gen=? AND f.source=? AND f.fid=?""",
        (gen, source, fid),
    ).fetchone()


def flow_ref(row):
    return {
        "type": "gori_flow",
        "gen": row["gen"],
        "source": row["source"],
        "id": row["fid"],
    }


def browser_ref(eid):
    return {"type": "browser_event", "id": eid}


def endpoint(graph, db, row, eid):
    ep = graph.node(
        "ENDPOINT",
        eid,
        f"{row['method']} {row['path']}",
        origin=row["origin"],
        endpoint_id=eid,
        review_key=reference_key(row["origin"], row["path"], row["method"]),
    )
    for p in db.execute(
        "SELECT location,name FROM parameters WHERE ep=? ORDER BY location,name LIMIT 12",
        (eid,),
    ):
        param = graph.node("PARAMETER", f"{eid}:{p[0]}:{p[1]}", p[0] + "." + p[1])
        graph.edge(
            ep,
            param,
            "ENDPOINT_HAS_PARAMETER",
            "P1",
            {
                "type": "endpoint_parameter",
                "endpoint_id": eid,
                "location": p[0],
                "name": p[1],
            },
            row["first_seen"],
            "P1",
        )
    return ep


def attach_flow(graph, db, parent, row, kind, provenance, ref, state):
    key = f"{row['gen']}:{row['source']}:{row['fid']}"
    observed = graph.node(
        "FLOW_OBSERVATION",
        key,
        f"Gori Flow #{row['fid']}",
        **{**flow_ref(row), "status": row["status"], "missing": bool(row["missing"])},
    )
    stale = bool(row["missing"]) or state == "STALE"
    graph.edge(
        parent,
        observed,
        kind,
        provenance,
        ref,
        row["stamp"],
        f"generation:{row['gen']}",
        "STALE" if stale else state,
    )
    ep = endpoint(graph, db, row, row["ep"])
    graph.edge(
        observed,
        ep,
        "FLOW_OBSERVES_ENDPOINT",
        "Gori",
        flow_ref(row),
        row["stamp"],
        f"generation:{row['gen']}",
        "STALE" if stale else "OBSERVED",
    )
    return ep


def earlier_page(db, sid, event):
    return db.execute(
        """
        SELECT id,at,payload FROM browser_events
        WHERE session=? AND kind IN ('PAGE_VIEW','SPA_NAVIGATION') AND at<=?
        AND json_extract(payload,'$.tab') IS ?
        AND json_extract(payload,'$.frame') IS ?
        AND (json_extract(payload,'$.document') IS NULL OR json_extract(payload,'$.document') IS ?)
        ORDER BY at DESC,sequence DESC LIMIT 1""",
        (sid, event["at"], event["tab"], event["frame"], event["document"]),
    ).fetchone()


def session_graph(db, p, g, root, sid, category, q, offset, paths):
    session = db.execute("SELECT * FROM browser_sessions WHERE id=?", (sid,)).fetchone()
    if not session:
        raise HTTPException(404)
    anchor = g.node("ORIGIN", session["origin"], session["origin"])
    feature = g.node("FEATURE", sid, session["feature"] or "탐색 세션", session=sid)
    sref = {"type": "browser_session", "id": sid}
    g.edge(root, anchor, "PROJECT_HAS_ORIGIN", "설정", sref, session["started"], "P2")
    g.edge(
        anchor,
        feature,
        "ORIGIN_HAS_FEATURE",
        "사용자 지정" if session["feature"] else "브라우저",
        sref,
        session["started"],
        "P2",
        "OBSERVED" if session["feature"] else "SUGGESTED",
    )
    rows = db.execute(
        """WITH data AS (
        SELECT e.*,c.payload AS correlation,
          coalesce(json_extract(c.payload,'$.state'),'UNPROCESSED') AS state,
          json_extract(c.payload,'$.selected.fid') AS fid,
          json_extract(c.payload,'$.selected.gen') AS gen,
          json_extract(c.payload,'$.selected.source') AS source
        FROM browser_events e LEFT JOIN correlations c ON c.request=e.id
        WHERE e.kind='NETWORK_REQUEST' AND e.session=?)
        SELECT data.*, CASE WHEN data.fid IS NOT NULL AND
        (f.fid IS NULL OR f.missing=1 OR data.gen<>?) THEN 1 ELSE 0 END AS stale
        FROM data LEFT JOIN flows f ON f.fid=data.fid AND f.gen=data.gen AND f.source=data.source
        LEFT JOIN endpoints ep ON ep.id=f.ep
        WHERE (instr(json_extract(data.payload,'$.path'),?)>0
        OR EXISTS (SELECT 1 FROM json_each(?) a WHERE json_extract(a.value,'$[0]')=ep.origin
            AND json_extract(a.value,'$[1]')=ep.path AND f.gen=data.gen AND f.missing=0))
        AND webmap_target(json_extract(data.payload,'$.origin'),CASE WHEN f.gen=? AND f.missing=0
            THEN ep.path ELSE json_extract(data.payload,'$.path') END)
        AND (?='all' OR (?='observed' AND data.fid IS NOT NULL AND f.missing=0 AND data.gen=?)
        OR (?='unmatched' AND data.state IN ('AMBIGUOUS','UNMATCHED','REJECTED','UNPROCESSED','STALE_REVIEW'))
        OR (?='unknown-method' AND json_extract(data.payload,'$.method') IS NULL)
        OR (?='stale' AND (data.state='STALE_REVIEW' OR
        (data.fid IS NOT NULL AND (f.fid IS NULL OR f.missing=1 OR data.gen<>?)))))
        ORDER BY data.at DESC,data.sequence DESC LIMIT ? OFFSET ?""",
        (
            sid,
            p.generation,
            q,
            search_aliases(paths, q),
            p.generation,
            category,
            category,
            p.generation,
            category,
            category,
            category,
            p.generation,
            PAGE_SIZE + 1,
            offset,
        ),
    ).fetchall()
    tree = []
    for row in rows[:PAGE_SIZE]:
        e = json.loads(row["payload"])
        match = json.loads(row["correlation"]) if row["correlation"] else {}
        e_ref = browser_ref(e["event_id"])
        req = g.node(
            "BROWSER_REQUEST",
            e["event_id"],
            f"{e['method'] or '?'} {e['path']}",
            browser_event_id=e["event_id"],
            resource=e.get("resource"),
            state="STALE" if row["stale"] else row["state"],
            at=e["at"],
        )
        preceding = earlier_page(db, sid, e)
        page, parent, page_label = None, feature, None
        if preceding:
            event = json.loads(preceding["payload"])
            page_label = event["path"]
            page = g.node(
                "PAGE", preceding["id"], page_label, browser_event_id=preceding["id"]
            )
            g.edge(
                feature,
                page,
                "FEATURE_HAS_PAGE",
                "브라우저",
                browser_ref(preceding["id"]),
                event["at"],
                "P2",
            )
            parent = page
        action_label = None
        if temporal := match.get("temporal"):
            action = db.execute(
                "SELECT payload FROM browser_events WHERE id=? AND session=?",
                (temporal["event_id"], sid),
            ).fetchone()
            if action and json.loads(action[0])["kind"] == "CLICK":
                action_label = temporal["label"] or "클릭"
                click = g.node(
                    "UI_ACTION",
                    temporal["event_id"],
                    action_label,
                    browser_event_id=temporal["event_id"],
                )
                g.edge(
                    parent,
                    click,
                    "PAGE_HAS_ACTION",
                    "브라우저",
                    browser_ref(temporal["event_id"]),
                    temporal["at"],
                    "P2",
                )
                g.edge(
                    click,
                    req,
                    "ACTION_TEMPORALLY_ASSOCIATED_WITH_REQUEST",
                    "시간 연관",
                    {
                        "type": "browser_pair",
                        "click": temporal["event_id"],
                        "request": e["event_id"],
                    },
                    e["at"],
                    "P3",
                    "SUGGESTED",
                )
        if not action_label:
            g.edge(
                parent,
                req,
                "VIEW_HAS_OBSERVED_REQUEST",
                "브라우저",
                e_ref,
                e["at"],
                "P2",
            )
        selected = match.get("selected")
        next_node = None
        if selected:
            f = flow(db, selected["gen"], selected["source"], selected["fid"])
            if f:
                ref = {
                    "type": "correlation",
                    "browser_event": e["event_id"],
                    "flow": flow_ref(f),
                    "score": selected["score"],
                    "delta_ms": selected["delta_ms"],
                    "compared": selected["evidence"],
                    "review": selected.get("review"),
                }
                manual = match["state"] == "MANUAL_VERIFIED"
                state = "STALE" if row["stale"] else match["state"]
                next_node = attach_flow(
                    g,
                    db,
                    req,
                    f,
                    "MANUAL_VERIFIED_LINK"
                    if manual
                    else "BROWSER_REQUEST_MATCHES_GORI_FLOW",
                    "사용자 확인" if manual else "P3 비교",
                    ref,
                    state,
                )
        elif match.get("state") in STALLED:
            alternatives = match.get("candidates", []) + match.get(
                "previous_reviews", []
            )
            for c in alternatives[:3]:
                candidate = g.node(
                    "FLOW_CANDIDATE",
                    f"{e['event_id']}:{c['gen']}:{c['source']}:{c['fid']}",
                    f"후보 Flow #{c['fid']}",
                    gori_id=c["fid"],
                    review=c.get("review"),
                )
                ref = {
                    "type": "correlation_candidate",
                    "browser_event": e["event_id"],
                    "flow_id": c["fid"],
                    "generation": c["gen"],
                    "source": c["source"],
                    "score": c.get("score"),
                    "review": c.get("review"),
                }
                state = (
                    "STALE"
                    if match["state"] == "STALE_REVIEW"
                    else c.get("review") or match["state"]
                )
                g.edge(
                    req,
                    candidate,
                    "BROWSER_REQUEST_HAS_CANDIDATE",
                    "P3 비교",
                    ref,
                    e["at"],
                    "P3",
                    state,
                )
        tree.append(
            {
                "feature": g.nodes[feature]["label"],
                "feature_node": feature,
                "page": page_label,
                "page_node": page,
                "action": action_label,
                "action_node": click if action_label else None,
                "request": g.nodes[req]["label"],
                "request_node": req,
                "endpoint_node": next_node,
            }
        )
    return len(rows) > PAGE_SIZE, tree


def inventory_graph(db, p, g, root, category, query, offset, paths, focus=None, target=None):
    if category in {"unmatched", "ai-suggested"}:
        return False
    if focus is not None:
        rows = db.execute(
            """SELECT e.* FROM current_routes e WHERE e.id=? AND (? OR EXISTS(
                SELECT 1 FROM current_routes r WHERE (r.origin,r.method,r.canonical)=(e.origin,e.method,e.canonical)
                AND webmap_target(r.origin,r.path)))""",
            (focus, target is None),
        ).fetchall()
        if not rows:
            raise HTTPException(404)
    else:
        rows = db.execute(
            """SELECT e.* FROM inventory_http e WHERE (instr(e.path,?)>0 OR EXISTS(
      SELECT 1 FROM json_each(?) a WHERE json_extract(a.value,'$[0]')=e.origin
      AND json_extract(a.value,'$[1]')=e.path))
      AND (? OR EXISTS (SELECT 1 FROM current_routes r WHERE
        (r.origin,r.method,r.canonical)=(e.origin,e.method,e.path) AND webmap_target(r.origin,r.path)))
      AND (? IN ('all','observed','stale'))
      AND (?<>'stale' OR NOT EXISTS(SELECT 1 FROM current_routes r JOIN flows f ON f.ep=r.id
          WHERE r.origin=e.origin AND r.method=e.method AND r.canonical=e.path AND f.gen=? AND f.missing=0))
      ORDER BY e.origin,e.path,e.method LIMIT ? OFFSET ?""",
            (
                query,
                search_aliases(paths, query),
                target is None,
                category,
                category,
                p.generation,
                PAGE_SIZE + 1,
                offset,
            ),
        ).fetchall()
    for e in rows[:PAGE_SIZE]:
        origin = g.node("ORIGIN", e["origin"], e["origin"])
        ep = endpoint(g, db, e, e["id"])
        ref = {"type": "endpoint", "id": e["id"]}
        g.edge(root, origin, "PROJECT_HAS_ORIGIN", "설정", ref, e["first_seen"], "P1")
        g.edge(origin, ep, "ORIGIN_HAS_ENDPOINT", "P1", ref, e["first_seen"], "P1")
        f = db.execute(
            """SELECT f.*,r.origin,r.method,r.path,r.first_seen FROM current_routes r
                         JOIN flows f ON f.ep=r.id WHERE r.origin=? AND r.method=? AND r.canonical=?
                         AND webmap_target(r.origin,r.path)
                         ORDER BY (f.gen=? AND f.missing=0) DESC,f.stamp DESC,f.fid DESC LIMIT 1""",
            (
                e["origin"],
                e["method"],
                e["canonical"] if focus is not None else e["path"],
                p.generation,
            ),
        ).fetchone()
        if f:
            attach_flow(
                g,
                db,
                origin,
                f,
                "ORIGIN_HAS_FLOW",
                "Gori",
                flow_ref(f),
                "STALE" if f["gen"] != p.generation else "OBSERVED",
            )
    return len(rows) > PAGE_SIZE


def function_node(g, asset, a, evidence, entry):
    uid = g.node(
        "JS_FUNCTION",
        f"{a['key']}:{entry['id']}",
        entry["name"],
        line=entry["line"],
        column=entry["column"],
        original=entry.get("original"),
    )
    at_fn = {
        **evidence,
        "line": entry["line"],
        "column": entry["column"],
        "original": entry.get("original"),
    }
    g.edge(
        asset,
        uid,
        "JS_ASSET_CONTAINS_FUNCTION",
        "AST",
        at_fn,
        a["stamp"],
        a["version"],
        "STATIC",
    )
    return uid


def attach_javascript(db, p, g, root):
    endpoints = {
        (
            n["facts"]["origin"],
            n["label"].split(" ", 1)[0],
            n["label"].split(" ", 1)[1],
        ): n["id"]
        for n in g.nodes.values()
        if n["kind"] == "ENDPOINT"
    }
    if not endpoints:
        return
    recent = db.execute(
        """SELECT j.gen,j.source,j.fid,j.map_fid,c.digest,c.version,c.key,c.payload,
        e.origin,e.path,f.stamp FROM js_analysis_flows j JOIN js_analysis_cache c ON c.key=j.cache_key
        JOIN flows f USING(gen,source,fid) JOIN endpoints e ON e.id=f.ep
        WHERE j.gen=? AND j.status='OK' AND f.missing=0
        GROUP BY c.key,e.origin,e.path ORDER BY max(f.fid) DESC LIMIT ?""",
        (p.generation, JS_SAMPLES),
    ).fetchall()
    shown = 0
    for a in recent:
        data = json.loads(a["payload"])
        funcs = {f["id"]: f for f in data["functions"]}
        for call in data["calls"]:
            target = endpoints.get((call["origin"], call["method"], call["path"]))
            if not target or call["state"] != "STATIC_REFERENCE":
                continue
            if shown >= PAGE_SIZE:
                return True
            shown += 1
            asset = g.node(
                "JS_ASSET", a["key"], a["path"], origin=a["origin"], sha256=a["digest"]
            )
            org = g.node("ORIGIN", a["origin"], a["origin"])
            capture = flow_ref(a)
            g.edge(root, org, "PROJECT_HAS_ORIGIN", "설정", capture, a["stamp"], "P1")
            g.edge(
                org,
                asset,
                "ORIGIN_HAS_JS_ASSET",
                "Gori",
                capture,
                a["stamp"],
                a["version"],
            )
            parent = asset
            evidence = {
                "type": "javascript_position",
                "file": a["path"],
                "asset_origin": a["origin"],
                "sha256": a["digest"],
                "flow": capture,
                "line": call["line"],
                "column": call["column"],
                "original": call.get("original"),
                "map_flow_id": a["map_fid"],
                "state": call["state"],
                "function": funcs.get(call["function"], {}).get("name"),
                "library": call.get("library"),
            }

            if fn := funcs.get(call["function"]):
                parent = function_node(g, asset, a, evidence, fn)
                for edge in (e for e in data["edges"] if e["to"] == fn["id"]):
                    if edge["from"] not in funcs or len(g.nodes) >= 280:
                        continue
                    caller = function_node(g, asset, a, evidence, funcs[edge["from"]])
                    where = {
                        **evidence,
                        "line": edge["line"],
                        "column": edge["column"],
                        "original": edge.get("original"),
                    }
                    g.edge(
                        caller,
                        parent,
                        "FUNCTION_CALLS_FUNCTION",
                        "AST",
                        where,
                        a["stamp"],
                        a["version"],
                        "STATIC",
                    )
            candidate = g.node(
                "PATH_CANDIDATE",
                f"{call['origin']}:{call['method']}:{call['path']}",
                f"{call['method'] or '?'} {call['path']}",
                origin=call["origin"],
            )
            g.edge(
                parent,
                candidate,
                "FUNCTION_REFERENCES_PATH" if fn else "JS_REFERENCES_PATH",
                "AST",
                evidence,
                a["stamp"],
                a["version"],
                "STATIC",
            )
            if target:
                g.edge(
                    candidate,
                    target,
                    "CANDIDATE_MATCHES_ENDPOINT",
                    "정적 경로 대조",
                    evidence,
                    a["stamp"],
                    a["version"],
                    "SUGGESTED",
                )
    return False


def graph_data(
    p, session=None, category="all", query="", offset=0, paths=None, focus=None, target=None
):
    paths = paths or {}
    g = Graph()
    root = g.node("PROJECT", p.id, p.id)
    with connect(p) as db:
        db.execute("BEGIN")
        matches = bind_target(db, p, paths, target)
        tree = []
        js_more = False
        if focus is not None:
            more = inventory_graph(db, p, g, root, "all", "", 0, paths, focus, target)
            js_more = attach_javascript(db, p, g, root)
        elif category in {"js-only", "js-references", "unknown-method"}:
            refs, _ = catalog(db, p, session)
            scoped = [
                r
                for r in refs.values()
                if matches(r["origin"], r["path"])
                and (query in shown(paths, r["origin"], r["path"]) or query in r["path"])
                and (
                    r["js_only"]
                    if category == "js-only"
                    else r["evidence"]
                    and (category == "js-references" or not r["method"])
                )
            ]
            scoped.sort(key=lambda r: (r["origin"], r["path"], r["method"] or ""))
            for r in scoped[offset : offset + PAGE_SIZE]:
                origin = g.node("ORIGIN", r["origin"], r["origin"])
                path = g.node(
                    "PATH_CANDIDATE",
                    r["key"],
                    f"{r['method'] or '?'} {r['path']}",
                    review_key=r["key"],
                    origin=r["origin"],
                )
                for ref in r["evidence"][:4]:
                    asset = g.node(
                        "JS_ASSET",
                        (ref.get("asset_origin", ""), ref["file"]),
                        ref["file"],
                        origin=ref.get("asset_origin"),
                    )
                    g.edge(
                        root, origin, "PROJECT_HAS_ORIGIN", "설정", ref, ref["at"], "P5"
                    )
                    g.edge(
                        origin,
                        asset,
                        "ORIGIN_HAS_JS_ASSET",
                        "Gori",
                        ref,
                        ref["at"],
                        "P5",
                    )
                    g.edge(
                        asset,
                        path,
                        "JS_REFERENCES_PATH",
                        ref["kind"],
                        ref,
                        ref["at"],
                        ref.get("digest") or "Gori",
                        "STATIC",
                    )
            more = len(scoped) > offset + PAGE_SIZE
        else:
            if session and category != "ai-suggested":
                more, tree = session_graph(
                    db, p, g, root, session, category, query, offset, paths
                )
            else:
                more = inventory_graph(db, p, g, root, category, query, offset, paths, target=target)
            js_more = attach_javascript(db, p, g, root)
        restored = set()
        for node in g.nodes.values():
            org = node["facts"].get("origin")
            if node["kind"] in {"ENDPOINT", "PATH_CANDIDATE"}:
                label = shown_label(paths, org, node["label"])
                if label != node["label"]:
                    restored.add(node["id"])
                    node["label"] = label
            elif node["kind"] == "JS_ASSET":
                node["label"] = shown(paths, org, node["label"])
            else:
                node["label"] = path_label(node["label"])
        for row in tree:
            if row["endpoint_node"] in restored:
                ep = g.nodes[row["endpoint_node"]]
                row["request"] = ep["label"]
                g.nodes[row["request_node"]]["label"] = ep["label"]
            row["request"] = path_label(row["request"])
            row["page"] = path_label(row["page"])
        for edge in g.edges.values():
            show_asset_path(paths, edge["evidence_ref"])
        return g.result(
            more,
            js_more=js_more,
            tree=tree,
            page_size=PAGE_SIZE,
            js_sample_limit=JS_SAMPLES,
        )


def overview(p, query="", session=None, paths=None, target=None):
    paths = paths or {}
    with connect(p) as db:
        db.execute("BEGIN")
        matches = bind_target(db, p, paths, target)
        total = db.execute("""SELECT count(*) FROM (SELECT 1 FROM current_routes
            WHERE webmap_target(origin,path) GROUP BY origin,method,canonical)""").fetchone()[0]
        refs, scope = catalog(db, p, session)
        js_only = sum(
            r["js_only"]
            for r in refs.values()
            if matches(r["origin"], r["path"])
            and (query in r["path"] or query in shown(paths, r["origin"], r["path"]))
        )
        scope["gap_count"] = len(scope["gaps"])
        scope["gaps"] = scope["gaps"][:50]
        for gap in scope["gaps"]:
            show_asset_path(paths, gap)
            if gap["file"] == UNKNOWN_PATH:
                gap["raw_file_unavailable"] = True
        return {
            "http_endpoints": total,
            "scope": scope,
            "js_only": js_only,
            "http_ratio": round(100 * total / (total + js_only), 1)
            if total + js_only
            else 0,
            "sessions": db.execute("SELECT count(*) FROM browser_sessions").fetchone()[
                0
            ],
            "browser_pages": db.execute("""SELECT count(*) FROM (SELECT DISTINCT
                json_extract(payload,'$.origin'),json_extract(payload,'$.path') FROM browser_events
                WHERE kind IN ('PAGE_VIEW','SPA_NAVIGATION'))""").fetchone()[0],
            "needs_review": db.execute("""SELECT count(*) FROM correlations
                WHERE json_extract(payload,'$.state') IN ('AMBIGUOUS','UNMATCHED','STALE_REVIEW')""").fetchone()[
                0
            ],
            "sync": dict(
                db.execute(
                    "SELECT k,v FROM meta WHERE k IN ('last_success','error','inventory_note')"
                )
            ),
        }


class SitemapTreeQuery(BaseModel):
    branches: dict[str, Annotated[int, Field(ge=1)]] = Field(default_factory=dict)
    all_paths: bool = False
    selected: int | str | None = None
    group: str | None = None
    q: str = Field(default="", max_length=200)
    search_limit: int = Field(default=50, ge=1)
    javascript: bool = False
    observed: bool = False


class ApiReview(BaseModel):
    state: Literal["UNREVIEWED", "IN_REVIEW", "REVIEWED"]
    note: str | None = Field(None, max_length=1000)


def action_detail(db, p, sid, event_id, paths):
    refs, _ = catalog(db, p, sid)
    action = db.execute(
        "SELECT payload FROM browser_events WHERE session=? AND id=? AND kind='CLICK'",
        (sid, event_id),
    ).fetchone()
    if not action:
        raise HTTPException(404)
    rows = db.execute(
        """SELECT e.payload,c.payload correlation FROM correlations c
        JOIN browser_events e ON e.id=c.request
        WHERE c.session=? AND json_extract(c.payload,'$.temporal.event_id')=? ORDER BY e.at,e.sequence""",
        (sid, event_id),
    )
    items = []
    for row in rows:
        request = json.loads(row["payload"])
        match = json.loads(row["correlation"])
        selected = match.get("selected")
        capture = None
        if selected:
            saved = flow(db, selected["gen"], selected["source"], selected["fid"])
            if saved:
                capture = flow_ref(saved) | {
                    "status": saved["status"],
                    "stale": bool(saved["missing"] or saved["gen"] != p.generation),
                }
        path = saved["path"] if capture else request["path"]
        key = reference_key(request["origin"], path, request["method"])
        ref = refs.get(key)
        items.append(
            {
                "id": request["event_id"],
                "method": request["method"],
                "path": shown(paths, request["origin"], path if paths else request["path"]),
                "at": request["at"],
                "flow": capture,
                "state": match["state"],
                "ref": show_reference_paths(paths, ref) if ref else None,
            }
        )
    return {"action": json.loads(action["payload"]).get("label"), "requests": items}


def csv_value(value):
    value = str(value)
    return (
        "'" + value
        if value.lstrip().startswith(("=", "+", "-", "@"))
        or value.startswith(("\t", "\r", "\n"))
        else value
    )


def router(project, display):
    api = APIRouter()
    base = "/api/v1/projects/{pid}/map"

    @api.get("/map")
    def page():
        return FileResponse(APP / "system-map.html")

    @api.get("/map.js")
    def script():
        return FileResponse(APP / "system-map.js", media_type="text/javascript")

    @api.get("/map/sitemap.js")
    def sitemap_script():
        return FileResponse(APP / "sitemap-ui.js", media_type="text/javascript")

    @api.get("/map/cards.js")
    def cards_script():
        return FileResponse(APP / "map-cards.js", media_type="text/javascript")

    @api.get("/map/cards.css")
    def cards_style():
        return FileResponse(APP / "map-cards.css", media_type="text/css")

    @api.get(base + "/sessions/{sid}/cards")
    def cards(pid: str, sid: UUID, target=Depends(parse_target)):
        return session_cards(project(pid), str(sid), display(pid), target)

    @api.get(base + "/sitemap")
    def sitemap(
        pid: str, target=Depends(parse_target), limit: int | None = Query(None, ge=1, le=200),
        offset: int = Query(0, ge=0), q: str = Query("", max_length=200),
    ):
        return sitemap_index(project(pid), display(pid), target, limit, offset, q)

    @api.post(base + "/sitemap/tree")
    def path_tree(pid: str, body: SitemapTreeQuery, target=Depends(parse_target)):
        return sitemap_tree(project(pid), display(pid), target, body)

    @api.get(base + "/sitemap/{eid}/calls")
    def callers(pid: str, eid: int, session: UUID | None = None, target=Depends(parse_target)):
        return endpoint_callers(
            project(pid), eid, str(session) if session else None, display(pid), target
        )

    @api.get("/map/cytoscape.js")
    def graph_library():
        suffix = Path("cytoscape/dist/cytoscape.min.js")
        modules = os.environ.get("WEBMAP_NODE_MODULES")
        candidates = [
            APP.parent / "node_modules" / suffix,
            Path.cwd() / "backend/node_modules" / suffix,
        ]
        if modules:
            candidates.insert(0, Path(modules) / suffix)
        client = next((path for path in candidates if path.is_file()), candidates[0])
        if not client.is_file():
            raise HTTPException(404, "npm --prefix backend ci")
        return FileResponse(client, media_type="text/javascript")

    @api.get(base + "/graph")
    def graph(
        pid: str,
        session: UUID | None = None,
        category: Filter = "all",
        q: str = Query("", max_length=200),
        offset: int = Query(0, ge=0),
        focus: int | None = Query(None, ge=1),
        target=Depends(parse_target),
    ):
        p = project(pid)
        return graph_data(
            p,
            str(session) if session else None,
            category,
            q,
            offset,
            display(pid),
            focus,
            target,
        )

    @api.get(base + "/overview")
    def stats(
        pid: str, q: str = Query("", max_length=200), session: UUID | None = None,
        target=Depends(parse_target),
    ):
        return overview(
            project(pid), q, str(session) if session else None, display(pid), target
        )

    @api.get(base + "/actions/{session}/{event_id}")
    def action(pid: str, session: UUID, event_id: UUID):
        p = project(pid)
        paths = display(pid)
        with connect(p) as db:
            db.execute("BEGIN")
            return action_detail(db, p, str(session), str(event_id), paths)

    @api.get(base + "/references/{key}")
    def reference(pid: str, key: str, session: UUID | None = None, target=Depends(parse_target)):
        p = project(pid)
        paths = display(pid)
        with connect(p) as db:
            db.execute("BEGIN")
            refs, _ = catalog(db, p, str(session) if session else None)
            ref = refs.get(key)
            if ref is None or not bind_target(db, p, paths, target)(ref["origin"], ref["path"]):
                raise HTTPException(404)
            return show_reference_paths(paths, ref)

    @api.patch(base + "/references/{key}")
    def review(pid: str, key: str, body: ApiReview):
        p = project(pid)
        with connect(p) as db:
            db.execute("BEGIN IMMEDIATE")
            refs, _ = catalog(db, p)
            if key not in refs:
                raise HTTPException(404)
            db.execute(
                """INSERT INTO api_map_reviews VALUES (?,?,?,?)
                ON CONFLICT(key) DO UPDATE SET state=excluded.state,evidence=excluded.evidence,
                reviewed_at=excluded.reviewed_at""",
                (
                    key,
                    body.state,
                    json.dumps(
                        {
                            field: refs[key][field]
                            for field in ("origin", "path", "method", "evidence")
                        }
                    ),
                    datetime.now(UTC).isoformat(),
                ),
            )
            if body.note is not None:
                db.execute(
                    "INSERT INTO api_review_notes VALUES(?,?) ON CONFLICT(key) DO UPDATE SET note=excluded.note",
                    (key, redact_note(body.note)),
                )
            bump(db, "map_revision")
        return {
            "state": body.state,
            "note": redact_note(body.note) if body.note is not None else None,
        }

    @api.get(base + "/roles")
    def roles(pid: str, left: UUID, right: UUID, offset: int = Query(0, ge=0)):
        return compare_roles(project(pid), str(left), str(right), offset, display(pid))

    @api.get(base + "/settings")
    def settings(pid: str):
        p = project(pid)
        return {
            "origins": sorted(p.origins),
            "browser_labels": p.browser_labels,
            "groups": p.groups,
            "generation": p.generation,
            "sync_interval_seconds": p.interval,
            "reconcile_seconds": p.reconcile,
            "gori_project_file": p.source.name,
            "window_ms": p.correlation_window_ms,
            "clock_offset_ms": p.correlation_offset_ms,
        }

    @api.get(base + "/review.csv")
    def review_export(pid: str, target=Depends(parse_target)):
        p = project(pid)
        stream = io.StringIO()
        writer = csv.writer(stream)
        writer.writerow(
            [
                "origin",
                "method",
                "path",
                "review",
                "reviewed_at",
                "last_seen",
                "latest_flow",
                "js_positions",
                "note",
            ]
        )
        with connect(p) as db:
            matches = bind_target(db, p, {}, target)
            refs, _ = catalog(db, p)
            for ref in sorted(
                refs.values(), key=lambda r: (r["origin"], r["path"], r["method"] or "")
            ):
                if ref["reviewed_at"] is None or not matches(ref["origin"], ref["path"]):
                    continue
                latest = db.execute(
                    """SELECT f.fid FROM flows f JOIN endpoints e ON e.id=f.ep
                    WHERE e.origin=? AND e.path=? AND e.method=? AND f.gen=? AND f.missing=0
                    ORDER BY f.stamp DESC,f.fid DESC LIMIT 1""",
                    (ref["origin"], ref["path"], ref["method"], p.generation),
                ).fetchone()
                positions = {
                    (item["file"], item.get("line") or 0)
                    for item in ref["evidence"] + ref["previous_evidence"]
                }
                js = ", ".join(f"{name}:{line}" for name, line in sorted(positions))
                writer.writerow(
                    [
                        csv_value(v)
                        for v in (
                            ref["origin"],
                            ref["method"] or "",
                            ref["path"],
                            ref["review"],
                            ref["reviewed_at"],
                            ref["last_seen"] or "",
                            latest[0] if latest else "",
                            js,
                            ref["note"],
                        )
                    ]
                )
        return Response(
            "\ufeff" + stream.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="api-review.csv"'},
        )

    @api.get(base + "/inventory.csv")
    def export(pid: str, target=Depends(parse_target)):
        p = project(pid)
        stream = io.StringIO()
        writer = csv.writer(stream)
        writer.writerow(["origin", "method", "path", "first_seen", "last_seen"])
        with connect(p) as db:
            bind_target(db, p, {}, target)
            for row in db.execute(
                """SELECT origin,method,canonical,min(first_seen),max(last_seen) FROM current_routes
                   WHERE webmap_target(origin,path) GROUP BY origin,method,canonical
                   ORDER BY origin,canonical,method"""
            ):
                writer.writerow([csv_value(v) for v in row])
        return Response(
            "\ufeff" + stream.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="api-inventory.csv"'},
        )

    return api
