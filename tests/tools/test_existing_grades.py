"""Grading tools read current grades before replacing them."""
from unittest.mock import AsyncMock, patch

import pytest
from fastmcp import Client, FastMCP

from canvas_mcp.core.existing_grades import existing_grade
from canvas_mcp.tools.assignments import register_educator_assignment_tools
from canvas_mcp.tools.rubrics import register_rubric_tools

# A zero Canvas's missing-submission policy entered before the student turned
# the work in late: no grader, and graded before submitted.
PLACEHOLDER_ZERO = {"score": 0, "grader_id": None, "late": True,
                    "graded_at": "2026-11-07T05:10:53Z", "submitted_at": "2026-11-08T14:00:00Z",
                    "grade_matches_current_submission": True}
TA_GRADE = {"score": 7, "grader_id": 42, "graded_at": "2026-11-09T10:00:00Z",
            "submitted_at": "2026-11-08T14:00:00Z", "grade_matches_current_submission": True}


class TestExistingGrade:
    def test_no_score_is_nothing_to_replace(self):
        assert existing_grade({"score": None, "workflow_state": "submitted"}) is None

    def test_a_person_s_grade_is_protected(self):
        grade = existing_grade(TA_GRADE)
        assert grade["replaceable"] is False
        assert "score 7, entered by a person" in grade["description"]

    @pytest.mark.parametrize("assessment", [{"a": {"points": 3}}, {"a": {"comments": "started"}}])
    def test_a_rubric_assessment_with_no_score_is_protected(self, assessment):
        grade = existing_grade({"score": None, "rubric_assessment": assessment})
        assert grade["replaceable"] is False and "rubric assessment" in grade["description"]

    @pytest.mark.parametrize("assessment", [None, {}])
    def test_an_empty_rubric_assessment_is_nothing_to_replace(self, assessment):
        assert existing_grade({"score": None, "rubric_assessment": assessment}) is None

    def test_a_placeholder_score_with_a_rubric_assessment_is_protected(self):
        grade = existing_grade({**PLACEHOLDER_ZERO, "rubric_assessment": {"a": {"comments": "TA note"}}})
        assert grade["replaceable"] is False
        assert "score 0, entered by Canvas" in grade["description"]
        assert "with a rubric assessment" in grade["description"]

    def test_excused_is_protected(self):
        assert existing_grade({"excused": True, "score": None})["replaceable"] is False

    def test_canvas_score_from_before_the_current_submission_is_replaceable(self):
        grade = existing_grade({"score": 0, "grader_id": None, "grade_matches_current_submission": False})
        assert grade["replaceable"] is True
        assert "before the student's current submission" in grade["description"]

    @pytest.mark.parametrize("submission", [
        {**TA_GRADE, "grade_matches_current_submission": False},  # student resubmitted
        {**PLACEHOLDER_ZERO, "grader_id": 42},                    # a person's zero, then late work
    ])
    def test_a_person_s_grade_is_never_a_placeholder(self, submission):
        assert existing_grade(submission)["replaceable"] is False

    def test_missing_zero_with_no_submission_is_protected(self):
        # What lib/missing_policy_applicator.rb writes before anything is turned in.
        zero = {"score": 0, "grader_id": None, "grade_matches_current_submission": True,
                "late": False, "submitted_at": None, "workflow_state": "unsubmitted"}
        assert existing_grade(zero)["replaceable"] is False

    def test_zero_entered_before_late_work_is_replaceable(self):
        grade = existing_grade(PLACEHOLDER_ZERO)
        assert grade["replaceable"] is True
        assert "entered by Canvas" in grade["description"]
        assert "late submission" in grade["description"]

    @pytest.mark.parametrize("change", [
        {"late": False},                            # on time: a zero someone chose
        {"graded_at": "2026-11-09T00:00:00Z"},      # zero entered after the work arrived
        {"score": 3},                               # only zeros are placeholders
        {"graded_at": "2026-11-07T05:10:53"},       # no time zone: cannot be compared
    ])
    def test_other_scores_stay_protected(self, change):
        assert existing_grade({**PLACEHOLDER_ZERO, **change})["replaceable"] is False

    @pytest.mark.parametrize("grader,by", [
        (None, "entered by Canvas"), (-17, "entered by a quiz or external tool"),
        (True, "entered by an unrecognised grader"), ("42", "entered by an unrecognised grader"),
    ])
    def test_only_a_positive_grader_id_is_a_person(self, grader, by):
        assert by in existing_grade({**TA_GRADE, "grader_id": grader})["description"]

    @pytest.mark.parametrize("grader", [-17, True, "42", 0])
    @pytest.mark.parametrize("stale", [
        {"score": 7, "grade_matches_current_submission": False},   # scored, then resubmitted
        PLACEHOLDER_ZERO,                                           # even the late-zero shape
    ])
    def test_only_a_score_with_no_grader_at_all_is_a_placeholder(self, grader, stale):
        """A quiz or tool scored real work; only Canvas's own stand-in may be replaced unasked."""
        assert existing_grade({**stale, "grader_id": grader})["replaceable"] is False
        assert existing_grade({**stale, "grader_id": None})["replaceable"] is True


def _records(by_user, later=None):
    async def fetch(endpoint, params=None, **kwargs):
        fetch.calls.append((endpoint, params))
        if later and len(fetch.calls) > 1:      # what Canvas holds after the first read
            by_user.update(later)
        if isinstance(by_user, dict) and "error" in by_user:
            return by_user
        return [{"user_id": int(uid), "assignment_id": 2, **sub} for uid, sub in by_user.items()]
    fetch.calls = []
    return fetch


async def _run(tool, args, current, response=None, later=None):
    """Call a grading tool with these current grades; return (text, puts, reads)."""
    module = "assignments" if tool == "bulk_grade_submissions" else "rubrics"
    mcp = FastMCP("test")
    (register_educator_assignment_tools if module == "assignments" else register_rubric_tools)(mcp)
    assignment = {"use_rubric_for_grading": True, "rubric": [{"id": "a"}]}
    fetch = _records(current, later)
    with patch(f"canvas_mcp.tools.{module}.make_canvas_request", new_callable=AsyncMock) as req, \
         patch(f"canvas_mcp.tools.{module}.get_course_id", new_callable=AsyncMock, return_value="1"), \
         patch(f"canvas_mcp.tools.{module}.get_course_code", new_callable=AsyncMock, return_value="TEST"), \
         patch("canvas_mcp.core.existing_grades.fetch_all_paginated_results", side_effect=fetch):
        req.side_effect = lambda method, *a, **kw: (
            assignment if method == "get" else (response or {"score": 5, "grade": "5"}))
        async with Client(mcp) as client:
            result = await client.call_tool_mcp(tool, {"course_identifier": "1", "assignment_id": "2", **args})
    puts = [c for c in req.call_args_list if c.args[0] == "put"]
    return result.content[0].text, puts, fetch.calls


def _bulk(grades, **extra):
    return {"grades": grades, **extra}


class TestBulkGrading:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("dry_run", [False, True])
    async def test_a_grade_already_entered_stops_the_whole_run(self, dry_run):
        text, puts, _ = await _run("bulk_grade_submissions",
                                   _bulk({"3": {"grade": 9}, "4": {"grade": 8}}, dry_run=dry_run),
                                   {"3": {"score": None}, "4": TA_GRADE})
        assert puts == []
        assert "no grades were submitted" in text
        assert "User 4: score 7, entered by a person" in text
        assert "User 3" not in text
        assert "replace_existing=True" in text

    @pytest.mark.asyncio
    async def test_replace_existing_replaces_and_says_what(self):
        text, puts, _ = await _run("bulk_grade_submissions",
                                   _bulk({"3": {"grade": 9}, "4": {"grade": 8}}, replace_existing=True),
                                   {"3": {"score": None}, "4": TA_GRADE})
        assert len(puts) == 2
        assert "User 4: Graded (replaces score 7, entered by a person" in text

    @pytest.mark.asyncio
    async def test_placeholder_zero_is_graded_without_asking(self):
        text, puts, _ = await _run("bulk_grade_submissions", _bulk({"3": {"grade": 9}}),
                                   {"3": PLACEHOLDER_ZERO})
        assert len(puts) == 1
        assert "replaces score 0, entered by Canvas" in text

    @pytest.mark.asyncio
    async def test_a_quiz_or_tool_grade_stops_the_run(self):
        text, puts, _ = await _run(
            "bulk_grade_submissions", _bulk({"3": {"grade": 9}}),
            {"3": {"score": 8.5, "grader_id": -42, "grade_matches_current_submission": False}})
        assert puts == []
        assert "User 3: score 8.5, entered by a quiz or external tool" in text

    @pytest.mark.asyncio
    async def test_dry_run_shows_the_replacement(self):
        text, puts, _ = await _run("bulk_grade_submissions", _bulk({"3": {"grade": 9}}, dry_run=True),
                                   {"3": PLACEHOLDER_ZERO})
        assert puts == []
        assert "Would grade with 9 points (replaces score 0, entered by Canvas" in text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("current", [{"error": "HTTP error: 500"}, {"3": {"score": None}}])
    async def test_unreadable_or_missing_grade_stops_the_run(self, current):
        text, puts, _ = await _run("bulk_grade_submissions", _bulk({"3": {"grade": 9}, "4": {"grade": 8}}),
                                   current, )
        assert puts == []
        assert "no grades were submitted" in text

    @pytest.mark.asyncio
    async def test_reads_only_this_assignment_for_these_students(self):
        _, _, reads = await _run("bulk_grade_submissions", _bulk({"3": {"grade": 9}, "0004": {"grade": 8}}),
                                 {"3": {"score": None}, "4": {"score": None}})
        assert reads[0] == ("/courses/1/students/submissions",
                            {"assignment_ids[]": ["2"], "student_ids[]": ["3", "0004"],
                             "include[]": ["rubric_assessment"], "per_page": 100})
        assert all(endpoint == "/courses/1/students/submissions" and params["assignment_ids[]"] == ["2"]
                   for endpoint, params in reads)

    @pytest.mark.asyncio
    async def test_an_assessment_with_no_score_stops_the_run(self):
        text, puts, _ = await _run("bulk_grade_submissions", _bulk({"3": {"grade": 9}, "4": {"grade": 8}}),
                                   {"3": {"score": None},
                                    "4": {"score": None, "rubric_assessment": {"a": {"points": 3}}}})
        assert puts == []
        assert "User 4: a rubric assessment with no score" in text

    @pytest.mark.asyncio
    async def test_a_grade_entered_during_the_run_is_not_replaced(self):
        """Each student is read again just before their write; the first read can be minutes old."""
        text, puts, reads = await _run("bulk_grade_submissions",
                                       _bulk({"3": {"grade": 9}, "4": {"grade": 8}}, rate_limit_delay=0),
                                       {"3": {"score": None}, "4": {"score": None}}, later={"4": TA_GRADE})
        assert [c.args[1].rsplit("/", 1)[-1] for c in puts] == ["3"]
        assert "User 4" in text and "entered after this run started" in text
        assert "score 7, entered by a person" in text

    @pytest.mark.asyncio
    async def test_a_grade_replaced_during_the_run_is_named_from_the_latest_read(self):
        text, puts, _ = await _run("bulk_grade_submissions",
                                   _bulk({"3": {"grade": 9}, "4": {"grade": 8}}, rate_limit_delay=0,
                                         replace_existing=True),
                                   {"3": {"score": None}, "4": {"score": None}}, later={"4": TA_GRADE})
        assert len(puts) == 2
        assert "User 4: Graded (replaces score 7, entered by a person" in text

    @pytest.mark.asyncio
    async def test_a_placeholder_score_with_an_assessment_stops_the_run(self):
        text, puts, _ = await _run(
            "bulk_grade_submissions", _bulk({"3": {"rubric_assessment": {"a": {"points": 5}}}}),
            {"3": {**PLACEHOLDER_ZERO, "rubric_assessment": {"a": {"points": 2}}}})
        assert puts == [] and "with a rubric assessment" in text

    @pytest.mark.asyncio
    async def test_a_failed_reread_sends_nothing_for_that_student(self):
        current = {"3": {"score": None}}
        fetch_error = {"error": "HTTP error: 500"}
        text, puts, _ = await _run("bulk_grade_submissions", _bulk({"3": {"grade": 9}}, rate_limit_delay=0),
                                   current, later=fetch_error)
        assert puts == [] and "User 3" in text and "not graded" in text

    @pytest.mark.asyncio
    async def test_large_class_is_read_in_chunks_canvas_accepts(self):
        ids = [str(n) for n in range(1, 121)]
        text, puts, reads = await _run("bulk_grade_submissions",
                                       _bulk({u: {"grade": 9} for u in ids}, max_concurrent=50, rate_limit_delay=0),
                                       {u: {"score": None} for u in ids})
        first = reads[:2]                       # then one re-read per student before each write
        assert [len(params["student_ids[]"]) for _, params in first] == [100, 20]
        assert sum((params["student_ids[]"] for _, params in first), []) == ids
        assert sorted(params["student_ids[]"][0] for _, params in reads[2:]) == sorted(ids)
        assert len(puts) == 120


class TestGradeWithRubric:
    ARGS = {"user_id": "3", "rubric_assessment": {"a": {"points": 5}}}

    @pytest.mark.asyncio
    async def test_a_grade_already_entered_is_not_replaced(self):
        text, puts, _ = await _run("grade_with_rubric", self.ARGS, {"3": TA_GRADE})
        assert puts == []
        assert "User 3: score 7, entered by a person" in text

    @pytest.mark.asyncio
    async def test_an_assessment_with_no_score_is_not_replaced(self):
        text, puts, reads = await _run("grade_with_rubric", self.ARGS,
                                       {"3": {"score": None, "rubric_assessment": {"a": {"points": 1}}}})
        assert puts == []
        assert "User 3: a rubric assessment with no score" in text
        assert reads[0][1]["include[]"] == ["rubric_assessment"]

    @pytest.mark.asyncio
    async def test_a_placeholder_score_with_an_assessment_is_not_replaced(self):
        text, puts, _ = await _run("grade_with_rubric", self.ARGS,
                                   {"3": {**PLACEHOLDER_ZERO, "rubric_assessment": {"a": {"points": 2}}}})
        assert puts == [] and "with a rubric assessment" in text

    @pytest.mark.asyncio
    async def test_replace_existing_reports_what_it_replaced(self):
        text, puts, _ = await _run("grade_with_rubric", {**self.ARGS, "replace_existing": True},
                                   {"3": TA_GRADE})
        assert len(puts) == 1
        assert "Replaced: score 7, entered by a person" in text

    @pytest.mark.asyncio
    async def test_unreadable_grade_is_not_treated_as_empty(self):
        text, puts, _ = await _run("grade_with_rubric", self.ARGS, {"error": "HTTP error: 500"})
        assert puts == []
        assert "no assessment was submitted" in text
