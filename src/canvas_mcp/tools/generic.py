"""SPIKE: guarded generic Canvas toolset on the upstream core.

    canvas_read(path, query, all_pages, fields)
    canvas_prepare_write(method, path, body)  -> one-time preview_id, changes nothing
    canvas_apply_write(preview_id)            -> sends once, then reads the target back

Reused from upstream: core.client (transport, pagination, pinned base URL, no redirects,
audit hook), core.write_confirmation.ConfirmationGuard (single-use, expiring, content-bound
tokens), core.write_outcome (dispatch evidence), core.guarded_edit._same_value (field
comparison) and core.untrusted_content.fence_untrusted (read output fencing).

New here: the path lock (relative /api/v1 paths only, no percent-encoding, credential
endpoint deny list, no as_user_id masquerading), field projection, the preview store, and the read-back report.
"""

import json
import re
from typing import Any

from fastmcp import FastMCP
from mcp.types import ToolAnnotations

from ..core.client import fetch_all_paginated_results, make_canvas_request
from ..core.guarded_edit import _same_value
from ..core.untrusted_content import fence_untrusted
from ..core.write_confirmation import ConfirmationGuard
from ..core.write_outcome import RequestFailure, WriteOutcome

WRITE_METHODS = ("POST", "PUT", "DELETE")  # upstream's client has no PATCH
MAX_BODY_BYTES = 256 * 1024
_SEGMENT = re.compile(r"^[A-Za-z0-9_\-.:~@!$&'()*+,;=]+$")
DENIED_PATHS = (
    re.compile(r"^/users/[^/]+/tokens([/.]|$)"),
    re.compile(r"^/(accounts/[^/]+/)?developer_keys([/.]|$)"),
    re.compile(r"^/login([/.]|$)"),
    re.compile(r"^/inst_access_tokens([/.]|$)"),
    re.compile(r"^/jwts([/.]|$)"),
    re.compile(r"^/(accounts|users)/[^/]+/logins([/.]|$)"),
    re.compile(r"^/users/[^/]+/communication_channels([/.]|$)"),   # a new channel can reset a password
    re.compile(r"^/accounts/[^/]+/(admins|authentication_providers|external_tools|"
               r"lti_registrations|sis_imports)([/.]|$)"),
)
MASQUERADE_PARAM = "as_user_id"     # acting as another user is never something the model may choose

_GUARD = ConfirmationGuard(ttl_seconds=600, nothing_done="Nothing was sent.")
_PREVIEWS: dict[str, dict[str, Any]] = {}


class Refused(Exception):
    """Validation failed before anything was sent."""


def normalize_path(path: Any) -> str:
    """'courses/1', '/api/v1/courses/1' -> '/courses/1' (relative to the pinned /api/v1)."""
    if not isinstance(path, str) or not path.strip():
        raise Refused("path must be a non-empty string")
    raw = path.strip()
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw) or "\\" in raw:
        raise Refused("path contains whitespace, control characters or a backslash")
    if "?" in raw or "#" in raw:
        raise Refused("put query parameters in `query`, not in the path")
    if "%" in raw:
        raise Refused("percent-encoding is not allowed in the path")
    if "://" in raw or raw.startswith("//") or ":" in raw.split("/")[0]:
        raise Refused("path must be relative to the Canvas API, not a URL")
    segments = raw.strip("/").split("/")
    if any(s in ("", ".", "..") for s in segments):
        raise Refused("path must not contain empty, '.' or '..' segments")
    if not all(_SEGMENT.match(s) for s in segments):
        raise Refused("path contains characters that are not allowed in a Canvas API path")
    if segments[:2] == ["api", "v1"]:
        segments = segments[2:]
    elif segments[0] == "api":
        raise Refused("only the Canvas REST API under /api/v1 is reachable")
    if not segments:
        raise Refused("path names no Canvas resource")
    npath = "/" + "/".join(segments)
    if any(rule.match(npath) for rule in DENIED_PATHS):
        raise Refused(f"{npath} is refused: it can create or reveal credentials")
    return npath


def refuse_masquerade(params: Any) -> None:
    if isinstance(params, dict) and any(
            str(key).split("[")[0].strip().lower() == MASQUERADE_PARAM for key in params):
        raise Refused(f"{MASQUERADE_PARAM} is not allowed: this server acts only as the token's own user")


def project(data: Any, fields: list[str] | None) -> Any:
    if fields is None:
        return data
    if not fields or not all(isinstance(f, str) and f.strip() for f in fields):
        raise Refused('fields must be a non-empty list of names, e.g. ["id", "name"]')

    def pick(obj: Any, dotted: str) -> Any:
        for part in dotted.strip().split("."):
            obj = obj.get(part) if isinstance(obj, dict) else None
        return obj

    if isinstance(data, list):
        return [{f: pick(item, f) for f in fields} for item in data]
    return {f: pick(data, f) for f in fields} if isinstance(data, dict) else data


def _failure(response: Any) -> str | None:
    return str(response["error"]) if isinstance(response, dict) and "error" in response else None


def _leaves(obj: Any, prefix: str = "") -> dict[str, Any]:
    if not isinstance(obj, dict):
        return {prefix: obj}
    out: dict[str, Any] = {}
    for key, value in obj.items():
        out.update(_leaves(value, key if not prefix else f"{prefix}.{key}"))
    return out


def compare_fields(body: dict[str, Any] | None, after: Any) -> list[dict[str, Any]]:
    """Each requested leaf, compared by name with the read-back object. Canvas wraps write
    bodies ({"assignment": {...}}) but not read-backs, so the leaf name is the key. A leaf
    the object does not expose proves nothing: match is None."""
    rows = []
    exposed = after if isinstance(after, dict) else {}
    for dotted, sent in sorted(_leaves(body or {}).items()):
        leaf = dotted.split(".")[-1]
        match = _same_value(leaf, sent, exposed[leaf]) if leaf in exposed else None
        rows.append({"field": dotted, "requested": sent, "after": exposed.get(leaf), "match": match})
    return rows


def _dump(result: dict[str, Any]) -> str:
    return json.dumps(result, indent=1, default=str)


def _refused(message: str) -> str:
    return _dump({"ok": False, "outcome": "refused", "error": message})


def register_generic_tools(mcp: FastMCP) -> None:
    """Register the three guarded generic tools."""

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
    async def canvas_read(path: str, query: dict[str, Any] | None = None,
                          all_pages: bool = False, fields: list[str] | None = None) -> str:
        """GET a Canvas API path such as "courses" or "courses/123/assignments".

        Args:
            path: relative Canvas API path (no host, no query string).
            query: query parameters, e.g. {"per_page": 100, "include[]": ["term"]}.
            all_pages: follow next links on the same host and return one list.
            fields: keep only these dot-path fields, e.g. ["id", "name", "due_at"].
        """
        try:
            npath = normalize_path(path)
            refuse_masquerade(query)
            project(None, fields)
        except Refused as err:
            return _refused(str(err))
        if all_pages:
            data = await fetch_all_paginated_results(npath, query)
        else:
            data = await make_canvas_request("get", npath, params=query)
        error = _failure(data)
        if error:
            return _refused(error)
        out: dict[str, Any] = {"ok": True, "path": "/api/v1" + npath}
        if isinstance(data, list):
            out.update(count=len(data), items=project(data, fields))
        else:
            out["object"] = project(data, fields)
        return fence_untrusted(_dump(out), "Canvas API response")

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
    async def canvas_prepare_write(method: str, path: str,
                                   body: dict[str, Any] | None = None) -> str:
        """Validate a POST/PUT/DELETE and return a one-time preview_id. Changes nothing.

        Show the person the returned method, path, body and current_target and get their
        approval before calling canvas_apply_write.
        """
        try:
            verb = (method or "").upper()
            if verb not in WRITE_METHODS:
                raise Refused("method must be one of " + ", ".join(WRITE_METHODS))
            refuse_masquerade(body)
            if verb == "DELETE":
                if body not in (None, {}):
                    raise Refused("DELETE takes no body")
                clean = None
            else:
                if not isinstance(body, dict) or not body:
                    raise Refused(f"{verb} needs a non-empty JSON object body")
                clean = json.loads(json.dumps(body))
                if len(json.dumps(clean).encode()) > MAX_BODY_BYTES:
                    raise Refused(f"request body is larger than {MAX_BODY_BYTES} bytes")
            npath = normalize_path(path)
        except (Refused, TypeError, ValueError) as err:
            return _refused(str(err))
        current = None
        if verb in ("PUT", "DELETE"):
            current = await make_canvas_request("get", npath)
        fingerprint = _GUARD.fingerprint(verb, npath, json.dumps(clean, sort_keys=True))
        preview_id = _GUARD.issue(fingerprint)
        _GUARD._purge()
        for stale in [k for k in _PREVIEWS if int(k.split(".")[0]) < _GUARD._now()]:
            del _PREVIEWS[stale]
        _PREVIEWS[preview_id] = {"method": verb, "path": npath, "body": clean,
                                 "fingerprint": fingerprint}
        return _dump({"ok": True, "preview_id": preview_id, "expires_in_seconds": 600,
                      "method": verb, "path": "/api/v1" + npath, "body": clean,
                      "current_target": fence_untrusted(_dump(current), "current Canvas object")
                      if current is not None else None,
                      "next_step": "Show the person this exact method, path and body. Only "
                                   "after they approve, call canvas_apply_write."})

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True,
                                          idempotentHint=False, openWorldHint=True))
    async def canvas_apply_write(preview_id: str) -> str:
        """Apply exactly the change a canvas_prepare_write preview described, once, then
        read the target back field by field.

        The ID is consumed whatever the outcome. If the result is `uncertain`, do not
        retry: read the object and tell the person what Canvas holds.
        """
        payload = _PREVIEWS.pop(preview_id, None) if isinstance(preview_id, str) else None
        if payload is None:
            return _refused("unknown, expired or already-used preview_id; prepare again")
        claim = _GUARD.claim(preview_id, payload["fingerprint"])
        if isinstance(claim, str):
            return _refused(claim)
        verb, npath, body = payload["method"], payload["path"], payload["body"]
        result: dict[str, Any] = {"method": verb, "path": "/api/v1" + npath}
        try:
            response = await make_canvas_request(verb.lower(), npath, data=body)
        except BaseException:
            claim.finish(WriteOutcome.MAY_HAVE_WRITTEN)
            raise
        error = _failure(response)
        if error:
            # A plain error dict carries no dispatch evidence: treat it as uncertain.
            outcome = (response.outcome if isinstance(response, RequestFailure)
                       else WriteOutcome.MAY_HAVE_WRITTEN)
            claim.finish(outcome)
            sent = outcome is WriteOutcome.MAY_HAVE_WRITTEN
            result.update(ok=False, outcome="uncertain" if sent else "refused", error=error)
            if sent:
                result["do_not_retry"] = True
            return _dump(result)
        claim.finish(WriteOutcome.MAY_HAVE_WRITTEN)   # sent: the preview stays spent

        if verb == "DELETE":
            after = await make_canvas_request("get", npath)
            gone = (isinstance(after, dict) and (
                "HTTP error: 404" in str(after.get("error", ""))
                or after.get("workflow_state") == "deleted"))
            result.update(ok=gone, outcome="verified" if gone else "uncertain")
            if not gone:
                result.update(do_not_retry=True,
                              error="the target still reads back after the delete")
            return _dump(result)

        target = npath
        if verb == "POST":
            new_id = response.get("id") if isinstance(response, dict) else None
            if new_id is None:
                result.update(ok=False, outcome="uncertain", do_not_retry=True,
                              error="Canvas accepted the POST but returned no id to read back")
                return _dump(result)
            target = f"{npath}/{new_id}"
            result["created_id"] = new_id
        after = await make_canvas_request("get", target)
        if _failure(after):
            result.update(ok=False, outcome="uncertain", do_not_retry=True,
                          error=f"sent, but the read-back failed: {_failure(after)}")
            return _dump(result)
        rows = compare_fields(body, after)
        wrong = [r["field"] for r in rows if r["match"] is False]
        unproved = [r["field"] for r in rows if r["match"] is None]
        verified = not wrong and not unproved
        result.update(ok=verified, outcome="verified" if verified else "uncertain", fields=rows)
        if not verified:
            result.update(do_not_retry=True,
                          error="read-back did not prove every requested field"
                                + (f"; differs: {', '.join(wrong)}" if wrong else "")
                                + (f"; not exposed: {', '.join(unproved)}" if unproved else ""))
        return _dump(result)
