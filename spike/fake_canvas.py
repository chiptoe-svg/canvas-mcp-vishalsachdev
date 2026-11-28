"""Tiny fake Canvas (stdlib). Plain HTTP on 127.0.0.1; keep-alive. Usage: fake_canvas.py PORT
Extended for the spike: POST/DELETE, pagination, 500/403/302 and silent no-op targets, /_log."""
import json, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
def mk(i, **kw): return dict({"id": i, "course_id": 1, "name": "HW %d" % i, "due_at": "2026-12-01T05:00:00Z",
    "points_possible": 10, "published": False, "description": "<p>x</p>",
    "submission_types": ["online_text_entry"], "grading_type": "points"}, **kw)
A = {i: mk(i) for i in range(1, 21)}
LOG, NEXT = [], [99]
class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def _send(self, obj, code=200, headers=None):
        b = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items(): self.send_header(k, v)
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def _body(self):
        n = int(self.headers.get("Content-Length", 0)); return json.loads(self.rfile.read(n) or b"{}")
    def _aid(self, p):
        tail = p.rsplit("/assignments/", 1)
        return int(tail[1]) if len(tail) == 2 and tail[1].isdigit() else None
    def do_GET(self):
        p, _, q = self.path.partition("?"); p = p.rstrip("/")
        if p == "/_log": return self._send(LOG)
        LOG.append(["GET", p, self.headers.get("Authorization", "")])
        if p.endswith("/courses/1/redirect"): return self._send({}, 302, {"Location": "http://127.0.0.1:1/api/v1/evil"})
        if p.endswith("/courses/1/pages"):
            host = self.headers["Host"]
            if "page=2" in q: return self._send([{"page_id": 2, "title": "B"}])
            return self._send([{"page_id": 1, "title": "A"}], 200, {"Link": '<http://%s/api/v1/courses/1/pages?page=2&per_page=1>; rel="next"' % host})
        if p.endswith("/courses/1/assignments"): return self._send([A[i] for i in sorted(A) if i <= 20])
        aid = self._aid(p)
        if aid in A: return self._send(A[aid])
        if p.endswith("/courses/1"): return self._send({"id": 1, "name": "Course 1", "course_code": "C1"})
        self._send({"errors": [{"message": "not found " + p}]}, 404)
    def do_PUT(self):
        p = self.path.split("?")[0].rstrip("/"); body = self._body(); LOG.append(["PUT", p, body]); aid = self._aid(p)
        if aid == 7: return self._send({"errors": [{"message": "boom"}]}, 500)
        if aid == 8: return self._send(A[8])                       # accepts, changes nothing
        if aid == 9: return self._send({"errors": [{"message": "no"}]}, 403)
        if aid == 10: return self._send({}, 302, {"Location": "http://127.0.0.1:1/x"})
        if aid not in A: return self._send({"errors": [{"message": "nf"}]}, 404)
        A[aid].update(body.get("assignment", body)); self._send(A[aid])
    def do_POST(self):
        p = self.path.split("?")[0].rstrip("/"); body = self._body(); LOG.append(["POST", p, body])
        if not p.endswith("/courses/1/assignments"): return self._send({"errors": [{"message": "nf"}]}, 404)
        i = NEXT[0]; NEXT[0] += 1; A[i] = mk(i, **body.get("assignment", body)); self._send(A[i], 201)
    def do_DELETE(self):
        p = self.path.split("?")[0].rstrip("/"); LOG.append(["DELETE", p, None]); aid = self._aid(p)
        if aid not in A: return self._send({"errors": [{"message": "nf"}]}, 404)
        self._send(A.pop(aid))
if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
