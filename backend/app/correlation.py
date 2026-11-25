"""P3 브라우저 요청과 이미 수집한 Gori 관찰을 비교한다."""

import json
import sqlite3
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from .store import bump, connect

SUGGESTED = "SUGGESTED"


def ms(value):
    return round(datetime.fromisoformat(value).timestamp() * 1000)


def flow_id(row):
    return row["gen"], row["source"], row["fid"]


def request_key(e):
    return e["tab"], e["frame"], e["request_id"], e["redirect_step"]


def view_key(e):
    return e["tab"], e["frame"], e["document"], e["origin"]


def score_candidates(db, p, req, reply):
    if not req["method"] or reply and reply["result"] in {"cache", "error"}:
        return [], False
    corrected = ms(req["at"]) + p.correlation_offset_ms
    rows = db.execute(
        """
        SELECT k.*, f.status, f.ep AS endpoint_id, f.stamp FROM flow_match_keys k
        JOIN flows f USING(gen,source,fid)
        WHERE k.origin=? AND k.method=? AND k.path=? AND k.stamp_ms BETWEEN ? AND ?
        AND k.gen=? AND k.source='proxy' AND f.missing=0
        ORDER BY abs(k.stamp_ms-?), k.fid LIMIT 51
        """,
        (
            req["origin"],
            req["method"],
            req["path"],
            corrected - p.correlation_window_ms,
            corrected + p.correlation_window_ms,
            p.generation,
            corrected,
        ),
    ).fetchall()
    status = reply["status"] if reply else None
    results = []
    for row in rows[:50]:
        if set(req["query_keys"]) != set(json.loads(row["query_keys"])):
            continue
        if status is not None and row["status"] is not None and status != row["status"]:
            continue
        difference = abs(row["stamp_ms"] - corrected)
        status_match = status is not None and row["status"] == status
        evidence = ["method", "origin", "path", "query_keys", "time_window"]
        if status_match:
            evidence.append("status")
        results.append(
            {
                "gen": row["gen"],
                "source": row["source"],
                "fid": row["fid"],
                "endpoint_id": row["endpoint_id"],
                "status": row["status"],
                "stamp": row["stamp"],
                "delta_ms": difference,
                "score": 90
                + (10 if difference <= 250 else 3)
                + (5 if status_match else 0),
                "evidence": evidence,
            }
        )
    results.sort(key=lambda row: (-row["score"], row["delta_ms"], row["fid"]))
    return results, len(rows) > 50


def recompute(p, sid):
    with connect(p) as db:
        db.execute("BEGIN IMMEDIATE")
        session = db.execute(
            "SELECT * FROM browser_sessions WHERE id=?", (sid,)
        ).fetchone()
        if not session:
            raise HTTPException(404)
        events = [
            json.loads(row[0])
            for row in db.execute(
                "SELECT payload FROM browser_events WHERE session=? ORDER BY at,sequence LIMIT 20001",
                (sid,),
            )
        ]
        if len(events) > 20000:
            raise HTTPException(
                413, "이 세션은 검토 한도인 20,000개 이벤트를 초과합니다."
            )
        responses = {
            request_key(e): e for e in events if e["kind"] == "NETWORK_RESPONSE"
        }
        reviews = {}
        for row in db.execute(
            "SELECT * FROM correlation_reviews WHERE session=?", (sid,)
        ):
            reviews.setdefault(row["request"], {})[flow_id(row)] = (
                row["state"],
                row["reviewed_at"],
            )
        proposed, flow_counts, repeated = [], Counter(), Counter()
        actions, started, completed = {}, {}, {}
        for e in events:
            key = view_key(e)
            if e["kind"] in {"CLICK", "PAGE_VIEW", "SPA_NAVIGATION", "VIEW_CHANGE"}:
                actions.setdefault(key, []).append(e)
            if e["kind"] == "NETWORK_RESPONSE" and e["resource"] == "xmlhttprequest":
                request = started.get(request_key(e))
                if request and e["result"] in {"complete", "cache"}:
                    completed[key] = (ms(request["at"]), ms(e["at"]))
            if e["kind"] != "NETWORK_REQUEST":
                continue
            if e["request_id"]:
                started[request_key(e)] = e
            req_id = e["event_id"]
            reply = responses.get(request_key(e)) if e["request_id"] else None
            candidates, truncated = score_candidates(db, p, e, reply)
            for c in candidates:
                flow_counts[flow_id(c)] += 1
            recent = [
                a
                for a in actions.get(key, ())[-3:]
                if 0 <= ms(e["at"]) - ms(a["at"]) <= 2000
            ]
            clicks = [a for a in recent if a["kind"] == "CLICK"]
            done = completed.get(key)
            separated = (
                done
                and len(clicks) >= 2
                and ms(clicks[-2]["at"]) <= done[0] <= done[1] <= ms(clicks[-1]["at"])
            )
            action = recent[-1] if recent and (len(clicks) <= 1 or separated) else None
            if (
                action
                and e["resource"] in {"xmlhttprequest", "main_frame", "sub_frame"}
                and not e["redirect_step"]
            ):
                action_request = (
                    action["event_id"],
                    e["origin"],
                    e["method"],
                    e["path"],
                )
                repeated[action_request] += 1
            else:
                action, action_request = None, None
            proposed.append((req_id, e, candidates, truncated, action, action_request))

        changed = False
        for req_id, e, candidates, truncated, action, action_request in proposed:
            decisions = reviews.get(req_id, {})
            for candidate in candidates:
                review = decisions.get(flow_id(candidate))
                candidate["review"], candidate["reviewed_at"] = review or (None, None)
                candidate["shared"] = flow_counts[flow_id(candidate)] > 1
            active = [c for c in candidates if c["review"] != "REJECTED"]
            verified = next(
                (c for c in active if c["review"] == "MANUAL_VERIFIED"), None
            )
            stale = []
            for key, (state, when) in decisions.items():
                if key not in {flow_id(c) for c in candidates}:
                    stale.append(
                        {
                            "gen": key[0],
                            "source": key[1],
                            "fid": key[2],
                            "review": state,
                            "reviewed_at": when,
                        }
                    )
            selected = None
            if verified:
                state, selected = "MANUAL_VERIFIED", verified
            elif any(c["review"] == "MANUAL_VERIFIED" for c in stale):
                state = "STALE_REVIEW"
            elif (
                len(active) == 1
                and active[0]["score"] >= 90
                and not active[0]["shared"]
                and not truncated
                and "{masked}" not in e["path"]
            ):
                state, selected = "MATCHED", active[0]
            elif active or truncated:
                state = "AMBIGUOUS"
            else:
                state = "REJECTED" if decisions else "UNMATCHED"
            temporal = None
            if selected and action and repeated[action_request] == 1:
                temporal = {
                    "event_id": action["event_id"],
                    "kind": action["kind"],
                    "label": action["label"],
                    "at": action["at"],
                    "relation": "TEMPORAL_ASSOCIATION",
                }
            payload = {
                "request": req_id,
                "state": state,
                "method": e["method"],
                "origin": e["origin"],
                "path": e["path"],
                "at": e["at"],
                "redirect_step": e["redirect_step"],
                "candidates": candidates,
                "selected": selected,
                "previous_reviews": stale,
                "truncated": truncated,
                "temporal": temporal,
                "group": {
                    "label": session["feature"]
                    or (action["path"] if action else e["path"]),
                    "provenance": "MANUAL" if session["feature"] else SUGGESTED,
                },
            }
            updated = db.execute(
                """INSERT INTO correlations(request,session,payload) VALUES(?,?,?)
                ON CONFLICT(request) DO UPDATE SET payload=excluded.payload WHERE correlations.payload<>excluded.payload""",
                (req_id, sid, json.dumps(payload, ensure_ascii=False)),
            )
            changed |= updated.rowcount > 0
        if changed:
            bump(db, "map_revision")
    return {"requests": len(proposed)}


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    gen: int = Field(ge=1)
    source: Literal["proxy"]
    fid: int = Field(ge=1)
    decision: Literal["MANUAL_VERIFIED", "REJECTED"]


def save_review(p, request_id, review):
    with connect(p) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT session,payload FROM correlations WHERE request=?", (request_id,)
        ).fetchone()
        if not row:
            raise HTTPException(404)
        key = review.gen, review.source, review.fid
        payload = json.loads(row["payload"])
        if key not in {flow_id(c) for c in payload["candidates"]}:
            raise HTTPException(409, "현재 요청의 후보를 먼저 갱신하세요.")
        if (
            review.decision == "MANUAL_VERIFIED"
            and not db.execute(
                "SELECT 1 FROM flows WHERE gen=? AND source=? AND fid=? AND missing=0 AND gen=?",
                (*key, p.generation),
            ).fetchone()
        ):
            raise HTTPException(409, "이전 세대 또는 원본이 사라진 Flow입니다.")
        try:
            db.execute(
                """INSERT INTO correlation_reviews VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(request,gen,source,fid) DO UPDATE SET state=excluded.state,reviewed_at=excluded.reviewed_at""",
                (
                    request_id,
                    row["session"],
                    *key,
                    review.decision,
                    datetime.now(UTC).isoformat(),
                ),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(
                409, "이미 다른 연결이 확인됐습니다. 기존 확인을 먼저 거부하세요."
            ) from None
    return recompute(p, row["session"])


def router(project, display):
    api = APIRouter()

    @api.get("/correlations")
    def page():
        return FileResponse(Path(__file__).with_name("correlations.html"))

    @api.get("/correlations.js")
    def script():
        return FileResponse(
            Path(__file__).with_name("correlations.js"), media_type="text/javascript"
        )

    base = "/api/v1/projects/{pid}"

    @api.post(base + "/browser/sessions/{sid}/correlations")
    def compute(pid: str, sid: UUID):
        return recompute(project(pid), str(sid))

    @api.get(base + "/correlations")
    def results(
        pid: str,
        session: UUID,
        state: Literal[
            "MATCHED",
            "AMBIGUOUS",
            "UNMATCHED",
            "MANUAL_VERIFIED",
            "REJECTED",
            "STALE_REVIEW",
        ]
        | None = None,
        offset: int = Query(0, ge=0),
    ):
        p = project(pid)
        paths = display(pid)
        with connect(p) as db:
            result = []
            for row in db.execute(
                """SELECT c.payload,ep.path FROM correlations c
                JOIN browser_events e ON e.id=c.request
                LEFT JOIN flows f ON f.fid=json_extract(c.payload,'$.selected.fid')
                  AND f.source=json_extract(c.payload,'$.selected.source')
                  AND f.gen=json_extract(c.payload,'$.selected.gen') AND f.gen=? AND f.missing=0
                LEFT JOIN endpoints ep ON ep.id=f.ep
                WHERE c.session=? AND (? IS NULL OR json_extract(c.payload,'$.state')=?)
                ORDER BY e.at,e.sequence LIMIT 50 OFFSET ?""",
                (p.generation, str(session), state, state, offset),
            ):
                item = json.loads(row[0])
                alias = paths.get((item["origin"], row[1]))
                if alias:
                    item["path"] = alias
                result.append(item)
            return result

    @api.patch(base + "/correlations/{cid}")
    def review(pid: str, cid: UUID, body: Review):
        return save_review(project(pid), str(cid), body)

    return api
