import json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcpclient import MCP
here = os.path.dirname(os.path.abspath(__file__))
def run(extra, label):
    env = {"PATH": os.environ["PATH"], "HOME": here + "/home", "CANVAS_API_TOKEN": "dummy",
           "CANVAS_API_URL": "https://canvas.invalid/api/v1", **extra, **{k: v for k, v in os.environ.items() if k.startswith("SPIKE_")}}
    c = MCP([os.environ.get("VENV", here + "/venv") + "/bin/canvas-mcp-server"], env, here + "/home")
    init = c.init(); tl = c.req("tools/list")
    tools = tl["result"]["tools"]; c.close()
    tb = len(json.dumps(tl["result"], separators=(",", ":")).encode())
    ins = init["result"].get("instructions") or ""
    print(label, "tools=%d tools_list_bytes=%d instr_bytes=%d total_tokens~%d (bytes/4)" %
          (len(tools), tb, len(ins.encode()), (tb + len(ins.encode())) // 4))
    json.dump(tl["result"], open(here + "/tools_%s_%s.json" % (os.environ.get("TAG","x"), label), "w"))
    return tools
run({"CANVAS_ROLE": "educator"}, "educator_readonly_default")
run({"ALLOWED_WRITE_TOOLS": "none", "CANVAS_ROLE": "educator"}, "educator_no_writes")
run({"ALLOWED_WRITE_TOOLS": "all", "CANVAS_ROLE": "educator"}, "all_writes_educator")
