#!/usr/bin/env python3
"""Checks the package against the captured real API answers.

Run via tests/run.sh, which starts clients/fixtures/fixture-server.py first.
Plain asserts, no test framework — an analysis machine has none installed either."""

import json
import os
import sys
import time
import urllib.parse
import warnings
from datetime import datetime

# Windows' console is cp1252 by default, and the tick below is not in it: the run died with
# a UnicodeEncodeError on exactly one of the three CI systems, which hides the cause well.
# Printing ASCII would also work, but the output is read by people.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sondavi import ApiError, connect  # noqa: E402
import sondavi.snapshots  # noqa: E402,F401  (attaches the snapshot methods)
from sondavi import unnest, options, markings, conversations, items, scale  # noqa: E402
from sondavi.client import _with_status_categories, _is_missing  # noqa: E402

# The port comes from tests/run.py, which picks a free one: a fixed port is a bet on the
# machine, and CI runners carry their own listening services.
PORT = os.environ.get("SONDAVI_TEST_PORT", "8765")
BASE = f"http://127.0.0.1:{PORT}"
TOKEN = "sdv_" + "T" * 48
ERASED = "00000000-0000-4000-8000-000000000001"
NARROWED = "00000000-0000-4000-8000-000000000002"

checks = failures = 0


def ok(label, condition):
    global checks, failures
    checks += 1
    print(("  ✓ " if condition else "  ✗ ") + label)
    if not condition:
        failures += 1


def fails_with(label, fragment, fn):
    global checks, failures
    checks += 1
    try:
        fn()
        message, raised = "", False
    except Exception as err:            # noqa: BLE001 - the message is the assertion
        message, raised = str(err), True
    good = raised and fragment in message
    print(("  ✓ " if good else "  ✗ ") + label)
    if not good:
        failures += 1
        print("   got:", message or "(no error)")


print("\nConnecting")
fails_with("an empty token says where it belongs", "SONDAVI_TOKEN",
           lambda: connect(BASE, token=""))
ok("a trailing slash is harmless", connect(BASE + "/", TOKEN).base_url == BASE)

con = connect(BASE, TOKEN)

print("\nRefusals speak plainly")
fails_with("a bad token names the three indistinguishable cases", "expired or revoked",
           lambda: connect(BASE, "sdv_wrong").surveys())
fails_with("something out of scope does not guess", "not given access",
           lambda: con.responses(999))

print("\nListing and codebook")
surveys = con.surveys()
# Read from the recording, not written down: every re-recording creates a fresh study.
SURVEY = surveys[0]["id"]

# pakete-2811-02 (round 7, 30.11.2026): include_test=True gives the test responses INSTEAD of the real ones — the name reads
# like "as well", and 153 test rows came where 15 real ones were meant. Said at the call.
import warnings as _warnings
from sondavi import OnlyTestResponses
with _warnings.catch_warnings(record=True) as _said:
    _warnings.simplefilter("always")
    con.responses(SURVEY, include_test=True, max_rows=1)
    con.responses(SURVEY, max_rows=1)
ok("include_test=True says the rows are the test responses only",
   [str(w.message) for w in _said if issubclass(w.category, OnlyTestResponses)] == ["include_test=True gives the test responses only, not the real ones."])
ok("the warning points at the caller's line", all(w.filename == __file__ for w in _said if issubclass(w.category, OnlyTestResponses)))
ok("the studies arrive", len(surveys) == 5 and isinstance(SURVEY, int))
ok("with the privacy level", surveys[0]["privacy"] == "identified")

cb = con.codebook(SURVEY)
# Named, not counted: adding a question to the recorded study should not fail a test
# about the codebook arriving at all.
names = [v["name"] for v in cb]
ok("the codebook lists every variable",
   all(n in names for n in ("age", "mood", "why")) and "ratings.speed.score" in names)
mood = next(v for v in cb if v["name"] == "mood")
ok("and carries the value labels", len(mood["value_labels"]) == 3)
# The API names the range a marked row is mirrored in; the copy itself is the client's to make.
worry = next(v for v in cb if v["name"] == "b5.worry")
calm = next(v for v in cb if v["name"] == "b5.calm")
ok("a matrix row marked reverse-scored names its range", worry.get("reverse_scored") == {"min": 1, "max": 5})
ok("an unmarked row has no such field", "reverse_scored" not in calm)
ok("the reversed copy is not a variable of the API", "b5.worry_r" not in names)

print("\nResponses")
rows = con.responses(SURVEY)
ok("every page is walked", len(rows) == 3)
ok("no row twice", len({r["response_id"] for r in rows}) == 3)
ok("the granted identifier is there", "respondent_id" in rows[0])
ok("the ungranted one is not", "ip_address" not in rows[0])
ok("the platform's internal fields come under their own names",
   all(r["__locale"] == "default" for r in rows))
ok("max_rows stops early", len(con.responses(SURVEY, max_rows=1)) == 1)
# pakete-2811-09: a moment with a zone is sent with it (the platform reads it so since 28.11.2026); without one it is UTC.
# A fixed offset, not zoneinfo's "Europe/Berlin": Windows has no zone database without the tzdata package, and the
# package itself does not depend on it (see `_zone()`).
from datetime import datetime as _datetime, timedelta as _timedelta, timezone as _timezone, date as _date
from sondavi.client import _moment
ok("since/changed_since: a datetime goes with its zone, one without a zone as UTC, a date as its day",
   _moment(_datetime(2026, 11, 28, 1, 45, tzinfo=_timezone(_timedelta(hours=1), "CET"))) == "2026-11-28T01:45:00+01:00"
   and _moment(_datetime(2026, 11, 28, 0, 45)) == "2026-11-28T00:45:00+00:00"
   and _moment(_date(2026, 11, 28)) == "2026-11-28" and _moment("2026-11-28T00:45:00Z") == "2026-11-28T00:45:00Z")
ok("changed_since is a parameter of responses()", len(con.responses(SURVEY, changed_since="2026-01-01T00:00:00Z")) == 3)
ok("the fingerprint is kept", "digest" in (con.last_fingerprint or {}))

print("\nIterating, for studies too large to hold at once")
it = con.iter_responses(SURVEY, page_size=2)
ok("the iterator yields row by row", next(it)["response_id"] == rows[0]["response_id"])
ok("and can be exhausted", len(list(it)) == 2)

print("\nLimits")
start = time.monotonic()
con._request("GET", "surveys", {"flaky": 1})
ok("a 429 is waited out rather than hammered", time.monotonic() - start >= 1)

print("\nCitable datasets")
sent = []
_plain_request = con._request
con._request = lambda method, path, **kw: (sent.append(kw.get("body")), _plain_request(method, path, **kw))[1]
snap = con.snapshot(SURVEY, label="Paper, figure 2")
con._request = _plain_request
# The platform refused `"since": null` with 422 until 10/2026 — every snapshot without a date failed (found live).
ok("a snapshot without a date sends no since", sent and "since" not in sent[0] and sent[0]["label"] == "Paper, figure 2")
# pakete-2811-49: snapshot(since=datetime) raised "Object of type datetime is not JSON serializable"; responses() took it.
import datetime as _dt
sent = []
con._request = lambda method, path, **kw: (sent.append(kw.get("body")), _plain_request(method, path, **kw))[1]
try:
    con.snapshot(SURVEY, label="since a moment", since=_dt.datetime(2026, 11, 28, 1, 45, tzinfo=_dt.timezone(_dt.timedelta(hours=1))))
    taken = True
except TypeError:
    taken = False
con._request = _plain_request
ok("a snapshot takes since= as responses() does: a datetime with its zone, sent as that moment",
   taken and sent and sent[0].get("since") == "2026-11-28T01:45:00+01:00")
ok("a snapshot is cited by a uuid", len(snap.id) == 36)
ok("it records the size of the set", snap.recorded_rows == 3)
ok("and is complete when nothing changed", snap.complete)
ok("the citation line names the digest", "digest" in snap.citation())

replayed, intact = con.snapshot_responses(snap.id)
ok("replaying returns the recorded rows", len(replayed) == 3)
ok("and reports the set as intact", intact is True)

# The captured answer from AFTER one response was deleted — an erasure request
# (SPECS §34) or retention (§23) deletes them for real.
gone, still_intact = con.snapshot_responses(ERASED)
ok("a deleted response shrinks the replay", len(gone) == 2)
ok("and the set is no longer reported as intact", still_intact is False)
# pakete-2811-18: the README printed snap.missing_rows, the count when the snapshot was made — "0 … deleted since".
ok("the replay says how many are gone now", gone.missing_rows == 1 and replayed.missing_rows == 0)

# A token reading fewer columns than the snapshot was recorded with. `matches_recorded`
# is null in that case and `bool(None)` would report a deletion that never happened —
# which is what the live test caught.
narrowed, narrowed_intact = con.snapshot_responses(NARROWED)
ok("a narrowed replay still returns every recorded row", len(narrowed) == 3)
ok("and is not mistaken for a deletion", narrowed_intact is True)

ok("recorded snapshots can be listed", len(con.snapshots()) >= 1)

print("\nThe fingerprint")
line = con.fingerprint()
ok("a line for the paper", "rows, fetched" in line and "digest" in line)
ok("naming the study it was fetched from", line.startswith(f"survey {SURVEY},"))
# pakete-2811-35: the digest and the number of rows were the first page's.
import hashlib as _hashlib
page1 = json.loads((Path(__file__).parent / "fixtures" / "responses_page1.json").read_text(encoding="utf-8"))
chain1 = _hashlib.sha256((_hashlib.sha256(b"").hexdigest() + json.dumps(page1["data"], sort_keys=True)).encode()).hexdigest()
con.responses(SURVEY, page_size=100)
ok("the fingerprint counts every row of the walk, not the first page's", con.last_fingerprint["rows"] == 3)
walked = dict(con.last_fingerprint)
page2 = con._request("GET", f"surveys/{SURVEY}/responses", {"per_page": 100, "cursor": page1["meta"]["next_cursor"]})
ok("... and its digest covers the rows of every page, carried from the first",
   walked["digest"] == _hashlib.sha256((chain1 + json.dumps(page2["data"], sort_keys=True)).encode()).hexdigest())
con.responses(SURVEY, max_rows=2, page_size=100)
ok("max_rows asks for no more rows than it keeps, so the digest names exactly those",
   con.last_fingerprint["rows"] == 2 and con.last_fingerprint["digest"] == chain1)

print("\nNested answers")
flat = unnest(rows)[0]
# The names must be the platform's own, or a script written against the export file and one
# written against the API disagree about what a variable is called.
ok("a matrix cell becomes question.row.column", "ratings.speed.score" in flat)
ok("with the recorded value", flat["ratings.speed.score"] == 4)
ok("a dynamic panel entry counts from zero, as the export does", "contacts.0.who" in flat)
ok("the nested field itself is gone", "ratings" not in flat)
ok("a multiple-choice answer stays one field", isinstance(rows[0].get("why"), (str, type(None))))
ok("naming one field leaves the others nested",
   isinstance(unnest(rows, columns=["ratings"])[0].get("contacts"), list))
cb_names = {v["name"] for v in cb}
produced = {k for k in flat if k.startswith(("ratings.", "contacts.", "map.", "visits."))}
ok("every flattened name appears in the codebook", produced <= cb_names)
ok("the internal fields pass through untouched", flat["__locale"] == "default")
# Raw is raw: the R package always kept these, this one dropped them.
kept = unnest([{"q": {"row": {"col": 1}, "__note": "x"}}])[0]
ok("a nested field starting with __ is kept", kept.get("q.__note") == "x" and kept.get("q.row.col") == 1)
# What the person was shown is the platform's record, not an answer: one field, as in the JSON file.
shown = {"v": 1, "q": ["q"], "rows": {"q": ["row"]}, "copies": {}, "unknown": []}
record = unnest([{"q": {"row": {"col": 1}}, "__shown": shown}])[0]
ok("__shown stays one field", record.get("__shown") == shown and not any(k.startswith("__shown.") for k in record))
ok("named, it is spread all the same", "__shown.v" in unnest([{"__shown": shown}], columns=["__shown"], options=False)[0])
# Its lists are names, no ticked options: no 0/1 fields and no warning about a missing codebook.
with warnings.catch_warnings(record=True) as _caught:
    warnings.simplefilter("always")
    spread_shown = unnest([{"__shown": shown}], columns=["__shown"])[0]
# The README's way of telling "shown, left blank" (gesamt-0112-32), word for word.
from collections import Counter as _Counter
_readme_rows = [{"mood": None, "__shown": {"v": 1, "q": ["mood"]}}, {"mood": None, "__shown": {"v": 1, "q": ["other"]}},
                {"mood": None}, {"mood": 3, "__shown": {"v": 1, "q": ["mood", "x"]}}]
def was_shown(row, name):
    record = row.get("__shown")
    return None if record is None else name in record.get("q", [])
_readme_counts = _Counter((was_shown(r, "mood"), r.get("mood") in (None, "")) for r in _readme_rows)
ok("the README's recipe tells shown and blank, not shown, and not recorded apart",
   _readme_counts == _Counter({(True, True): 1, (False, True): 1, (None, True): 1, (True, False): 1}))
ok("spread, its lists get no option fields and no warning",
   spread_shown.get("__shown.q") == ["q"] and not any(k.startswith("__shown.q.") for k in spread_shown) and not _caught)
try:
    import pandas as _pd
    framed = unnest(_pd.DataFrame([{"q": {"row": {"col": 1}}, "__shown": shown}]))
    ok("in a frame __shown stays one column", "__shown" in framed.columns and "q.row.col" in framed.columns
       and not any(str(c).startswith("__shown.") for c in framed.columns))
    with warnings.catch_warnings(record=True) as _caught_frame:
        warnings.simplefilter("always")
        framed_spread = unnest(_pd.DataFrame([{"__shown": shown}]), columns=["__shown"])
    ok("in a frame, spread, its lists get no option columns and no warning",
       "__shown.q" in framed_spread.columns and not any(str(c).startswith("__shown.q.") for c in framed_spread.columns)
       and not _caught_frame)
except ImportError:
    pass
# Empty rows and entries: a dynamic matrix nobody touched arrives as [{}, {}] (SurveyJS 3.2.4), a dynamic panel
# always kept its empty entries. They hold no answer and get no field, as in the R package.
empty = unnest([{"md": [{}, {}, {}], "pd": [{}, {}]}, {"md": [{}, {"a": "x"}, {}], "pd": [{"x": "y"}, {}]}])
ok("empty rows and entries get no field", empty[0] == {} and set(empty[1]) == {"md.1.a", "pd.0.x"})

print("\nReverse-scored items")
ok("without a codebook there is no reversed copy", "b5.worry_r" not in flat)
flat_r = unnest(rows, codebook=cb)
keys = list(flat_r[0])
ok("with one, the copy follows its item, as in the export file",
   keys[keys.index("b5.worry") + 1] == "b5.worry_r")
ok("min + max - answer: 2 on a 1-5 scale becomes 4", flat_r[0]["b5.worry_r"] == 4)
ok("an answer off the scale (dk) has no reversed value", flat_r[1]["b5.worry_r"] is None)
ok("the answer itself is untouched", flat_r[1]["b5.worry"] == "dk")
ok("an unmarked row gets no copy", "b5.calm_r" not in flat_r[0])
ok("a replayed snapshot is mirrored the same way", unnest(replayed, codebook=cb)[2]["b5.worry_r"] == 1)
ok("a reverse-scored row of a multi-select matrix gets its copy as well",
   flat_r[0]["ratings.clarity.score"] == 5 and flat_r[0]["ratings.clarity.score_r"] == 1)

print("\nThe reversed copies are the platform's own")
# The platform's "JSON (flat)" export of the same study, recorded next to the API answers
# (clients/fixtures-aufzeichnen.sh). The package builds `_r` itself from the codebook; this
# checks that it builds the same fields with the same values, rather than asserting it.
exported = json.loads((Path(__file__).parent / "fixtures" / "export_flat.json").read_text(encoding="utf-8"))
export_copies = {k for k in exported[0] if k.endswith("_r")}
# The snapshot replay holds all three recorded rows with their real ids.
built = {row["response_id"]: row for row in unnest(replayed, codebook=cb)}
ok("the export file has reversed copies to compare with", len(export_copies) >= 2)
ok("the package builds exactly the export's reversed fields",
   export_copies == {k for row in built.values() for k in row if k.endswith("_r")})
ok('with the export\'s values, row by row ("dk" empty in both)', all(
    (None if row[k] in ("", None) else float(row[k])) == built[row["response_id"]].get(k)
    for row in exported for k in export_copies))

print("\nUploaded files, as the export writes them")
# pakete-2811-03: unnest spread a File Upload answer by position (drawing.0.name … drawing.0.content), while the
# export writes the question's own column (each file named) and drawing.name/.type/.size.
file_parts = ("drawing", "drawing.name", "drawing.type", "drawing.size")
by_id = {row["response_id"]: row for row in unnest(replayed)}
ok("the export's four columns, none by position", all(not k.startswith("drawing.0") for row in by_id.values() for k in row)
   and all(set(file_parts) <= set(by_id[row["response_id"]]) for row in exported if row["drawing"]))
def file_cell(value):
    return None if value in (None, "") else str(value)


ok("with the export's values, row by row (several files joined, the sizes added)", all(
    file_cell(by_id[row["response_id"]].get(k)) == file_cell(row[k]) for row in exported for k in file_parts))
# A list the platform keeps about the link (meta_url_params_from_default) is one value, as in the export file —
# not an option field each (pakete-2811-21).
meta = unnest([{"meta_url_params_from_default": ["welle", "gruppe"], "q": {"a": 1}}])[0]
ok("a list in a meta_ field stays one value, written as the export writes it",
   meta.get("meta_url_params_from_default") == "welle; gruppe" and not any(k.startswith("meta_url_params_from_default.") for k in meta))
# The answers the research team corrected (SPECS §105.6): one value, as in the export file.
corrected = unnest([{"response_id": 1, "corrected_answers": ["birth_year", "age"]}, {"response_id": 2}])
ok("corrected_answers stays one value, written as the export writes it",
   corrected[0].get("corrected_answers") == "birth_year; age" and "corrected_answers" not in corrected[1]
   and not any(k.startswith("corrected_answers.") for r in corrected for k in r))

print("\nThe columns the codebook names, answered or not")
# pakete-2811-29: the export has every column the codebook names (ratings.clarity.note, empty while nobody wrote
# one); unnest made a field only of what an answer held — a script that ran today stopped tomorrow.
fixed_cb = [{"name": "ratings.speed.score", "type": "numeric", "parent": "ratings"},
            {"name": "ratings.clarity.score", "type": "numeric", "parent": "ratings"},
            {"name": "ratings.clarity.note", "type": "string", "parent": "ratings"}, {"name": "age", "type": "numeric"}]
few = unnest([{"ratings": {"speed": {"score": 4}}, "age": 30}, {"age": 31}], codebook=fixed_cb)
ok("every field the codebook names for a question, in its order, empty where nothing was answered",
   [k for k in few[0] if k.startswith("ratings.")] == ["ratings.speed.score", "ratings.clarity.score", "ratings.clarity.note"]
   and few[0]["ratings.clarity.note"] is None and few[1].get("ratings.speed.score", "absent") is None)
ok("no field of the question's own name is left", "ratings" not in few[0] and "ratings" not in few[1])
try:
    import pandas as pd
    fdf = unnest(pd.DataFrame({"ratings": [{"speed": {"score": 4}}, None], "age": [30, 31]}), codebook=fixed_cb)
    ok("in a frame too: the codebook's columns, in its order",
       [c for c in fdf.columns if c.startswith("ratings.")] == ["ratings.speed.score", "ratings.clarity.score", "ratings.clarity.note"]
       and fdf["ratings.clarity.note"].isna().all())
except ImportError:
    print("  (frame skipped: no pandas)")

print("\nA question nobody answered (gesamt5-0412-14)")
from sondavi.client import _own_questions
ok("its key is there, empty; a matrix row and an interview's figures are left to unnest()",
   _own_questions([{"name": "q1"}, {"name": "q2"}, {"name": "m.r1", "parent": "m"}, {"name": "talk"}, {"name": "talk.status"}]) == ["q1", "q2", "talk"])
ok("every question of its own is a key of the rows", all(name in rows[0] for name in _own_questions(cb)))

print("\nScale scores")
scale_items = ["b5.calm", "b5.worry"]
table = items(flat_r, scale_items, codebook=cb)
ok("the items come as numbers, a reverse-scored one under its copy's name",
   list(table[0]) == ["b5.calm", "b5.worry_r"] and table[0] == {"b5.calm": 4, "b5.worry_r": 4})
ok('"dk" is no number', "b5.worry_r" in table[1] and table[1]["b5.worry_r"] is None)
ok("an answer without a label keeps its value (6 for a deleted option)", table[1].get("b5.calm") == 6)
ok("reverse=False gives the item as answered",
   items(flat_r, scale_items, codebook=cb, reverse=False)[0] == {"b5.calm": 4, "b5.worry": 2})
ok("the score is the mean of the items", scale(flat_r, scale_items, codebook=cb)[0] == 4)
ok("by default every item has to be answered", scale(flat_r, scale_items, codebook=cb)[1] is None)
ok("min_items allows gaps on purpose", scale(flat_r, scale_items, codebook=cb, min_items=1)[1] == 6)
fails_with("rows need the codebook passed", "codebook=con.codebook", lambda: items(flat_r, scale_items))
fails_with("an unknown field is named", "b5.nope", lambda: items(flat_r, ["b5.nope"], codebook=cb))
# gesamt5-0412-22: a matrix named as an item came out empty for everyone without a word.
fails_with("a matrix named as an item says to name its rows", "several rows", lambda: scale(flat_r, ["b5"], codebook=cb))
fails_with("before unnest() too", "after unnest(data)", lambda: scale(rows, ["b5"], codebook=cb))
# gesamt5-0412-25: one name as text, as R takes it — "b5" was read letter by letter (KeyError 'b').
fails_with("one name as text says the same as a list", "several rows", lambda: scale(flat_r, "b5", codebook=cb))
ok("one item name as text is taken as a list of one", scale(flat_r, scale_items[0], codebook=cb) == scale(flat_r, [scale_items[0]], codebook=cb))
fails_with("without a codebook the message names no example survey", "<survey id>", lambda: items(flat_r, scale_items))

print("\nScale scores: the platform's rule, case by case")
# The cases of the platform's own scale score (its SPECS §75.6), made there into
# tests/fixtures/scale_cases.json: codebook and stored answers as the API gives them, and the score
# the questionnaire computes.
scale_cases = json.loads((Path(__file__).parent / "fixtures" / "scale_cases.json").read_text(encoding="utf-8"))["cases"]
for case in scale_cases:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        got = scale([case["data"]], case["items"], codebook=case["codebook"], min_items=case["min_items"],
                    method=case["method"])[0]
    want = case["expected"]
    ok(case["name"], (want is None and got is None) or (got is not None and want is not None and abs(got - want) < 1e-9))
noscale = next(c for c in scale_cases if "without a number scale" in c["name"])
with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter("always")
    items([noscale["data"]], noscale["items"], codebook=noscale["codebook"])
ok("a reverse-scored item with nothing to mirror against says so", any("m.r2" in str(w.message) for w in caught))

# The platform's rules, on answers the recording does not have.
synthetic_cb = [
    {"name": "q.a", "label": "Item A", "type": "categorical", "reverse_scored": {"min": 1, "max": 7},
     "value_labels": [{"value": str(i), "text": f"Level {i}"} for i in range(1, 8)]},
    {"name": "q.a_r", "label": "Another variable", "type": "numeric", "value_labels": []},
]
syn = unnest([{"q": {"a": 3, "a_r": 9}}, {"q": {"a": "7"}}, {"q": {"a": "0x1A"}}, {"q": {"a": "inf"}}],
             codebook=synthetic_cb)
ok("a taken name makes the copy <name>_r2", list(syn[0]) == ["q.a", "q.a_r2", "q.a_r"])
ok("and the variable that had the name keeps its value", syn[0]["q.a_r"] == 9)
ok("a number given as text is still a number", syn[1]["q.a_r2"] == 1)
# PHP's is_numeric, as on the platform; float() would read "inf".
ok("hexadecimal and inf are not", syn[2]["q.a_r2"] is None and syn[3]["q.a_r2"] is None)

print("\nImage marking")
# The API sends the stored answer (image, grid, cells or pins); unnest has to write it the way
# the export does — one field per marking type — not as a tree of image.src, grid.cols, …
flat_all = unnest(rows)
ok("an area answer becomes one field per marking type", {"map.green", "map.red"} <= set(flat))
ok("none of the stored structure leaks out as fields",
   not any(k.startswith(("map.mode", "map.image", "map.grid", "map.cells", "visits.points")) for k in flat))
ok("painted cells are written as row runs, like the export", flat["map.green"] == "2:3-5 3:4")
ok("a single cell has no dash", flat["map.red"] == "6:4")
ok("a type nobody used in this answer is absent", "map.red" not in flat_all[1])
ok("pins are x,y pairs in the order set", flat["visits.visit"] == "0.25,0.5 0.7,0.1234")
ok("someone who set no pins has no pin field", "visits.visit" not in flat_all[1])

m = markings(rows)
ok("the long table has one row per cell and per pin", len(m) == 4 + 1 + 1 + 2)
ok("with the fields of the export's markings.csv", list(m[0]) == [
    "response_id", "respondent_id", "completed_at", "question", "category",
    "row", "col", "x_norm", "y_norm", "x_px", "y_px", "image_src"])
cell = next(r for r in m if r["question"] == "map" and r["category"] == "green")
ok("a cell is named by row and column, counted from 0", (cell["row"], cell["col"]) == (2, 3))
# The centre of cell (2, 3) on a 16 x 11 grid over 1600 x 1100 px.
ok("placed at its centre, relative to the image",
   abs(cell["x_norm"] - 3.5 / 16) < 1e-6 and abs(cell["y_norm"] - 2.5 / 11) < 1e-6)
ok("and in pixels of the original image", (cell["x_px"], cell["y_px"]) == (350, 250))
pin = [r for r in m if r["question"] == "visits"][1]
ok("a pin has no cell", pin["row"] is None and pin["col"] is None)
ok("but both coordinates", pin["x_norm"] == 0.7 and pin["y_px"] == round(0.1234 * 1100, 2))
ok("each row says which image it was drawn on", all(r["image_src"] == "/storage/test/TEST-map.png" for r in m))
ok("and whose answer it is", all(r["respondent_id"] == "PNL-1" for r in m if r["question"] == "visits"))
ok("one question can be asked for", {r["question"] for r in markings(rows, columns=["visits"])} == {"visits"})
ok("a study without image marking gives an empty table",
   markings([{k: v for k, v in r.items() if k not in ("map", "visits")} for r in rows]) == [])

print("\nAI interviews")
# An interview question arrives as the whole conversation (mode, status, turns, messages, ...).
# unnest writes the export's columns - the ones the codebook lists - not a field per message;
# conversations() is the conversation as a long table. The study is a real recording.
INTERVIEW = surveys[2]["id"]
irows = con.responses(INTERVIEW)
iflat = unnest(irows)
ok("an interview question becomes the export's fields",
   {"talk.status", "talk.turns", "talk.answered", "talk.skipped", "talk.summary", "chat.status", "chat.turns"} <= set(iflat[0]))
ok("and nothing of the stored conversation leaks out as fields",
   not any(k.startswith(("talk.mode", "talk.messages", "talk.questionStatus", "talk.microNarrative", "chat.messages"))
           for r in iflat for k in r))
icodebook = con.codebook(INTERVIEW)
ok("every field the codebook names for it is there",
   {v["name"] for v in icodebook if v["name"].startswith(("talk.", "chat."))} <= {k for r in iflat for k in r})
ok("a free interview has no counts of questions", not any("chat.answered" in r or "chat.skipped" in r for r in iflat))
ok("how it ended, the turns, the question counts", (iflat[0]["talk.status"], iflat[0]["talk.turns"], iflat[0]["talk.answered"],
   iflat[0]["talk.skipped"]) == ("completed", 4, 2, 0) and (iflat[1]["talk.status"], iflat[1]["talk.turns"], iflat[1]["talk.answered"]) == ("aborted", 1, 1))
ok("the chosen summary is there, None where none was chosen",
   iflat[0]["talk.summary"].startswith("I write software") and iflat[1]["talk.summary"] is None)
ok("the whole-survey interview's probing stays readable",
   iflat[2]["interview_probing.job.was_probed"] is True and iflat[2]["interview_probing.job.transcript"].startswith("I: What is your job"))

talk = conversations(irows)
ok("the conversations: one row per message", len(talk) == 9 + 7 + 2)
ok("with their fields", list(talk[0]) == ["response_id", "respondent_id", "completed_at", "question", "mode",
                                          "message", "role", "answer", "text", "input", "at", "state"])
one = [r for r in talk if r["question"] == "talk" and r["respondent_id"] == "PNL-1"]
ok("in the order of the conversation, interviewer first", [r["message"] for r in one] == list(range(1, 10)) and one[0]["role"] == "interviewer")
ok("the respondent's answers are counted", [r["answer"] for r in one if r["role"] == "respondent"] == [1, 2, 3, 4]
   and all(r["answer"] is None for r in one if r["role"] == "interviewer"))
ok("an answer says whether it was typed or spoken",
   [r["input"] for r in talk if r["question"] == "chat" and r["role"] == "respondent"] == ["text", "voice", "text"])
ok("each message has its time", all(r["at"] and r["at"].endswith("Z") for r in talk))
ok("and its words", one[1]["text"].startswith("TEST I write software"))
ok("an interview that ended early keeps what was said", sum(r["respondent_id"] == "PNL-2" for r in talk) == 2)
ok("one question can be asked for", {r["question"] for r in conversations(irows, columns=["chat"])} == {"chat"})
# What the recording does not have: a flow interview, a summary in a free one, a blank choice.
flow = {"mode": "flow", "status": "active", "turns": 1, "statePath": [{"state": "intro", "via": "start", "turn": 0}], "messages": [
    {"role": "assistant", "text": "Hi", "at": "2026-10-15T20:00:00.000000Z", "state": "intro"},
    {"role": "user", "text": "Hello", "at": "2026-10-15T20:00:05.500000Z", "input": "voice"}]}
free = {"mode": "free", "status": "completed", "turns": 2, "messages": [],
        "microNarrative": {"status": "chosen", "options": ["  "], "chosenIndex": 0, "chosen": "  "}}
own = unnest([{"response_id": 1, "q": flow}, {"response_id": 2, "q": free}])
ok("a flow interview has no counts of questions and no summary",
   own[0] == {"response_id": 1, "q.status": "active", "q.turns": 1})
ok("a free interview offering summaries has the summary field; a blank choice is none",
   own[1] == {"response_id": 2, "q.status": "completed", "q.turns": 2, "q.summary": None})
covered = {"mode": "state", "status": "completed", "turns": 1, "messages": [], "questionStatus": [
    {"id": "a", "status": "answered"}, {"id": "b", "status": "skipped_anticipated"}, {"id": "c", "status": "pending"}]}
cf = unnest([{"response_id": 3, "q": covered}])[0]
ok("a question already covered by an earlier answer counts as skipped, an open one as neither",
   (cf["q.answered"], cf["q.skipped"]) == (1, 1))
oc = conversations([{"response_id": 1, "q": flow}, {"response_id": 2, "q": free}])
ok("a flow interview's messages say in which stage the interviewer was", [r["state"] for r in oc] == ["intro", None])
ok("an interview without messages contributes no rows", {r["response_id"] for r in oc} == {1})
ok("rows without respondent_id give none", "respondent_id" not in oc[0])
ok("a study without interview questions gives an empty table", conversations(rows) == [])
# pakete-2811-32: pd.DataFrame([]) has no columns, and the README's `c[c.role == "respondent"]` raised AttributeError.
try:
    import pandas as _pd  # noqa: F401
    none_said = conversations(rows, frame=True)
    no_marks = markings([{k: v for k, v in r.items() if k not in ("map", "visits")} for r in rows], frame=True)
    ok("frame=True gives an empty table with its columns",
       len(none_said) == 0 and "role" in none_said.columns and len(no_marks) == 0 and "question" in no_marks.columns
       and len(none_said[none_said.role == "respondent"]) == 0)
    ok("and the rows as a frame when there are some", len(markings(rows, frame=True)) == len(markings(rows)))
except ImportError:
    print("  (frame=True skipped: no pandas)")

print("\nScreened out, and a bot check as a question")
# The fourth study screens people under 18 out and asks a bot check on its second page
# (SPECS §79, §80): PNL-2 was screened out, PNL-3 failed the check, which only flags.
SCREENING = surveys[3]["id"]
srows = con.responses(SCREENING)
ok("everyone is a row, the screened-out person too", len(srows) == 3)
ok("the screened-out row has no completed_at", [r["completed_at"] is None for r in srows] == [False, True, False])
ok("its time of screen-out is a timestamp, like completed_at",
   isinstance(srows[1]["screened_out_at"], datetime) and srows[0]["screened_out_at"] is None)
ok("and its reason is there", [r["screen_out_reason"] for r in srows] == [None, "under 18", None])
ok("every row says what became of it", [r["response_status"] for r in srows] == ["complete", "screened_out", "complete"])
ok("the bot check question reads as passed / failed", [r.get("human") for r in srows] == ["passed", None, "failed"])
ok("the overall bot check result is a yes/no field", [r["bot_check_passed"] for r in srows] == [True, None, False])
try:
    import pandas as pd
    sframe = con.frame(SCREENING)
    ok("in a data frame the bot check question carries its labels",
       [None if pd.isna(v) else v for v in sframe["human"]] == ["Passed", None, "Failed"])
    ok("and the time of screen-out is a datetime column", str(sframe["screened_out_at"].dtype).startswith("datetime64"))
    ok("the status is a Categorical with all three categories, in their order",
       str(sframe["response_status"].dtype) == "category"
       and list(sframe["response_status"].cat.categories) == ["complete", "partial", "screened_out"]
       and list(sframe["response_status"]) == ["complete", "screened_out", "complete"])
    ok("so a count names the empty category too", sframe["response_status"].value_counts(sort=False).tolist() == [2, 0, 1]
       if str(sframe["response_status"].dtype) == "category" else False)
    with warnings.catch_warnings(record=True) as said:
        warnings.simplefilter("always")
        odd = _with_status_categories(pd.DataFrame({"response_status": ["complete", "quota_full"]}))
    ok("a status this version does not know stays, as a category of its own, with a warning",
       list(odd["response_status"]) == ["complete", "quota_full"] and any("quota_full" in str(w.message) for w in said))
except (ImportError, RuntimeError) as err:
    print("  (skipped:", err, ")")

print("\nJoining waves")
waves = con.waves([s["id"] for s in surveys[:2]], names=["w1", "w2"])
ok("one row per person seen in any wave", len(waves) == 3)
# pakete-2811-15: the line named only the wave fetched last, and no study.
joined_line = con.fingerprint()
ok("the fingerprint of joined waves names every study",
   all(f"survey {s['id']}," in joined_line for s in surveys[:2]) and joined_line.count("digest") == 2)
ok("the fields carry their wave", all("mood_w1" in w for w in waves))
ok("the join key is not suffixed", all("respondent_id" in w for w in waves))
# The point of the full outer join: attrition is usually the thing being studied, so the
# person who stopped answering must not quietly disappear.
dropped = [w for w in waves if "mood_w2" not in w]
ok("someone who skipped the second wave is kept", len(dropped) == 1)
ok("and is recognisable by their missing wave", dropped[0]["respondent_id"] == "PNL-3")
# The panel's columns describe the person, not a wave (meta.panel_columns, Jakob 30.10.2026): once, unsuffixed.
ok("the responses name the panel's columns",
   con.last_panel_columns == ["panel", "panel_patient_code", "panel_first_name", "panel_email"])
ok("the panel and the patient code are one field each, unsuffixed",
   all("panel_patient_code" in w and not any(k.startswith("panel_patient_code_") for k in w) for w in waves))
ok("everyone has their code, the one who dropped out too",
   sorted(w["panel_patient_code"] for w in waves) == ["K-101", "K-102", "K-103"])
# An identified wave brings the name, a pseudonymized one leaves it empty: the name a wave gave is kept.
_rows = {1: ([{"respondent_id": "PNL-1", "panel_first_name": "Eva", "mood": "1"}], ["panel_first_name"]),
         2: ([{"respondent_id": "PNL-1", "panel_first_name": None, "panel_patient_code": "K-101", "mood": "2"}],
             ["panel_first_name", "panel_patient_code"])}
_real = con.responses
def _fake(survey_id, **kw):
    rows, columns = _rows[survey_id]
    con.last_panel_columns = columns
    return rows
con.responses = _fake
try:
    joined = con.waves([1, 2])
finally:
    con.responses = _real
ok("a value one wave gave is not lost to another's gap",
   joined == [{"respondent_id": "PNL-1", "panel_first_name": "Eva", "mood_wave1": "1", "panel_patient_code": "K-101", "mood_wave2": "2"}])
# pakete-2811-43: responses without a key are rows of their own, joined to no one — they were gathered under None.
_rows = {1: ([{"respondent_id": "PNL-1", "mood": "1"}, {"respondent_id": None, "mood": "a"}, {"respondent_id": None, "mood": "b"}], []),
         2: ([{"respondent_id": "PNL-1", "mood": "2"}, {"respondent_id": None, "mood": "c"}], [])}
con.responses = _fake
try:
    keyless = con.waves([1, 2])
finally:
    con.responses = _real
ok("every response without a key is a row of its own, joined to no one",
   len(keyless) == 4 and sum(1 for w in keyless if w["respondent_id"] is None) == 3
   and not any(w["respondent_id"] is None and "mood_wave1" in w and "mood_wave2" in w for w in keyless))
# pakete-2811-13: a wave just started, without responses, joins nobody (R stopped there; now both agree).
_rows = {1: ([{"respondent_id": "PNL-1", "mood": "1"}], []), 2: ([], [])}
con.responses = _fake
_real_codebook = con.codebook
con.codebook = lambda survey_id: [{"name": "respondent_id"}, {"name": "mood"}] if survey_id == 2 else []
try:
    started = con.waves([1, 2])
finally:
    con.responses = _real
    con.codebook = _real_codebook
# pakete-2811-47: and its columns are there, empty, as in R and as frame() of a study without responses — a script
# written for the second wave runs before it starts (df["mood_wave2"] was a KeyError).
ok("a wave without responses yet keeps everyone of the others, its columns there and empty",
   started == [{"respondent_id": "PNL-1", "mood_wave1": "1", "response_id_wave2": None, "response_status_wave2": None,
                "completed_at_wave2": None, "started_at_wave2": None, "mood_wave2": None}])
# gesamt9-0512-28: the link opened in a second browser after completing wave 2 left an unfinished response there; waves()
# took it silently (mood 5 instead of 1). The most finished counts, of equals the latest, with a warning.
import warnings as _warnings  # noqa: E402
_rows = {1: ([{"respondent_id": "PNL-1", "response_id": 1, "response_status": "complete", "mood": "1"},
              {"respondent_id": "PNL-2", "response_id": 2, "response_status": "complete", "mood": "2"}], []),
         2: ([{"respondent_id": "PNL-1", "response_id": 10, "response_status": "complete", "mood": "1"},
              {"respondent_id": "PNL-1", "response_id": 11, "response_status": "partial", "mood": "5"},
              {"respondent_id": "PNL-2", "response_id": 12, "response_status": "partial", "mood": "3"},
              {"respondent_id": "PNL-2", "response_id": 13, "response_status": "partial", "mood": "4"}], [])}
con.responses = _fake
try:
    with _warnings.catch_warnings(record=True) as _said:
        _warnings.simplefilter("always")
        twice = con.waves([1, 2], names=["W1", "W2"])
finally:
    con.responses = _real
_by = {w["respondent_id"]: w for w in twice}
ok("one row per person when a wave was answered twice", len(twice) == 2)
ok("the completed response counts, not the unfinished one after it", _by["PNL-1"]["mood_W2"] == "1" and _by["PNL-1"]["response_id_W2"] == 10)
ok("of two unfinished, the latest", _by["PNL-2"]["mood_W2"] == "4")
ok("and it says so", any("2 people answered W2 more than once" in str(w.message) for w in _said))
fails_with("one study is not a series", "at least two",
           lambda: con.waves([surveys[0]["id"]]))

print("\nSimulations")
import json as _json  # noqa: E402
from sondavi import BudgetExhausted  # noqa: E402

_fixture = lambda name: _json.loads((Path(__file__).parent / "fixtures" / name).read_text(encoding="utf-8"))  # noqa: E731
SIM_SURVEY = _fixture("simulation_start.json")["data"]["survey_id"]

comps = con.components(SIM_SURVEY)
ok("the components arrive", [c["id"] for c in comps] == ["survey-interview", "question:day"])
day = [c for c in comps if c["id"] == "question:day"][0]
params = {p["name"]: p for p in day["parameters"]}
ok("with their parameters and the study's values", params["systemPrompt"]["default"] == "Be brief.")
ok("and what they take", params["maxTurns"]["type"] == "integer" and params["maxTurns"]["max"] == 100)

sim = con.start_simulation(SIM_SURVEY, "question:day", parameters={"systemPrompt": "Ask like a journalist.", "temperature": 0.3},
                           inputs={"locale": "en", "context": {"mood": "3"}}, label="journalist", run="fixture")
ok("a started simulation waits for text", sim.active and sim.expects == "text")
ok("after the interviewer's opening", sim.stimulus["messages"] and "turn 1" in sim.stimulus["messages"][0])
ok("it ran with the parameters asked for", sim.effective_parameters["systemPrompt"] == "Ask like a journalist.")
ok("and keeps the study's value for the rest", sim.effective_parameters["maxTurns"] == 2)

# A failed model call records nothing; the package sends the same response again.
sim.respond("FAIL ONCE")
ok("a failed model call is sent again, not given up", sim.stimulus["turn"] == 2)
sim.respond("The run, mostly.")
ok("the summaries are a stimulus of their own", sim.expects == "summary" and len(sim.stimulus["options"]) == 2)
sim.respond(choice=1)
ok("choosing one ends the simulation", sim.status == "completed" and sim.expects is None)
ok("the conversation is there", [t["role"] for t in sim.transcript][:2] == ["interviewer", "respondent"])
ok("and what a participation would have produced", sim.outcome["microNarrative"]["chosenIndex"] == 1)
fails_with("one response at a time — text or value or choice", "exactly one",
           lambda: sim.respond("x", choice=1))
fails_with("leaving a question out is a response of its own", "exactly one",
           lambda: sim.respond("x", skip=True))
fails_with("the text of Other goes with a value", "go with a value",
           lambda: sim.respond("x", other="monthly"))

sim.attach(score=0.75, feedback="Asked one question at a time.", persona={"job": "teacher"})
ok("attached data comes back", sim.attachments["score"] == 0.75 and sim.attachments["persona"]["job"] == "teacher")

listed = con.simulations(run="fixture")
ok("simulations are listed newest first", [s.component for s in listed][:1] == ["survey-interview"])
ok("with what was attached", any(s.attachments.get("score") == 0.75 for s in listed))

# The whole loop, with a responder that answers text and picks the first summary.
played = con.simulate(SIM_SURVEY, "question:day",
                      responder=lambda st: 0 if st["expects"] == "summary" else "I taught all morning.")
ok("simulate() plays a simulation to its end", played.status == "completed")

whole = con.start_simulation(SIM_SURVEY, "survey-interview")
ok("a question with options expects a choice", whole.expects == "choice"
   and [c["text"] for c in whole.stimulus["question"]["choices"]] == ["Bad", "Neutral", "Good"])

try:
    con.start_simulation(SIM_SURVEY, "question:exhausted")
    ok("a used-up budget stops with its own error", False)
except BudgetExhausted as err:
    ok("a used-up budget stops with its own error, at once", err.retry_after == 3600 and err.reason == "budget_exhausted")

played.delete()
ok("a simulation can be deleted", played.status == "deleted")

print("\nPandas")
try:
    df = con.frame(SURVEY)
    ok("the frame has one row per response", len(df) == 3)
    # pakete-2811-14: before the first response a frame without a single column — df["mood"] was a KeyError.
    empty = con.frame(987654321)
    ok("a study without responses gives 0 rows with the codebook's columns",
       len(empty) == 0 and "mood" in empty.columns and list(empty.columns[:2]) == ["response_id", "response_status"])
    ok("a categorical question becomes a Categorical", str(df["mood"].dtype) == "category")
    ok("with the real labels", list(df["mood"].cat.categories) == ["Bad", "Neutral", "Good"])
    ok("and the first answer reads as its label", df["mood"].iloc[0] == "Good")
    # As text these sort lexically and compare against a Timestamp without complaining.
    ok("completed_at is a timestamp, not text",
       str(df["completed_at"].dtype).startswith("datetime64"))
    ok("carrying the platform's time zone", df["completed_at"].dt.tz is not None)
    ok("so a duration can simply be computed",
       (df["completed_at"] - df["started_at"]).dt.total_seconds().gt(0).all())
    ok("the codebook is kept with the frame", [v["name"] for v in df.attrs["sondavi_codebook"]] == names)
    ok("the internal fields are columns of their own", (df["__locale"] == "default").all())

    import pandas as pd
    from sondavi.client import _apply_codebook  # noqa: E402 - the top-level rules, synthetic cases

    print("\nMatrix cells in a frame get the codebook too")
    # The recording holds an answer whose option was deleted afterwards; what unnest says about
    # it is checked below.
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        fu = unnest(df)
    ok("unnest takes the frame", "b5.worry" in fu.columns and "b5" not in fu.columns)
    ok("and leaves the frame it was given alone", "b5" in df.columns)
    ok("a matrix cell with value labels becomes a Categorical", str(fu["b5.worry"].dtype) == "category")
    ok("reading as its label", fu["b5.worry"].iloc[0] == "A little")
    ok("an off-scale option keeps its own label", fu["b5.worry"].iloc[1] == "Don't know")
    columns = list(fu.columns)
    ok("the reversed copy follows its item", columns[columns.index("b5.worry") + 1] == "b5.worry_r")
    # Computed from the answer as given, before the cell became a Categorical.
    ok("as a number: 2 on a 1-5 scale becomes 4",
       str(fu["b5.worry_r"].dtype).startswith(("float", "int")) and fu["b5.worry_r"].iloc[0] == 4)
    ok("dk has no reversed value", pd.isna(fu["b5.worry_r"].iloc[1]))
    ok("an unmarked row gets no copy", "b5.calm_r" not in fu.columns)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        ok("frame(unnest=True) gives the same frame", con.frame(SURVEY, unnest=True).equals(fu))
    dfi = con.frame(INTERVIEW)
    fi = unnest(dfi)
    ok("an interview's ending is a Categorical with the codebook's labels",
       str(fi["talk.status"].dtype) == "category" and fi["talk.status"].iloc[1] == "Ended early after technical problems")
    said = lambda table: [(r["question"], r["message"], r["role"], r["answer"], r["text"], r["input"]) for r in table]
    ok("conversations() takes the frame as well", said(conversations(dfi)) == said(talk))
    print("\nScale scores from a frame")
    # The category codes are positions: "Don't know", the sixth option, is code 5 — 6 counted
    # from one. items() reads the numbers from the codebook instead.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        ft = items(fu, scale_items)
    ok("the items come as numbers", list(ft.columns) == ["b5.calm", "b5.worry_r"]
       and all(str(t).startswith("float") for t in ft.dtypes))
    ok('"Don\'t know" is no number, not 6',
       fu["b5.worry"].cat.codes.iloc[1] + 1 == 6 and pd.isna(ft["b5.worry_r"].iloc[1]))
    ok("the same numbers as from the rows", ft.iloc[0].to_dict() == {"b5.calm": 4.0, "b5.worry_r": 4.0})
    # Row 999 is the fixture server's replay of the first one (its second page); filtered out.
    ok("a frame carries its codebook, also when filtered",
       list(scale(fu[fu["response_id"] != 999], scale_items, min_items=1)) == [4.0, 6.0])
    ok("the score is a Series on the frame's index", scale(fu, scale_items).index.equals(fu.index))
    raw_cells = unnest(df, codebook=[])
    ok("codebook=[] leaves the cells as stored",
       list(raw_cells["b5.worry"]) == [2, "dk", 2] and "b5.worry_r" not in raw_cells.columns)

    print("\nAnswers without a value label")
    # Mapped against the labels alone they became NaN, which reads as "not answered".
    calm_warnings = [str(w.message) for w in caught if "b5.calm" in str(w.message)]
    ok("are kept, named by their value", fu["b5.calm"].iloc[1] == "6")
    ok("as a category after the labelled ones", list(fu["b5.calm"].cat.categories) == [
        "Not at all", "A little", "Somewhat", "Very", "Completely", "Don't know", "6"])
    ok("the analyst is warned once for the column, with the value",
       len(calm_warnings) == 1 and '"6"' in calm_warnings[0])
    ok("a column whose answers all have labels is not mentioned",
       not any("b5.worry" in str(w.message) for w in caught))

    # Two cases where every answer of a column used to become NaN: a yes/no answer compared
    # as "True" with the codebook's "true", and a numeric code in a column pandas made float
    # because one answer is missing ("4.0" against "4"). And a multiple-choice answer, which
    # matched as text became an empty Categorical.
    with warnings.catch_warnings(record=True) as caught_top:
        warnings.simplefilter("always")
        top = _apply_codebook(pd.DataFrame({
            "consent": [True, False, None], "code": [4, None, 2], "multi": [["a"], ["a", "b"], None],
            "q.a": [2, None, 5], "q.a_r": ["9", "dk", None],
        }), [
            {"name": "consent", "value_labels": [{"value": "true", "text": "Yes"}, {"value": "false", "text": "No"}]},
            {"name": "code", "value_labels": [{"value": "2", "text": "Two"}, {"value": "4", "text": "Four"}]},
            {"name": "multi", "value_labels": [{"value": "a", "text": "A"}, {"value": "b", "text": "B"}]},
            *synthetic_cb,
        ])
    ok("a yes/no answer reads as its label", list(top["consent"].iloc[:2]) == ["Yes", "No"])
    ok("a numeric code in a column with a missing answer finds its label",
       list(top["code"].iloc[[0, 2]]) == ["Four", "Two"])
    ok("a multiple-choice answer stays a list", top["multi"].iloc[1] == ["a", "b"])
    columns = list(top.columns)
    ok("a reverse-scored column at the top level gets its copy as well",
       columns[columns.index("q.a") + 1] == "q.a_r2" and list(top["q.a_r2"].iloc[[0, 2]]) == [6, 3])
    ok("a numeric variable says which answers are no numbers",
       any("`q.a_r`" in str(w.message) and '"dk"' in str(w.message) for w in caught_top))
    ok("and nothing else is warned about", len(caught_top) == 1)
except RuntimeError as err:
    print("  (skipped:", err, ")")

print("\nUploaded files (SPECS §87)")
import hashlib  # noqa: E402
import tempfile  # noqa: E402

rows_for_files = con.responses(SURVEY)
first_upload = next(r for r in rows_for_files if r.get("drawing"))
ok("a response names its files and refers to them, the file is not in it",
   all(str(f["content"]).startswith("sondavi-file:") and "name" in f and "size" in f for f in first_upload["drawing"]))
with tempfile.TemporaryDirectory() as folder:
    files = con.files(SURVEY, folder=folder)
    ok("every uploaded file arrives, one row each", len(files) == 3)
    by_name = {f["original_name"]: f for f in files}
    anna = by_name.get("Anna drawing.png", {})
    ok("each row says whose file it is and where it now lies",
       anna.get("response_id") == first_upload["response_id"] and anna.get("question") == "drawing"
       and anna.get("file_number") == 1 and os.path.isfile(anna.get("local_path", "")))
    ok("the file on disk is the one uploaded (sha256, size)",
       hashlib.sha256(Path(anna["local_path"]).read_bytes()).hexdigest() == anna["sha256"]
       and Path(anna["local_path"]).stat().st_size == anna["size"])
    ok("files are named by response, never by the name the participant gave",
       all("Anna" not in f["path"] and "Cleo" not in f["path"] for f in files)
       and anna["path"] == f"drawing/{anna['response_id']}-1.png")
    ok("the token may read identifiers, so the respondent is named", anna.get("respondent_id") == "PNL-1")
    notes = by_name.get("notes.txt", {})
    ok("a text file is listed with its type and its size in bytes",
       notes.get("type") == "text/plain" and notes.get("size") == len("two lines\nof notes".encode()))
with tempfile.TemporaryDirectory() as folder:
    plain = connect(BASE, "sdv_" + "P" * 48).files(SURVEY, folder=folder)
    ok("without the ability to read identifiers there is no respondent_id",
       len(plain) == 3 and all("respondent_id" not in f for f in plain))

with tempfile.TemporaryDirectory() as folder:
    fails_with("a 404 for the files names an older platform as one reason", "0.106", lambda: con.files(surveys[1]["id"], folder=folder))

print("\nThe question types used most (a study of its own)")
# The fifth study holds what the first does not: multiple choice with None and Other, a tag box, a ranking, a
# rating, yes/no, a drop-down with Don't know, text boxes, a constant sum with its total, an SDQ-like matrix with
# subscales and the questionnaire's own scale scores, and a loop with a score per copy. The platform's export file of
# the same study is the yardstick (tests/fixtures/export_types_flat.json).
TYPES = next(sv["id"] for sv in surveys if sv["title"] == "TEST Types study")
ty = con.responses(TYPES)
ty_cb = con.codebook(TYPES)
ty_export = json.loads((Path(__file__).parent / "fixtures" / "export_types_flat.json").read_text(encoding="utf-8"))


def as_export(value):
    """A value as the export file writes it: empty for nothing, else its text."""
    if _is_missing(value) or (isinstance(value, str) and value == ""):
        return None
    # A frame's column is float: 6.0 is the platform's 6.
    return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)


def same_as_export(values, column):
    return [as_export(v) for v in values] == [as_export(r.get(column)) for r in ty_export]


ok("multiple choice arrives as the list of options chosen, None and Other included",
   ty[0]["devices"] == ["phone", "other"] and ty[1]["devices"] == ["none"] and ty[0]["devices-Comment"] == "smartwatch")
ok("a rating is a number, yes/no true/false, Don't know its own code",
   [r.get("satisfied") for r in ty] == [4, 2, 5] and [r.get("consent") for r in ty] == [True, False, None]
   and [r.get("country") for r in ty] == ["de", "dontknow", None])
ok("the seed of SurveyJS' random orders comes along as a field of its own", [r.get("__random_seed") for r in ty] == [1000, 1001, 1002])

opts = options(ty, codebook=ty_cb)
option_fields = [k for k in opts[0] if k.split(".")[0] in ("devices", "apps", "rank") and "." in k]
keys0 = list(opts[0])
ok("one field per option, the codebook's options in its order, right after the question",
   keys0[keys0.index("devices") + 1:keys0.index("devices") + 6] == [f"devices.{o}" for o in ("phone", "laptop", "tablet", "none", "other")])
ok("every option field has the export file's values, row by row (1 chosen, 0 not, empty unanswered; a ranking's place)",
   len(option_fields) == 11 and all(same_as_export([r.get(f) for r in opts], f) for f in option_fields))
ok("an unanswered question gets its option fields too, empty", all(opts[2].get(f, "absent") is None for f in option_fields))
ok("the question's own list stays", opts[0]["devices"] == ["phone", "other"])
ok("names= picks the questions",
   [k for k in options(ty, ["rank"], codebook=ty_cb)[0] if k.startswith("rank.")] == ["rank.family", "rank.friends", "rank.school"])
fails_with("a field that is no list of options is refused", "satisfied", lambda: options(ty, ["satisfied"], codebook=ty_cb))

# pakete-2811-01: the README's `unnest(rows)` gave every option of a ranking the place 1, as if ticked.
import warnings as _warnings
rank_places = [r.get("rank.family") for r in options(ty, codebook=ty_cb)]
ok("rows from responses() know their question types: a ranking's places without passing the codebook",
   [r.get("rank.family") for r in unnest(ty)] == rank_places and [r.get("rank.family") for r in options(ty)] == rank_places
   and rank_places == [2, 3, None] and [r.get("rank.school") for r in unnest(ty)][:2] == [3, 1])
with _warnings.catch_warnings(record=True) as caught:
    _warnings.simplefilter("always")
    options([dict(r) for r in ty], ["rank"])
ok("rows without them say that a ranking cannot be told from ticked options",
   any("ranking" in str(w.message) and "codebook" in str(w.message) for w in caught))
# pakete-2811-46: the warning named "meta_url_params_from_default" — the URL parameters the page filled in, no question.
from sondavi.client import Rows as _Rows  # noqa: E402
with_meta = _Rows([{**r, "meta_url_params_from_default": ["src", "lang"]} for r in ty])
with_meta.types = dict(ty.types)
with _warnings.catch_warnings(record=True) as caught:
    _warnings.simplefilter("always")
    spread = options(with_meta)
ok("a field the platform adds (meta_…) is no question: neither spread nor warned about",
   not caught and not any(k.startswith("meta_url_params_from_default.") for r in spread for k in r)
   and [r.get("rank.family") for r in spread] == rank_places)

# pakete-2811-50: the README's `[r for r in rows if …] + fresh` gave a plain list without the question types, and unnest()
# set every place of a ranking to 1 again.
from sondavi.client import Rows  # noqa: E402
# pakete-2811-52: a copy kept up to date never heard of a response deleted since (SPECS §66.5a).
gone = con.deleted(SURVEY, since=datetime(2026, 1, 1))
ok("deleted(): the response erased in the recording, with when it went and how long the platform remembers it",
   len(gone) == 1 and isinstance(gone[0]["deleted_at"], datetime) and gone[0]["deleted_at"].tzinfo is not None
   and con.last_kept_days == 730)
import urllib.request  # noqa: E402
_asked = urllib.request.Request(f"{BASE}/__last_deleted_query", headers={"Authorization": f"Bearer {TOKEN}"})
asked = json.loads(urllib.request.urlopen(_asked).read().decode())
ok("... asked since the moment given", "2026-01-01" in urllib.parse.unquote(asked.get("since", "")))
before = con.responses(SURVEY)
ids = {r["response_id"] for r in gone}
fresh_rows = []
kept = [r for r in before if r["response_id"] not in ({r["response_id"] for r in fresh_rows} | ids)] + fresh_rows
ok("the README's recipe: the rows you had lose it, the others stay",
   bool(ids & {r["response_id"] for r in before}) and {r["response_id"] for r in kept} == {r["response_id"] for r in before} - ids)
fails_with("an older platform without the question is named", "0.140", lambda: con.deleted(surveys[1]["id"]))

fresh = con.responses(TYPES, changed_since="2026-01-01T00:00:00Z", max_rows=1)
fresh_ids = {r["response_id"] for r in fresh}
updated = [r for r in ty if r["response_id"] not in fresh_ids] + fresh
with _warnings.catch_warnings(record=True) as caught:
    _warnings.simplefilter("always")
    updated_places = sorted(r.get("rank.family") or 0 for r in unnest(updated))
ok("the README's way of bringing rows up to date keeps the question types: a ranking keeps its places",
   isinstance(updated, Rows) and updated.types == ty.types and len(updated) == len(ty)
   and updated_places == sorted(p or 0 for p in rank_places) and not any("ranking" in str(w.message) for w in caught))
ok("rows + rows too", isinstance(fresh + ty, Rows) and (fresh + ty).types == ty.types)
# pakete-2811-53: a run that found nothing new — fresh rows without types, and the recipe's result lost them.
nothing_new = con.responses(TYPES, max_rows=0)
recipe = [r for r in ty if r["response_id"] not in {r["response_id"] for r in nothing_new}] + nothing_new
ok("nothing new: the rows still know their question types, a ranking keeps its places",
   len(nothing_new) == 0 and nothing_new.types == ty.types and isinstance(recipe, Rows) and recipe.types == ty.types
   and sorted(r.get("rank.family") or 0 for r in unnest(recipe)) == sorted(p or 0 for p in rank_places))

# pakete-2811-57 (round 8): the README's first recipe — keep the complete ones, then unnest() — gave a plain list without
# the question types, and every place of a ranking was 1 again. Each row knows them now, so a filtered list does too.
done = [r for r in ty if r["response_status"] == "complete"]
expected_places = [r.get("rank.family") for r in options(ty, codebook=ty_cb) if r["response_status"] == "complete"]
with _warnings.catch_warnings(record=True) as caught:
    _warnings.simplefilter("always")
    done_places = [r.get("rank.family") for r in unnest(done)]
ok("the README's filter keeps the question types: a ranking keeps its places, without a warning",
   len(done) > 0 and done_places == expected_places and not any("ranking" in str(w.message) for w in caught))
ok("... also after unnest(): a filtered list of its rows still knows them",
   [r.get("rank.family") for r in options([r for r in unnest(ty, options=False)])] == rank_places)
with _warnings.catch_warnings(record=True) as caught:
    _warnings.simplefilter("always")
    unnest([dict(r) for r in ty])
here = Path(__file__).resolve()
ok("the warning names the line of the call, not one of the package's",
   any(Path(w.filename).resolve() == here for w in caught))

# pakete-2811-55 (round 8): after fetching only the changes, fingerprint() named that fetch — 0 rows — while the rows held
# were the README's update of the earlier ones. As in R (sondavi_update()), it refuses and says how to get a line to cite.
con.responses(TYPES, changed_since="2026-01-01T00:00:00Z", max_rows=1)
fails_with("after a fetch of the changes only, fingerprint() refuses", "fetch them again", lambda: con.fingerprint())
con.responses(TYPES)
ok("a whole fetch afterwards gives the line again", f"survey {TYPES}" in con.fingerprint())

tf = unnest(ty, codebook=ty_cb)
ok("unnest() keeps a multiple choice whole and adds the option fields",
   tf[0]["devices"] == ["phone", "other"] and all(same_as_export([r.get(f) for r in tf], f) for f in option_fields)
   and not any(k.startswith("devices.0") for r in tf for k in r))
ok("options=False keeps only the lists", not any(f in unnest(ty, codebook=ty_cb, options=False)[0] for f in option_fields))
ok("text boxes, a constant sum and its total spread like the export",
   [r.get("contact.phone") for r in tf[:2]] == ["+49 30 123", "+43 1 999"]
   and same_as_export([r.get("split-total.points") for r in tf], "split-total.points")
   and same_as_export([r.get("split.o2.points") for r in tf], "split.o2.points"))

print("\nThe questionnaire's own scale scores, worked out again")
by_name = {v["name"]: v for v in ty_cb}
ok("the codebook names each row's subscale", [by_name[n].get("subscale") for n in ("sdq.e1", "sdq.c1", "sdq.p1")] == ["emo", "con", "pro"])
ok("and how each score is worked out",
   by_name["sdq_total"]["scale_score"] == {"matrix": "sdq", "method": "sum", "min_items": 3, "subscales": ["emo", "con"],
                                           "items": ["sdq.e1", "sdq.e2", "sdq.c1", "sdq.c2"]})
for score_name in ("sdq_emo", "sdq_con", "sdq_total", "sdq_mean", "child.0.k_score", "child.1.k_score"):
    got = scale(tf, codebook=ty_cb, score=score_name)
    ok(f'score="{score_name}" gives the stored score of every row (and the export\'s)',
       got == [r.get(score_name) for r in tf] and same_as_export(got, score_name))
ok('method="sum" by hand gives the same as the subscale\'s score', scale(tf, ["sdq.e1", "sdq.e2"], codebook=ty_cb, method="sum") == [3, None, None])
ok("a sum over fewer items when fewer are asked for", scale(tf, ["sdq.e1", "sdq.e2"], codebook=ty_cb, min_items=1, method="sum") == [3, 1, None])
ok("the score's minimum can be lowered on purpose", scale(tf, codebook=ty_cb, score="sdq_emo", min_items=1) == [3, 1, None])
ok("a row of the score nobody answered (b in the second child) is simply unanswered, not an error",
   scale(tf, codebook=ty_cb, score="child.1.k_score") == [2, None, None]
   # The field is there and empty, as in the export (pakete-2811-29: it used to be missing).
   and all(r.get("child.1.k.b", "absent") is None for r in tf) and same_as_export([r.get("child.1.k.b") for r in tf], "child.1.k.b"))
fails_with("an unknown method is refused", "median", lambda: scale(tf, ["sdq.e1"], codebook=ty_cb, method="median"))
fails_with("a variable that is no scale score says so", "no scale score", lambda: scale(tf, codebook=ty_cb, score="satisfied"))
older = [{k: v for k, v in var.items() if k != "scale_score"} for var in ty_cb]
fails_with("an older platform without the rule: a plain message naming the way by hand", "name the items and the method",
           lambda: scale(tf, codebook=older, score="sdq_emo"))
fails_with("neither items nor score: a plain message", "Name the items", lambda: scale(tf, codebook=ty_cb))
# pakete-2811-17: on rows not unnested every score was None, without a word.
fails_with("score= on rows not unnested says to unnest them", "unnest", lambda: scale(ty, codebook=ty_cb, score="sdq_emo"))
fails_with("... in a loop too", "unnest", lambda: scale(ty, codebook=ty_cb, score="child.1.k_score"))

try:
    import pandas  # noqa: F401
    tdf = con.frame(TYPES)
    tflat = unnest(tdf)
    ok("pandas: unnest() adds the option columns after the list, with the export's values",
       all(same_as_export(list(tflat[f]), f) for f in option_fields) and str(tflat["devices.phone"].dtype) == "Int64")
    ok("pandas: score= reads the codebook the frame carries",
       same_as_export(list(scale(tflat, score="sdq_total")), "sdq_total") and same_as_export(list(scale(tflat, score="child.1.k_score")), "child.1.k_score"))
    fails_with("pandas: score= on a frame not unnested says to unnest it", "unnest", lambda: scale(tdf, score="sdq_total"))
except ImportError:
    print("  (pandas not installed — the frame checks are skipped)")

# gesamt3-0112-13: Kurdish came in after a parent had answered; sprachen.ku was 0, "not chosen", for them.
_off_cb = [{"name": "sprachen", "type": "categorical", "surveyjs_type": "checkbox", "value_labels": [
    {"value": "de", "text": "German"},
    {"value": "ku", "text": "Kurdish", "offered": [{"from": "2026-12-01T23:31:55Z", "until": None}]},
    {"value": "en", "text": "English", "offered": [{"from": None, "until": "2026-12-01T23:56:13Z"}]}]}]
_off_rows = [{"started_at": "2026-12-01T22:48:01Z", "sprachen": ["de", "en"]},
             {"started_at": datetime(2026, 12, 1, 23, 40, tzinfo=_timezone.utc), "sprachen": ["ku"]},
             {"started_at": "2026-12-02 00:10:00", "sprachen": ["de"]},
             {"started_at": None, "sprachen": ["de"]}]
_off = options(_off_rows, codebook=_off_cb)
ok("an option added after a response began is None for it, not 0", [r["sprachen.ku"] for r in _off][:3] == [None, 1, 0])
ok("an option taken out is None for a response begun after", [r["sprachen.en"] for r in _off][:3] == [1, 0, None])
ok("without a start time the old rule (0)", _off[3]["sprachen.ku"] == 0)
ok("an option offered throughout is as before", [r["sprachen.de"] for r in _off] == [1, 0, 1, 1])

# gesamt9-0512-29: without a codebook passed, unnest() of what responses() or waves() returned wrote 0 ("not chosen") for
# people the option was never offered to — the export leaves it empty. responses() fetches the codebook anyway: the rows
# keep when each option was there to choose, as they keep the question types.
_off_con = connect(BASE, TOKEN)
_off_con._iter_responses = lambda survey_id, *a, **k: iter([
    {"response_id": 1, "respondent_id": "P1", "started_at": "2026-12-01T22:48:01Z", "sprachen": ["de"]},
    {"response_id": 2, "respondent_id": "P2", "started_at": "2026-12-02T00:10:00Z", "sprachen": ["ku"]}] if survey_id == 1 else [
    {"response_id": 3, "respondent_id": "P1", "started_at": "2026-12-02T01:00:00Z", "sprachen": ["de"]},
    {"response_id": 4, "respondent_id": "P2", "started_at": "2026-12-02T01:10:00Z", "sprachen": ["ku"]}])
_off_con._codebook_or_none = lambda survey_id: _off_cb
_off_con.codebook = lambda survey_id: _off_cb
_raw = unnest(_off_con.responses(1, parse_dates=False))
ok("responses() + unnest() without a codebook: an option not yet offered is None, as in the export",
   [r["sprachen.ku"] for r in _raw] == [None, 1])
ok("… and options() on the rows alike", [r["sprachen.ku"] for r in options(_off_con.responses(1, parse_dates=False))] == [None, 1])
ok("… also on a list filtered by hand", [r["sprachen.ku"] for r in unnest([r for r in _off_con.responses(1, parse_dates=False)])] == [None, 1])
with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    _w = unnest(_off_con.waves([1, 2], parse_dates=False))
_p1 = next(r for r in _w if r["respondent_id"] == "P1")
ok("waves() + unnest(): each wave's option by that wave's start", _p1["sprachen_wave1.ku"] is None and _p1["sprachen_wave2.ku"] == 0
   and next(r for r in _w if r["respondent_id"] == "P2")["sprachen_wave1.ku"] == 1)

# pakete-2811-59 (round 9): the help of fingerprint() ended with an ID of our own test rounds. What a researcher reads with
# help() names no such ID: the docstrings of every public name of the package, and of the client's public methods.
import inspect as _inspect  # noqa: E402
import re as _re  # noqa: E402
import sondavi as _pkg  # noqa: E402
import sondavi.client as _client  # noqa: E402

_internal_id = _re.compile(r"\b(?:[a-z]+-\d{4}-\d+|E-\d+)\b")
_public = [(f"sondavi.{n}", o) for m in (_pkg, _client) for n, o in vars(m).items() if not n.startswith("_") and getattr(o, "__module__", "").startswith("sondavi")]
_public += [(f"Client.{n}", o) for n, o in vars(type(con)).items() if not n.startswith("_") and callable(o)]
_named = sorted({name for name, obj in _public if _internal_id.search(_inspect.getdoc(obj) or "")})
ok("no help a researcher reads names an ID of our test rounds: " + (", ".join(_named) or "none"), not _named)

print(f"\n{checks - failures}/{checks} checks passed")
sys.exit(1 if failures else 0)
