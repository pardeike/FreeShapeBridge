"""Bounded in-session receipts for checked edits and opt-in local profiling."""
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os
from time import perf_counter

from lib_gab import Tool, ToolError

from . import checked, profiles

_active = ContextVar("bridge_timings", default=None)


@contextmanager
def timing(stage):
    record = _active.get()
    if record is None:
        yield
        return
    start = perf_counter()
    try:
        yield
    finally:
        record[stage] += (perf_counter()-start)*1000


def register(server, window, dispatch, batch):
    receipts = OrderedDict()
    profile = os.environ.get("FREESHAPE_BRIDGE_TIMINGS")
    identifier = dict(type="string", minLength=1, maxLength=100)

    def register_edit(name, description, schema, action):
        schema["properties"]["operation_id"] = identifier

        def handle(args):
            payload = dict(args)
            key = payload.pop("operation_id", None)
            if "operation_id" in args and (not isinstance(key, str) or not 1 <= len(key) <= 100):
                raise ToolError("Provide a nonempty operation_id up to 100 characters.")
            digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest() if key else None
            start = perf_counter()
            def perform():
                if key and key in receipts:
                    old = receipts[key]
                    if old["digest"] != digest or old["operation"] != name:
                        raise ToolError("Operation ID already used with different arguments.")
                    return old["outcome"], None
                record = None
                if profile:
                    record = dict(operation=name, dispatch_ms=(perf_counter()-start)*1000,
                                  measurement_ms=0., compute_ms=0., serialization_ms=0.)
                token = _active.set(record)
                try:
                    with timing("compute_ms"):
                        result = action(window, payload)
                    outcome = dict(code="OK", result=result)
                except checked.EditError as exc:
                    outcome = dict(code=exc.detail["code"], error=str(exc))
                except ToolError as exc:
                    outcome = dict(code="INVALID_ARGUMENT", error=str(exc))
                finally:
                    _active.reset(token)
                if key:
                    receipts[key] = dict(digest=digest, operation=name, outcome=outcome)
                    if len(receipts) > 32:
                        receipts.popitem(last=False)
                return outcome, record
            outcome, record = dispatch(perform)
            if record is not None:
                record["compute_ms"] -= record["measurement_ms"]
                started = perf_counter()
                record["response_bytes"] = len(json.dumps(outcome.get("result", outcome.get("error")),
                                                          separators=(",", ":"), ensure_ascii=False).encode())
                record["serialization_ms"] = (perf_counter()-started)*1000
                record.update(code=outcome["code"], steps=len(payload.get("steps", []))
                              if isinstance(payload.get("steps"), list) else 0)
                try:
                    with open(profile, "a", encoding="utf-8") as stream:
                        stream.write(json.dumps(record) + "\n")
                except OSError:
                    pass
            if "error" in outcome:
                raise ToolError(outcome["error"])
            return outcome["result"]
        server.register_tool(Tool(name, description, schema, handle))

    def lookup(args):
        if set(args) != {"operation_id"} or not isinstance(args["operation_id"], str):
            raise ToolError("Provide operation_id.")
        def read():
            receipt = receipts.get(args["operation_id"])
            return receipt["outcome"] if receipt else {"code": "UNKNOWN", "next_action": "Inspect before retrying."}
        return dispatch(read)

    def solid(window, args):
        if "profile" not in args or args.keys() - {"profile", "document_id", "if_revision", "expect"}:
            raise ToolError("Provide document_id, if_revision, profile and optional expect.")
        return checked.apply(window, dict(operation="feature/profile_solid",
            args={"profile": args["profile"]}, **{k: v for k, v in args.items() if k != "profile"}))

    register_edit("feature/profile_solid", "Create, add or cut an editable solid in one undo step. "
                  "Use one section with depth_mm for extrusion, 2–6 ordered sections for a smooth loft. "
                  "x_mm/y_mm locate a rectangle's lower left or circle centre. Offsets follow Top +Z, "
                  "Front -Y, Right +X. Use #variables for size, offset and depth. Inspect to refresh IDs.",
                  checked.object_schema(dict(document_id=identifier, if_revision=identifier,
                                             profile=profiles.schema(), expect=checked.expectation_schema()),
                                        ["document_id", "if_revision", "profile"]), solid)
    register_edit("document/apply", "Check one studio edit before commit. Use current revision, mm and mm³. "
                  "Use operation_id to recover a lost response.", checked.schema(), checked.apply)
    register_edit("document/batch", "Preflight up to 8 edits. Use zero-based from_step for prior sketch or feature IDs. "
                  "Inspect committed steps on failure. Supply operation_id for recovery.", batch.schema(), batch.run)
    server.register_tool(Tool("document/outcome", "Read one of the last 32 named edit outcomes in this session.",
                              checked.object_schema({"operation_id": identifier}, ["operation_id"]), lookup))
