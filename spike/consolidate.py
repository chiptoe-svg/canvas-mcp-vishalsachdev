"""Spike: map the 65 step-1 educator tools into consolidated read tools and measure tools/list cost.
Same measure as REPORT.md: bytes/4 of the compact tools/list JSON (+ server instructions).
Usage: venv/bin/python consolidate.py   (reads tools_s1_*.json written by probe_size.py)"""
import json, os, re, sys
here = os.path.dirname(os.path.abspath(__file__))
tools = {t["name"]: t for t in json.load(open(here + "/tools_s1_all_writes_educator.json"))["tools"]}
size = lambda xs: len(json.dumps({"tools": xs}, separators=(",", ":")).encode())

# group -> (condensed description drafted for the spike, {action: original tool})
GROUPS = {
 "canvas_courses": ("Read course-level data. action: list (your courses; include_concluded, include_all) | get (one course) | overview (pages/modules/syllabus summary) | syllabus (output_format, max_chars).",
    {"list": "list_courses", "get": "get_course_details", "overview": "get_course_content_overview", "syllabus": "get_syllabus"}),
 "canvas_assignments": ("Read assignments. action: list | get (assignment_id) | analytics (assignment_id; score statistics) | peer_reviews (assignment_id). raw_dates returns unformatted ISO dates.",
    {"list": "list_assignments", "get": "get_assignment_details", "analytics": "get_assignment_analytics", "peer_reviews": "list_peer_reviews"}),
 "canvas_submissions": ("Read student submissions for one assignment (student records: request only what the task needs). action: list (include_body adds submission text) | get (student_id; one student's text and visible comments).",
    {"list": "list_submissions", "get": "get_student_submission"}),
 "canvas_rubrics": ("Read rubrics. action: list (include_criteria) | get (rubric_id or assignment_id) | assessment (assignment_id + user_id; one student's rubric scores).",
    {"list": "list_rubrics", "get": "get_rubric", "assessment": "get_rubric_assessment"}),
 "canvas_discussions": ("Read discussions and announcements. action: topics (include_announcements) | announcements | group_topics (group_category_id) | topic (topic_id) | entries (topic_id; include_full_content, include_replies) | entry (topic_id + entry_id) | thread (topic_id; topic with replies). group_id reads a group's copy and needs staff access or membership.",
    {"topics": "list_discussion_topics", "announcements": "list_announcements", "group_topics": "list_group_discussion_topics", "topic": "get_discussion_topic_details",
     "entries": "list_discussion_entries", "entry": "get_discussion_entry_details", "thread": "get_discussion_with_replies"}),
 "canvas_pages": ("Read course pages. action: list (sort, order, search_term, published) | get (page_url_or_id; metadata) | content (page_url_or_id; body) | front_page.",
    {"list": "list_pages", "get": "get_page_details", "content": "get_page_content", "front_page": "get_front_page"}),
 "canvas_modules": ("Read modules. action: list (include_items, search_term) | items (module_id; include_content_details) | structure (whole course tree; include_unpublished).",
    {"list": "list_modules", "items": "list_module_items", "structure": "get_course_structure"}),
 "canvas_files": ("Read course files. action: list (search_term, sort, order) | read (file_id; returns text content up to max_size_mb).",
    {"list": "list_course_files", "read": "read_course_file"}),
 "canvas_people": ("Identity and enrollment. action: my_profile (your own Canvas identity) | my_enrollments (your courses and roles; include_concluded) | check_enrollment (course_identifier + net_id; yes/no/indeterminate only, needs roster rights; role, active_only).",
    {"my_profile": "get_my_profile", "my_enrollments": "get_my_enrollments", "check_enrollment": "check_enrollment"}),
}
DROPPED = ["search_canvas_tools"]   # tool discovery is not needed for a ~40-tool list

def merged(name, desc, actions, condensed):
    props = {"action": {"enum": list(actions), "type": "string"}}
    for original in actions.values():
        for key, schema in tools[original]["inputSchema"].get("properties", {}).items():
            props.setdefault(key, {k: v for k, v in schema.items() if k != "default"} | ({"default": None} if True else {}))
    text = desc if condensed else "\n\n".join("action=%s (was %s): %s" % (a, o, tools[o].get("description", "")) for a, o in actions.items())
    first = tools[next(iter(actions.values()))]
    out = {k: v for k, v in first.items() if k not in ("name", "description", "inputSchema")}
    return dict(out, name=name, description=text, inputSchema={"type": "object", "properties": props, "required": ["action"]})

mapped = {o for _, acts in GROUPS.values() for o in acts.values()}
writes = [t for n, t in tools.items() if n not in mapped and n not in DROPPED]
assert len(mapped) + len(DROPPED) + len(writes) == len(tools) == 65
assert not [n for n in mapped if (tools[n].get("annotations") or {}).get("readOnlyHint") is not True], "a mapped tool is not read-only"
if __name__ == "__main__":
    before_reads = [tools[n] for n in sorted(mapped | set(DROPPED))]
    print("%-20s %5s %7s %9s %9s" % ("group", "tools", "before", "merged", "condensed"))
    for name, (desc, acts) in GROUPS.items():
        b = sum(size([tools[o]]) - size([]) for o in acts.values())
        print("%-20s %5d %7d %9d %9d" % (name, len(acts), b // 4, (size([merged(name, desc, acts, False)]) - size([])) // 4, (size([merged(name, desc, acts, True)]) - size([])) // 4))
    for label, cond in (("merged, original docstrings kept", False), ("merged, condensed docstrings", True)):
        new = [merged(n, d, a, cond) for n, (d, a) in GROUPS.items()]
        print("\n%s:" % label)
        print("  read tools %d -> %d: %d -> %d tokens" % (len(before_reads), len(new), size(before_reads) // 4, size(new) // 4))
        print("  all tools  %d -> %d: %d -> %d tokens (tools/list only)" % (len(tools), len(new) + len(writes), size(list(tools.values())) // 4, size(new + writes) // 4))
    print("\nwrite tools kept separate: %d, %d tokens" % (len(writes), size(writes) // 4))
    json.dump({"groups": {g: a for g, (_, a) in GROUPS.items()}, "dropped": DROPPED, "kept_writes": sorted(t["name"] for t in writes)}, open(here + "/consolidation_map.json", "w"), indent=1)
