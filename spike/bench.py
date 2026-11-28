#!/usr/bin/env python3
"""Rerun: python3 bench.py [N]   (needs ./venv with canvas-mcp installed; see README line below)
Measures canvas-mcp cold start + per-call latency against fake_canvas.py, and the guard's
per-invocation overhead (--help, --dry-run). No real token, no real Canvas, nothing outside here."""
import json, os, statistics as st, subprocess, sys, time, socket
here = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, here)
from mcpclient import MCP
N = int(sys.argv[1]) if len(sys.argv) > 1 else 20
GUARD = os.environ.get("GUARD", "/Users/admin/projects/canvas_apiguard/canvas_api_guard.py")
def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p
def stats(xs): xs = sorted(xs); return "n=%d median=%.1fms mean=%.1fms p90=%.1fms min=%.1fms max=%.1fms" % (
    len(xs), st.median(xs), st.mean(xs), xs[int(len(xs) * .9) - 1], xs[0], xs[-1])
port = free_port()
fake = subprocess.Popen([sys.executable, here + "/fake_canvas.py", str(port)]); time.sleep(0.5)
os.makedirs(here + "/home", exist_ok=True)
def env(extra=None):
    return {"PATH": os.environ["PATH"], "HOME": here + "/home", "CANVAS_API_TOKEN": "dummy",
            "CANVAS_API_URL": "http://127.0.0.1:%d/api/v1" % port, "CANVAS_ALLOW_INSECURE_HTTP": "true",
            "LOG_LEVEL": "ERROR", "CANVAS_ROLE": "educator", **(extra or {}), **{k: v for k, v in os.environ.items() if k.startswith("SPIKE_")}}
def call(c, name, args):
    t = time.perf_counter(); r = c.req("tools/call", {"name": name, "arguments": args})
    return (time.perf_counter() - t) * 1000, r
try:
    print("== canvas-mcp (stdio, venv python) ==")
    for label, extra in (("read-only default", {}), ("ALLOWED_WRITE_TOOLS=all", {"ALLOWED_WRITE_TOOLS": "all"})):
        cold = []
        for _ in range(5):
            t = time.perf_counter(); c = MCP([os.environ.get("VENV", here + "/venv") + "/bin/canvas-mcp-server"], env(extra), here + "/home")
            c.init(); c.req("tools/list"); cold.append((time.perf_counter() - t) * 1000); c.close()
        print("cold start to tools/list [%s]: %s" % (label, stats(cold)))
    c = MCP([os.environ.get("VENV", here + "/venv") + "/bin/canvas-mcp-server"], env({"ALLOWED_WRITE_TOOLS": "all"}), here + "/home"); c.init(); c.req("tools/list")
    ms, r = call(c, "list_assignments", {"course_identifier": 1})   # warm-up + show it works
    print("sample list_assignments reply:", json.dumps(r)[:160])
    lat = [call(c, "list_assignments", {"course_identifier": 1})[0] for _ in range(N)]
    print("per-call list_assignments (GET, warm process): " + stats(lat))
    ms, r = call(c, "update_assignment", {"course_identifier": 1, "assignment_id": 5, "name": "HW renamed"})
    print("sample update_assignment reply:", json.dumps(r)[:200])
    lat = [call(c, "update_assignment", {"course_identifier": 1, "assignment_id": 5, "name": "HW n%d" % i})[0] for i in range(N)]
    print("per-call update_assignment (PUT, warm process): " + stats(lat)); c.close()
finally:
    fake.terminate()
