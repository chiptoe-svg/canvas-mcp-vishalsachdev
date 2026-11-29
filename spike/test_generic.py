"""Spike tests for tools/generic.py against the loopback fake Canvas. No real Canvas, dummy token."""
import json, os, socket, subprocess, sys, time, urllib.request
import pytest
HERE = os.path.dirname(os.path.abspath(__file__))

@pytest.fixture(scope="module")
def fake():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    proc = subprocess.Popen([sys.executable, HERE + "/fake_canvas.py", str(port)]); time.sleep(0.5)
    os.environ.update(CANVAS_API_URL="http://127.0.0.1:%d/api/v1" % port, CANVAS_API_TOKEN="dummy-token",
                      CANVAS_ALLOW_INSECURE_HTTP="true", LOG_LEVEL="ERROR")
    from canvas_mcp.core.config import reset_config
    reset_config()
    yield "http://127.0.0.1:%d" % port
    proc.terminate()

@pytest.fixture
def call(fake):
    from fastmcp import Client, FastMCP
    from canvas_mcp.tools.generic import register_generic_tools
    mcp = FastMCP(name="t"); register_generic_tools(mcp)
    async def run(name, **args):
        async with Client(mcp) as c:
            text = (await c.call_tool(name, args)).content[0].text
        if text.startswith("<<<"):                      # strip the untrusted-content fence
            text = text[text.index("\n") + 1:text.rindex("\n")]
        return json.loads(text)
    return run

def log(fake): return json.load(urllib.request.urlopen(fake + "/_log"))
def writes(fake): return [e for e in log(fake) if e[0] != "GET"]

async def test_read_object_list_fields_and_pages(call, fake):
    assert (await call("canvas_read", path="courses/1"))["object"]["name"] == "Course 1"
    out = await call("canvas_read", path="/api/v1/courses/1/assignments", fields=["id", "name"])
    assert out["count"] == 20 and out["items"][0] == {"id": 1, "name": "HW 1"}
    out = await call("canvas_read", path="courses/1/pages", all_pages=True, query={"per_page": 1})
    assert [p["title"] for p in out["items"]] == ["A", "B"]

@pytest.mark.parametrize("path", ["https://evil.example/api/v1/courses", "//evil.example/x", "courses/../accounts/1",
    "courses/%2e%2e/x", "courses/1?as_user_id=2", "api/graphql", "users/self/tokens", "users/self/tokens.json",
    "accounts/1/developer_keys", "login/session_token", "courses//1", "cour ses",
    "jwts", "jwts/refresh", "users/5/logins", "accounts/1/logins", "accounts/1/logins.json",
    "accounts/1/authentication_providers", "accounts/1/admins", "accounts/1/external_tools",
    "accounts/1/lti_registrations", "accounts/1/sis_imports", "users/5/communication_channels",
    "users/self/communication_channels/email/a@b.c"])
async def test_path_lock_sends_nothing(call, fake, path):
    before = len(log(fake))
    for name, args in (("canvas_read", {"path": path}), ("canvas_prepare_write", {"method": "PUT", "path": path, "body": {"a": 1}})):
        out = await call(name, **args)
        assert out["ok"] is False and out["outcome"] == "refused"
    assert len(log(fake)) == before

async def test_redirect_is_not_followed(call, fake):
    out = await call("canvas_read", path="courses/1/redirect")
    assert out["ok"] is False and "302" in out["error"]
    assert not any("evil" in e[1] for e in log(fake))

async def test_prepare_changes_nothing_and_apply_verifies(call, fake):
    n = len(writes(fake))
    prep = await call("canvas_prepare_write", method="put", path="courses/1/assignments/5", body={"assignment": {"name": "Renamed", "points_possible": 20}})
    assert prep["ok"] and len(writes(fake)) == n
    out = await call("canvas_apply_write", preview_id=prep["preview_id"])
    assert out["outcome"] == "verified" and all(r["match"] for r in out["fields"])
    assert len(writes(fake)) == n + 1
    again = await call("canvas_apply_write", preview_id=prep["preview_id"])      # one-time
    assert again["outcome"] == "refused" and len(writes(fake)) == n + 1

async def test_unknown_preview_is_refused(call, fake):
    n = len(writes(fake))
    assert (await call("canvas_apply_write", preview_id="nope"))["outcome"] == "refused"
    assert len(writes(fake)) == n

async def test_post_reads_back_created_object(call, fake):
    prep = await call("canvas_prepare_write", method="POST", path="courses/1/assignments", body={"assignment": {"name": "New"}})
    out = await call("canvas_apply_write", preview_id=prep["preview_id"])
    assert out["outcome"] == "verified" and out["created_id"] == 99

async def test_delete_verified_by_404(call, fake):
    prep = await call("canvas_prepare_write", method="DELETE", path="courses/1/assignments/3")
    assert "HW 3" in prep["current_target"]
    assert (await call("canvas_apply_write", preview_id=prep["preview_id"]))["outcome"] == "verified"

@pytest.mark.parametrize("aid,outcome,retry", [(7, "uncertain", True), (8, "uncertain", True), (10, "uncertain", True), (9, "refused", False)])
async def test_failure_outcomes(call, fake, aid, outcome, retry):
    prep = await call("canvas_prepare_write", method="PUT", path="courses/1/assignments/%d" % aid, body={"assignment": {"name": "X"}})
    n = len(writes(fake))
    out = await call("canvas_apply_write", preview_id=prep["preview_id"])
    assert out["outcome"] == outcome and out.get("do_not_retry", False) is retry
    assert len(writes(fake)) == n + 1                                            # sent exactly once, never retried

async def test_unexposed_field_is_not_called_verified(call, fake):
    prep = await call("canvas_prepare_write", method="PUT", path="courses/1/assignments/8", body={"assignment": {"name": "HW 8", "notify_of_update": True}})
    out = await call("canvas_apply_write", preview_id=prep["preview_id"])
    assert out["outcome"] == "uncertain" and "not exposed: assignment.notify_of_update" in out["error"]

@pytest.mark.parametrize("args", [
    ("canvas_read", {"path": "courses/1", "query": {"as_user_id": 2}}),
    ("canvas_read", {"path": "courses/1", "query": {"AS_USER_ID": "sis_user_id:x"}}),
    ("canvas_prepare_write", {"method": "PUT", "path": "courses/1/assignments/7", "body": {"as_user_id": 2, "assignment": {"name": "n"}}}),
    ("canvas_prepare_write", {"method": "POST", "path": "courses/1/assignments", "body": {"assignment": {"name": "n"}, "As_User_Id": 2}}),
])
async def test_masquerading_is_refused_and_sends_nothing(call, fake, args):
    before = len(log(fake))
    out = await call(args[0], **args[1])
    assert out["ok"] is False and out["outcome"] == "refused" and "as_user_id" in out["error"]
    assert len(log(fake)) == before

async def test_bad_methods_and_bodies(call, fake):
    for args in ({"method": "PATCH", "path": "courses/1", "body": {"a": 1}}, {"method": "GET", "path": "courses/1"},
                 {"method": "PUT", "path": "courses/1", "body": {}}, {"method": "DELETE", "path": "courses/1", "body": {"a": 1}}):
        assert (await call("canvas_prepare_write", **args))["outcome"] == "refused"

async def test_token_never_in_output(call, fake):
    out = json.dumps(await call("canvas_read", path="courses/1/assignments"))
    assert "dummy-token" not in out
