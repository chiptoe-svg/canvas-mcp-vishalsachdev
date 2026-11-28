"""Cold start + generic-tool latency for one venv against the loopback fake. Usage: VENV=... bench2.py [N]"""
import json, os, socket, statistics as st, subprocess, sys, time
here = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, here)
from mcpclient import MCP
N = int(sys.argv[1]) if len(sys.argv) > 1 else 20
s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
fake = subprocess.Popen([sys.executable, here + "/fake_canvas.py", str(port)]); time.sleep(0.5)
env = {"PATH": os.environ["PATH"], "HOME": here + "/home", "CANVAS_API_TOKEN": "dummy", "LOG_LEVEL": "ERROR",
       "CANVAS_API_URL": "http://127.0.0.1:%d/api/v1" % port, "CANVAS_ALLOW_INSECURE_HTTP": "true",
       "CANVAS_ROLE": "educator", "ALLOWED_WRITE_TOOLS": "all", **{k: v for k, v in os.environ.items() if k.startswith("SPIKE_")}}
cmd = [os.environ["VENV"] + "/bin/canvas-mcp-server"]
med = lambda xs: "n=%d median=%.1fms min=%.1fms max=%.1fms" % (len(xs), st.median(xs), min(xs), max(xs))
def call(c, name, args):
    t = time.perf_counter(); r = c.req("tools/call", {"name": name, "arguments": args}); return (time.perf_counter() - t) * 1000, r
try:
    cold = []
    for _ in range(5):
        t = time.perf_counter(); c = MCP(cmd, env, here + "/home"); c.init(); c.req("tools/list"); cold.append((time.perf_counter() - t) * 1000); c.close()
    print("cold start to tools/list:", med(cold))
    c = MCP(cmd, env, here + "/home"); c.init(); c.req("tools/list")
    call(c, "canvas_read", {"path": "courses/1/assignments"})
    print("canvas_read list (1 GET):", med([call(c, "canvas_read", {"path": "courses/1/assignments"})[0] for _ in range(N)]))
    prep, app = [], []
    for i in range(N):
        ms, r = call(c, "canvas_prepare_write", {"method": "PUT", "path": "courses/1/assignments/5", "body": {"assignment": {"name": "HW n%d" % i}}})
        prep.append(ms); pid = json.loads(r["result"]["content"][0]["text"])["preview_id"]
        ms, r = call(c, "canvas_apply_write", {"preview_id": pid}); app.append(ms)
    print("last apply outcome:", json.loads(r["result"]["content"][0]["text"])["outcome"])
    print("canvas_prepare_write PUT (1 GET):", med(prep)); print("canvas_apply_write PUT (PUT + read-back GET):", med(app)); c.close()
finally:
    fake.terminate()
