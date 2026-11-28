# Faculty-core spike: how small can vishalsachdev/canvas-mcp get?

Throwaway feasibility spike at upstream tag v1.19.0, branch `spike/faculty-core` (local only,
nothing pushed). No real Canvas, no real token; everything ran against `spike/fake_canvas.py`
on loopback. Python 3.12, macOS arm64, one machine.

Labels used below: **[M]** measured here, **[R]** read in code, **[E]** estimated.

## Answer

A guard-shaped faculty core on upstream's own modules is **3,424 lines and about 610 tool-list
tokens** [M]. That is the same size as our ~3,000 lines, and about a ninth of our ~5,100 skill
tokens (before any skill text is written for it). With upstream's rubric tools added it is 6,518
lines and about 3,450 tokens. The ~16,000-line figure is what a faculty build costs only if it
keeps the 65 named educator tools.

## Numbers

| Build | Non-test Python lines | Tools (all writes) | tools/list tokens (bytes/4) | Read-only default tokens | Cold start to tools/list | Venv |
|---|---|---|---|---|---|---|
| Upstream v1.19.0, educator | 33,414 | 96 | 26,709 | 10,284 (52 tools) | 432 ms | 62 MB |
| Step 1: subtract | 15,082 | 65 | 19,400 | 7,025 (33 tools) | 415 ms | 61 MB |
| Step 2: step 1 + generic toolset | 15,369 | 68 | 19,938 | 7,406 (35 tools) | 453 ms | 61 MB |
| Step 2-minimal: core + generic + rubrics | 6,518 | 11 | 3,451 | 989 (5 tools) | 397 ms | 61 MB |
| Generic only (no rubrics) | 3,424 | 3 | 609 | 463 (2 tools) | 378 ms | 61 MB |
| Ours: guard + Level 2 | ~3,000 | n/a | ~5,100 (two skills) | | | |

All rows [M] except the last, which is from the brief. Notes:

- **Runtime dependencies do not shrink.** Every variant installs the same 66 distributions.
  Removing `uvicorn` from `pyproject.toml` changes nothing, because `fastmcp` requires it. [M]
- **Cold start is not sensitive to code size.** `import fastmcp` alone takes about 110 ms; the
  spread across all five builds is 75 ms. Medians of n=5; step 2's 453 ms sits inside the noise
  of step 1's 415 ms (the same build re-measured at 414 ms). [M]
- **Warm latency is flat** at 1.1 to 1.6 ms per call against the loopback fake (n=20 medians):
  `list_assignments` 1.2 ms, `update_assignment` 1.1 ms, `canvas_read` 1.3 ms,
  `canvas_prepare_write` 1.1 ms, `canvas_apply_write` (PUT plus read-back GET) 1.6 ms. [M]
- Within the minimal build, the 3 generic tools cost about 535 tokens and the 8 rubric tools
  about 2,820; `create_rubric` alone is 709. [M]
- Token counts are bytes/4 of the `tools/list` result plus server instructions, the same method
  as the earlier study. They are not tokenizer counts.

## What the minimal core contains

Generic-only build, every module it imports, nothing else (3,424 lines) [M]:

| Module | Lines | Role |
|---|---|---|
| `core/client.py` | 646 | transport, pagination, pinned base URL (was 907 with anonymization routing) |
| `core/guarded_edit.py` | 406 | only `_same_value` is used by the generic tools |
| `core/untrusted_content.py` | 366 | output fencing plus the per-tool policy registry |
| `core/write_confirmation.py` | 347 | single-use, expiring, content-bound tokens |
| `core/config.py` | 327 | was 541 |
| `tools/generic.py` | 272 | new code |
| `core/tool_policy.py` | 266 | `ALLOWED_WRITE_TOOLS` gate |
| `server.py` | 239 | was 926 |
| `core/audit.py`, `logging.py`, `tool_results.py`, `credentials.py`, `write_outcome.py`, inits | 555 | |

Adding upstream's rubric tools brings back `tools/rubrics.py` (1,973) and, through it,
`core/cache.py` (493), `core/validation.py` (444) and `core/dates.py` (142). Never imported by
either minimal build: `core/enrollment.py`, `file_validation.py`, `html.py`, `raw_dates.py`
(1,112 lines). [M, import trace]

Line coverage of the minimal build under the 25 generic tests [M]: 616 of 1,583 core statements
execute (39%). By module: `write_confirmation` 72%, `untrusted_content` 64%, `client` 52%,
`config` 47%, `guarded_edit` 24%, `cache` 16%, `tool_policy` 0% (startup only, not exercised by
in-process tests). So a hand-trimmed core could go below 3,424; I did not trim inside modules.
[E] somewhere around 2,000 to 2,500 lines, not attempted.

## Step 1: hook list

| Area removed | Result | Hook |
|---|---|---|
| Student tools (8 modules, 8,311 lines) | Clean | none; delete files and `register_*` calls |
| Code execution + TypeScript `code_api` | Clean | none |
| Accessibility, messaging, group creation, content migrations, admin tools, `grade_calc` | Clean | none |
| Peer review (4 modules) | Mostly clean | none; but `assign_peer_review` and related tools remain inside `tools/assignments.py` [R] |
| Orphans that fell out | Clean | `core/course_policy.py` (381) and `core/csv_safety.py` (91) had no remaining users |
| Optional tool sets and hosted transport | Needed a hook | one 4-line entry-point loader in `server.py` (`canvas_mcp.tools`, `canvas_mcp.transports`); removed ~650 lines of access-key, Entra, grant-store and middleware code |
| Anonymization | Needed a hook | `RESPONSE_FILTERS` list in `core/client.py` (10 lines) replacing ~260 lines of endpoint-tier routing; `skip_anonymization` stays as the filter-skip flag |
| Student group membership gate | **Tangled** | shared `tools/discussions.py` imports two private helpers from `tools/student_groups.py`; replaced with two module slots that fail closed when empty |
| Hosted per-request credentials | **Not extracted** | `core/credentials.py` (96 lines) kept as the seam; about 15 call sites across client, cache, write_confirmation, files, discussions, courses |
| Config | Trimmed | 541 to 327 lines; an empty `STUDENT_WRITE_TOOL_NAMES` kept because registry-wide tests import it |
| `tool_policy.py` | Trimmed | 63 `TOOL_EFFECTS` entries for removed tools dropped |

## What broke

**The test suite is the tangle, not the source.** [M]

- Upstream baseline: 4,625 passed, 3 failed, 29 skipped. The 3 failures are time-bounded tests
  (two accessibility, one text-processing cost) that ran while the machine was loaded; I did not
  re-run them in isolation.
- I deleted 46 test files that were wholly about removed areas.
- Of the rest, 1,974 pass, 12 skip, 145 fail and 47 error. So "remaining upstream tests pass"
  is **not met**.
- I classified the 192 by traceback text: 187 mention a removed module or tool, and I read the
  other 5 individually (membership slot, a hard-coded "more than 300 swept parameters"
  threshold, student paths, student role). I found none showing retained behaviour broken. The
  classifier is a regex, so 187 is approximate.
- The cause is about 15 cross-cutting test files (untrusted-content registry, tool policy, tool
  metadata and manifest, role filtering, path-segment guards) that import across every area and
  assert on the whole registry. Any core-plus-optional split has to rewrite these per package.

**Two upstream guards object to a generic tool.** After step 2, two more tests fail [M]:

- `test_collection_get_guard` flags `canvas_read`'s single-request GET on a caller-chosen path
  (their rule: collection endpoints must paginate).
- `test_path_param_sweep` assumes every `*_id` parameter reaches a request path, which
  `preview_id` does not.

Both are convention conflicts, not bugs, but they show the repo's safety tests assume named,
per-endpoint tools.

## Step 2: what the generic toolset stands on

`tools/generic.py` is 272 lines. 25 tests pass against the fake Canvas, against the full step 2
tree and against both minimal copies [M]. The tests were not red-proofed by reverting each guard.

Reused from upstream as-is:

- `make_canvas_request` / `fetch_all_paginated_results`: pinned base URL, no redirect following
  (a 302 surfaces as an error; test confirms nothing reaches the redirect target), next-link
  origin check, audit logging.
- `ConfirmationGuard`: the `preview_id` is its token, giving expiry, single use and content
  binding for free.
- `RequestFailure.outcome`: maps directly to refused (not dispatched or 400/401/403/404/422)
  versus uncertain (anything else).
- `guarded_edit._same_value` for field comparison, and `fence_untrusted` for read output.

Had to be written new:

- The path lock: relative `/api/v1` paths only, no percent-encoding, no absolute URLs, and the
  token / developer-key / login deny list. Upstream's client only refuses `?`, `#` and `..`. [R]
- A preview store, because upstream tokens are stateless and expect the caller to restate the
  request; `canvas_apply_write(preview_id)` needs the server to hold it.
- Field projection, and the read-back report with verified / refused / uncertain.

Gaps against our design, all [R] unless marked:

- **No human-approval step.** Upstream's own docstring says the token "does NOT prove that a
  person saw or approved the preview". There is no MCP elicitation; consent is left to the
  client's tool approval and `ALLOWED_WRITE_TOOLS`.
- **No PATCH.** `make_canvas_request` supports get, post, put, delete only.
- **429 is retried automatically**, up to 3 times, for writes too. That is a retry of a rejected
  request, not of an uncertain one, but it is not "never retried".
- **Token handling is different in kind.** The token comes from `CANVAS_API_TOKEN` / `.env`, not
  an OS keychain, and nothing scrubs it from output.
- **Read-back is simpler than `compare_fields`.** Leaf-name matching only; no `RESPONSE_FIELDS`
  or alternate read-field mapping. A field the object does not expose makes the result
  `uncertain` rather than "unverified".
- `guarded_edit.py` is 406 lines of which the generic tools use one private 18-line function.
- Pagination has a 10,000-page cap and returns no partial result.

## Is a "local faculty core" upstream proposal realistic?

Technically yes, and cheaper than the draft issue assumes; socially it is a larger ask than
the line counts suggest.

- **The source separates cleanly.** Eighteen thousand lines came out with four small hooks and
  one real tangle (discussions to student groups). The tool modules are already independent
  `register_*` functions.
- **The ask that matters is three seams**, and they are small: entry-point loading for optional
  tool sets and transports, a response-filter hook for anonymization, and moving the group
  membership helpers out of `student_groups.py`. Those could be proposed on their own, without
  a packaging change.
- **Packaging gains nothing measurable.** Same 66 dependencies, same 61 MB, same cold start.
  The only user-visible win of a smaller install is tool-list context, and `CANVAS_ROLE` plus
  `ALLOWED_WRITE_TOOLS` already deliver part of that (26,709 to 10,284 tokens read-only).
- **The cost falls on the tests.** About 15 registry-wide safety tests would need to be split
  per package. For a maintainer who added those as release gates, that is the expensive part,
  and the proposal should say so.
- **A generic guarded toolset is a different product philosophy.** Upstream's guards assume
  named tools with per-endpoint knowledge, and two of them already reject the generic tool. I
  would not expect it to be accepted upstream; it fits better as a separate small package on
  top of a published core, or stays in our own project.

What a proposed core would contain: `client`, `config`, `credentials`, `write_confirmation`,
`write_outcome`, `untrusted_content`, `tool_policy`, `tool_results`, `audit`, `logging`,
`server` with the three hooks (about 3,150 lines today), with `cache`, `validation`, `dates`
and `guarded_edit` joining as soon as any named tool module is installed (about 4,600).

## Reproduce

```
cd spike
venv/bin/python -m pytest -q -p no:cacheprovider -c /dev/null -o asyncio_mode=auto --rootdir=. test_generic.py
VENV=$PWD/venv_min TAG=min venv/bin/python probe_size.py
VENV=$PWD/venv_min venv/bin/python bench2.py 20
venv/bin/python classify.py step2_junit.xml
```

`venv_base`, `venv_s1`, `venv_s2`, `venv_min`, `venv_min2` are clean non-editable installs of
each build; `min/` and `min2/` are scratch copies with the unused modules deleted; `base/` is a
pristine v1.19.0 worktree. All of these are untracked.

## Addendum: consolidating the 65 named tools (estimate)

Script: `spike/consolidate.py`; mapping written to `spike/consolidation_map.json`. Nothing was
implemented: the merged tools are constructed schemas (union of the original parameters plus an
`action` enum), measured with the same bytes/4 method. [M] for the schema arithmetic, [E] for
what a real implementation's docstrings would end up costing.

Of the 65 step-1 tools, 33 are reads (6,946 tokens) and 32 are writes (12,218 tokens). The
writes are 64% of the list, so merging reads can remove at most about a third of it.

| Merged read tool | Actions (original tools) | Before | Merged, original docstrings | Merged, condensed |
|---|---|---|---|---|
| `canvas_courses` | list, get, overview, syllabus | 738 | 544 | 401 |
| `canvas_assignments` | list, get, analytics, peer_reviews | 648 | 321 | 262 |
| `canvas_submissions` | list, get | 601 | 525 | 283 |
| `canvas_rubrics` | list, get, assessment | 525 | 338 | 272 |
| `canvas_discussions` | topics, announcements, group_topics, topic, entries, entry, thread | 1,929 | 1,001 | 579 |
| `canvas_pages` | list, get, content, front_page | 717 | 457 | 281 |
| `canvas_modules` | list, items, structure | 451 | 310 | 280 |
| `canvas_files` | list, read | 457 | 390 | 300 |
| `canvas_people` | my_profile, my_enrollments, check_enrollment | 684 | 626 | 358 |

`search_canvas_tools` is dropped. All 32 write tools stay as they are.

| | Tools | All writes on | Read-only default |
|---|---|---|---|
| Step 1 today | 65 | 19,400 | 7,025 |
| Reads merged, original docstrings kept | 41 | 16,977 (-12%) | 4,601 (-35%) |
| Reads merged, docstrings condensed | 41 | 15,478 (-20%) | 3,102 (-56%) |

Totals include server instructions (239 tokens with writes on, 79 read-only), assumed unchanged.

What a merged read tool would trip, read in the test sources and not run:
- `test_tool_metadata::test_tool_manifest_matches_registry_exactly` (`tools/TOOL_MANIFEST.json`
  names all 33), plus its per-tool checks for `list_courses` parameter descriptions and
  large-result declarations.
- `core/tool_policy.TOOL_EFFECTS` and `core/untrusted_content.READ_TOOL_CONTENT_POLICIES`, both
  keyed by tool name, and `test_untrusted_content_registry`, which greps the registered
  function's own source for its named fence guard. A dispatcher that delegates would fail it.
- `test_path_param_sweep::test_every_case_is_exercised`: every `*_id` parameter must reach a
  request when given a clean value. In a merged tool most ids are unused by any one action.
- `test_role_filtering` (names 25 of the 33) and 34 of 114 test files overall, 433 references.
- Outside tests: README (19 names), AGENTS.md (28) and 14 skill and doc files.
