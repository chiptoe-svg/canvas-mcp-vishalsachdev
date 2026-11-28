"""Classify failing tests in a junit file: explained by a removed module/tool, or other."""
import re, sys, collections, xml.etree.ElementTree as ET
REMOVED = re.compile(r"student_(tools|write|calendar|feed|grades|groups|messaging|quizzes)|tools[./ ]messaging|'messaging'|admin_tools|peer_review|accessibility|ufixit|anonymi|ANONYMIZE|course_policy|log_code_execution|log_access_change|_run_http_server|CanvasCredentialMiddleware|execute_typescript|code_execution|code_api|conversation|get_my_|comment_on_my|submit_assignment|compose_reminder|_fetch_my_|_load_reply_target|group_creation|content_migration|TOOL_MANIFEST|streamable-http|transport|'http'|planner|calendar|bulk_message|send_.*reminder|campaign", re.I)
root = ET.parse(sys.argv[1]).getroot()
tot = collections.Counter(); other = []
for tc in root.iter("testcase"):
    bad = [c for c in tc if c.tag in ("failure", "error")]
    if not bad: tot["pass/skip"] += 1; continue
    text = (bad[0].get("message") or "") + (bad[0].text or "") + tc.get("name", "")
    if REMOVED.search(text): tot["references removed area"] += 1
    else: tot["other"] += 1; other.append("%s::%s | %s" % (tc.get("classname"), tc.get("name")[:70], (bad[0].get("message") or "")[:160].replace("\n", " ")))
print(dict(tot)); print("\n".join(other))
