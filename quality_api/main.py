"""Demo Quality API: a stand-in for the factory's SPC system.

Read-only. Every response uses the envelope {success, data, error, traceId}; the trace id is
also returned in the X-Trace-Id header. Permission is checked per plant on every request.
"""

from __future__ import annotations

import logging
import os
import re
import uuid
from contextvars import ContextVar

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from spc.rules import Limits, Point, cpk, evaluate

from . import data
from .auth import User, user_for

log = logging.getLogger("quality_api")
trace_id_var: ContextVar[str] = ContextVar("trace_id", default="")
TRACEPARENT = re.compile(r"^[0-9a-f]{2}-([0-9a-f]{32})-[0-9a-f]{16}-[0-9a-f]{2}$")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: list | None = None):
        self.status, self.code, self.message, self.details = status, code, message, details


def ok(payload, status: int = 200, pagination: dict | None = None, warnings: list | None = None) -> JSONResponse:
    body = {"success": True, "data": payload, "error": None, "traceId": trace_id_var.get()}
    if pagination is not None:
        body["pagination"] = pagination
    if warnings:
        body["warnings"] = warnings
    return JSONResponse(body, status_code=status)


def fail(status: int, code: str, message: str, details: list | None = None) -> JSONResponse:
    err = {"code": code, "message": message}
    if details:
        err["details"] = details
    return JSONResponse({"success": False, "data": None, "error": err, "traceId": trace_id_var.get()}, status_code=status)


def create_app(db_path: str | None = None) -> FastAPI:
    app = FastAPI(title="Factory Quality API (demo)", version="0.1.0")
    conn = data.connect(db_path or os.environ.get("QUALITY_DB", "data/quality.db"))
    app.state.conn = conn

    @app.middleware("http")
    async def trace(request: Request, call_next):
        m = TRACEPARENT.match(request.headers.get("traceparent", ""))
        tid = m.group(1) if m else uuid.uuid4().hex
        trace_id_var.set(tid)
        response = await call_next(request)
        response.headers["X-Trace-Id"] = tid
        return response

    @app.exception_handler(ApiError)
    async def api_error(_: Request, exc: ApiError):
        return fail(exc.status, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def validation(_: Request, exc: RequestValidationError):
        details = [
            {"field": ".".join(str(p) for p in e["loc"][1:]), "code": "INVALID_VALUE", "message": e["msg"]}
            for e in exc.errors()
        ]
        return fail(422, "VALIDATION_FAILED", "Request validation failed", details)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, exc: StarletteHTTPException):
        codes = {401: "UNAUTHORIZED", 403: "FORBIDDEN", 404: "NOT_FOUND", 405: "BAD_REQUEST"}
        return fail(exc.status_code, codes.get(exc.status_code, "BAD_REQUEST"), str(exc.detail))

    @app.exception_handler(Exception)
    async def unhandled(_: Request, exc: Exception):
        log.exception("unhandled error traceId=%s", trace_id_var.get())
        return fail(500, "INTERNAL_ERROR", "Unexpected error")

    def current_user(request: Request) -> User:
        user = user_for(request.headers.get("authorization"))
        if user is None:
            raise ApiError(401, "UNAUTHORIZED", "Missing or invalid token")
        return user

    def machine_for(user: User, machine: str) -> tuple[str, str, list[str]]:
        if machine not in data.MACHINES:
            raise ApiError(404, "MACHINE_NOT_FOUND", f"Machine {machine} does not exist")
        plant, process, items = data.MACHINES[machine]
        if plant not in user.plants:
            raise ApiError(403, "FORBIDDEN", f"No access to plant {plant}")
        return plant, process, items

    def check_item(machine: str, item: str, items: list[str]) -> None:
        if item not in items:
            raise ApiError(422, "VALIDATION_FAILED", "Request validation failed",
                           [{"field": "item", "code": "INVALID_VALUE", "message": f"{machine} measures {', '.join(items)}"}])

    def load_points(machine: str, item: str, lots: int):
        rows = conn.execute(
            "SELECT l.lot_id, l.seq, l.measured_at, m.mean, m.min, m.max, m.readings FROM measurements m "
            "JOIN lots l USING (lot_id) WHERE l.machine = ? AND m.item = ? ORDER BY l.seq DESC LIMIT ?",
            (machine, item, lots),
        ).fetchall()
        return list(reversed(rows))

    def limits_for(machine: str, item: str) -> Limits:
        r = conn.execute("SELECT * FROM control_limits WHERE machine = ? AND item = ?", (machine, item)).fetchone()
        return Limits(center=r["center"], ucl=r["ucl"], lcl=r["lcl"], usl=r["usl"], lsl=r["lsl"])

    @app.get("/api/v1/quality/meta/machines", operation_id="listMachines", summary="Machines the caller can read")
    def list_machines(request: Request, page: int = Query(1, ge=1), pageSize: int = Query(20, ge=1)):
        user = current_user(request)
        warnings = None
        if pageSize > 100:
            pageSize, warnings = 100, [{"code": "PAGE_SIZE_LIMITED", "message": "pageSize was reduced to 100"}]
        rows = [
            {"machine": m, "plant": p, "process": proc, "items": items}
            for m, (p, proc, items) in data.MACHINES.items() if p in user.plants
        ]
        chunk = rows[(page - 1) * pageSize : page * pageSize]
        return ok(chunk, pagination={"page": page, "pageSize": pageSize, "total": len(rows),
                                     "hasNext": page * pageSize < len(rows)}, warnings=warnings)

    @app.get("/api/v1/quality/spc/control-chart", operation_id="getControlChart",
             summary="X-bar chart points, limits and rule violations")
    def control_chart(request: Request, machine: str, item: str, lots: int = Query(30, ge=5, le=100)):
        user = current_user(request)
        plant, _, items = machine_for(user, machine)
        check_item(machine, item, items)
        rows = load_points(machine, item, lots)
        lim = limits_for(machine, item)
        violations = evaluate([Point(r["lot_id"], r["mean"], r["min"], r["max"]) for r in rows], lim)
        return ok({
            "machine": machine, "plant": plant, "item": item,
            "limits": {"center": lim.center, "ucl": lim.ucl, "lcl": lim.lcl, "usl": lim.usl, "lsl": lim.lsl},
            "points": [{"lotId": r["lot_id"], "seq": r["seq"], "measuredAt": r["measured_at"],
                        "mean": r["mean"], "min": r["min"], "max": r["max"]} for r in rows],
            "violations": [{"rule": v.rule, "lotId": v.lot_id, "detail": v.detail} for v in violations],
        })

    @app.get("/api/v1/quality/spc/cpk-trend", operation_id="getCpkTrend", summary="Cpk per window of lots")
    def cpk_trend(request: Request, machine: str, item: str, window: int = Query(10, ge=5, le=30)):
        user = current_user(request)
        plant, _, items = machine_for(user, machine)
        check_item(machine, item, items)
        rows = load_points(machine, item, 100)
        lim = limits_for(machine, item)
        out = []
        # windows are aligned to the newest lot so the latest window is always complete
        for end in range(len(rows), window - 1, -window):
            chunk = rows[end - window : end]
            value = cpk([[float(x) for x in r["readings"].split(",")] for r in chunk], lim.usl, lim.lsl)
            out.append({"fromLot": chunk[0]["lot_id"], "toLot": chunk[-1]["lot_id"],
                        "cpk": None if value is None else round(value, 2)})
        out.reverse()
        return ok({"machine": machine, "plant": plant, "item": item, "window": window, "trend": out})

    @app.get("/api/v1/quality/lots/{lot_id}", operation_id="getLot", summary="All measured items for one lot")
    def get_lot(request: Request, lot_id: str):
        user = current_user(request)
        lot = conn.execute("SELECT * FROM lots WHERE lot_id = ?", (lot_id,)).fetchone()
        if lot is None:
            raise ApiError(404, "LOT_NOT_FOUND", f"Lot {lot_id} does not exist")
        if lot["plant"] not in user.plants:
            raise ApiError(403, "FORBIDDEN", f"No access to plant {lot['plant']}")
        results = []
        for m in conn.execute("SELECT * FROM measurements WHERE lot_id = ?", (lot_id,)).fetchall():
            lim = limits_for(lot["machine"], m["item"])
            results.append({"item": m["item"], "mean": m["mean"], "min": m["min"], "max": m["max"],
                            "sigmaFromCenter": round((m["mean"] - lim.center) / lim.sigma, 2),
                            "limits": {"center": lim.center, "ucl": lim.ucl, "lcl": lim.lcl, "usl": lim.usl, "lsl": lim.lsl}})
        return ok({"lotId": lot_id, "plant": lot["plant"], "machine": lot["machine"], "product": lot["product"],
                   "measuredAt": lot["measured_at"], "results": results})

    return app
