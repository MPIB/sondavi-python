# sondavi 0.12.2

* `verify()` reads certificates of format version 2: a research team may correct an answer after the participant sent
  the response, and a certificate of a file holding such a value names the cell (`.corrected_cells`, printed after the
  rest: stored, but not what the participant entered). Before, such a certificate was "not a certificate of a supported
  version". Every other certificate stays version 1.
* `unnest()` keeps `corrected_answers` as one value, "birth_year; age", as the platform's export file: a row the research
  team corrected after it was sent names the corrected answers there (December 2026). Spread as options it made a field
  for every answer name.
* `snapshot()` warns how many unfinished responses the platform left out (`Snapshot.unfinished_left_out`): since December
  2026 a snapshot holds complete and screened-out responses only — an unfinished one in it changed after it was recorded.
  `snapshot_responses()` warns that the answers changed when every response is still there but the snapshot is no longer
  complete, instead of "0 of N responses have been deleted".
* An option added to a running survey (or taken out) is None, not 0, for a person it was not offered to also without
  a codebook: the rows of `responses()` keep when each option was offered (`rows.offered`), and `waves()` keeps it per
  wave, read against that wave's own start. `unnest()` of such rows wrote 0 ("not chosen") for people the option was
  never offered to; the platform's export leaves it empty.
* `verify()` says that every certified value is what the platform stored, no longer "as participants entered it": a
  platform stores also what the research team entered for a person, the values the questionnaire worked out and a
  panel's columns as the team entered them.
* `waves()` keeps one response per person and wave: the most finished, of equals the latest, as the platform's export of
  the study series does, and warns how many people answered a wave more than once. A link opened in a second browser
  after completing a wave left an unfinished response there, and `waves()` took it instead of the completed one.
* `waves()` takes the panel columns (`panel`, `panel_<column>`) from the last wave that has them, no longer from the
  first. A response sent since the platform keeps panel values with each response (December 2026) keeps the panel as it
  was then; a group or class corrected in the panel between two waves now shows its newer value.
* A question nobody answered has its key in every row, empty, as the platform's files have its column. It had none:
  `row["q"]` was a KeyError, and `waves()` had no `q_wave9`, so a script ran differently once somebody answered.
* `scale(rows, ["pss"])` with a matrix named as the item came out empty for everyone; it now says to name the matrix's
  rows (after `unnest()`), or the questionnaire's scale score with `score=`.
* `scale()` and `items()` take one name as text, as the R package does: `scale(d, "pss")` read the name letter by
  letter. Without a codebook their message names `con.codebook(<survey id>)` instead of an example number.
* "Not found (404)" also names the case of a project where you see the results only as a summary: a token reads
  nothing there.

# sondavi 0.12.1

* The package's own tests pass on Windows again. One of them named the time zone "Europe/Berlin", which Windows
  knows only with the `tzdata` package installed; it now uses a fixed offset. Nothing changed in the package itself.

# sondavi 0.12.0

## Fetching what is new, and the fingerprint of the whole dataset

Needs platform 0.140 or later for `changed_since` and the digest over every row; with an older one the fingerprint
is the first page's, as before.

* `responses(changed_since=)` gives the responses created **or changed** since a moment: a response begun before
  your last run and finished after it comes along. `since` keeps asking when a response was created, as
  documented. To fetch what is new since the last run, replace the rows you had by `response_id`; rows put together
  with `+` keep what kind of question each answer is, so `unnest()` still tells a ranking from ticked options. A
  response deleted since is not among the fresh rows (`deleted()`, below, names it). After a fetch of the changes
  only, `fingerprint()` refuses and says why — the rows you hold are not one set the platform returned —, as R's
  `sondavi_fingerprint()` does; for a published result fetch everything or take a snapshot.
* `con.deleted(42, since=last_run)` names the responses deleted since — by your team, at a person's request,
  or by the retention period — with their `response_id` and when they went; drop them from the rows you
  keep (README, "Fetching only what is new"). They stayed in such a copy for good. Needs platform 0.140 or
  later; the platform remembers a deletion for two years.
* A `datetime` with a time zone, or an ISO string with `+01:00`, is that moment (one without a zone is UTC). The
  platform used to read it as UTC with the zone dropped, and every incremental run lost the last one or two hours.
* `fingerprint()` names every row you hold: the number of rows of the whole walk (it said the first page's), and a
  digest over all pages, whatever `page_size`, with `max_rows` exactly the rows kept.
* The rows `responses()` returns know the kind of each question (`rows.types`): `unnest(rows)` and
  `options(rows)` give a ranking its places instead of reading it as ticked options (every place was 1). So does
  a list made of them — the README's `[r for r in rows if r["response_status"] == "complete"]`, a slice, `filter()`:
  each row knows the types too. Rows that know no types say so with a warning, which names the line of your script
  that called.
* `scale(..., score=)` on data that are not unnested raises `use scale(unnest(data), score=...)` instead of giving
  NaN for every row.
* In `waves()` a response without a respondent ID (collected while the study was anonymous) is a row of its own.
  All such responses were gathered into one row, and every one but the last was lost without a warning.
* The docstring of `responses()` says what `include_test=True` does: the responses of the test link **instead of**
  the real ones.
* `frame()` of a study without responses gives 0 rows with the codebook's columns (it had no column at all), so a
  script written before the field opens runs.
* `fingerprint()` names the study (`survey 42, 318 rows, …`), and after `waves()` every study joined — it gave the
  last one fetched, without its id.
* The rows of `snapshot_responses()` say how many recorded responses are gone now (`rows.missing_rows`); the
  README's example printed the count from when the snapshot was made.
* `markings(..., frame=True)` and `conversations(..., frame=True)` give a pandas DataFrame with its columns also when
  there is no row; `markings()` takes a frame from `frame()` as well.
* `unnest()` writes a File Upload answer as the export does: the question's field naming each file
  (`drawing.png (image/png, 98 bytes)`), then `drawing.name`, `drawing.type` and `drawing.size` (bytes, together).
  It spread the files by position (`drawing.0.name` … `drawing.0.content`), a different number of fields for every
  number of files.
* A list the platform keeps about the link (`meta_url_params_from_default`) stays one value, as in the export
  (`welle; gruppe`); `unnest()` made an option field of each name. `options()` leaves it alone too: it spread it and
  warned that "a ranking's places cannot be told" for a field that is no question.
* `snapshot(since=)` takes a `datetime` as `responses(since=)` does; it raised "Object of type datetime is not JSON
  serializable".
* In `waves()` a wave without responses yet brings its columns, empty (`response_id_w2`, `q1_w2` …), as R does and as
  `frame()` of such a study: `df["q1_w2"]` was a `KeyError` until the wave's first response.
* With a codebook (a frame from `frame()` carries it; for rows pass `codebook=con.codebook(42)`), `unnest()` gives a
  question every field the codebook names for it, in its order, empty where nothing was answered yet — the export's
  columns. It made a field only of what an answer held, so a script that ran on today's data failed on tomorrow's.
* `responses(changed_since=)` that finds nothing new keeps what kind of question each answer is: `kept + fresh` lost
  it, and `unnest()` read every place of a ranking as a ticked option again.
* The help of `waves()` says what becomes of a response without a respondent ID (a row of its own) and why the joined
  rows can be more than the platform's export of the series.
* `include_test=True` says with a warning (`sondavi.OnlyTestResponses`) that it gives the test responses **instead
  of** the real ones (`responses()`, `iter_responses()`, `deleted()`, `files()`, `snapshot()`): the name reads like
  "as well". `warnings.filterwarnings("ignore", category=sondavi.OnlyTestResponses)` quiets it.
* `__shown` stays one field in `unnest()`. From platform 0.140 on, every response carries the platform's record of
  what the person was shown, and `unnest()` made some 30 fields of it (`__shown.v`, `__shown.q`,
  `__shown.rows.<matrix>` …), different from response to response and missing for older ones. It is no answer:
  to tell "shown, but not answered" from "not shown", use "Download with options…" on the survey's Responses page
  and tick "Mark questions shown but not answered". Named in `columns`, it is spread, its lists staying lists (no field
  per name, no warning); the README shows how to tell "shown, left blank".
* `codebook()` says in its help what a value the randomizer sets for each experimental group carries:
  `values_per_group`, which group gets which value (platform 0.140 or later).
* An option added to a running survey is `None`, not 0, in `options()` for a response begun before it came in, and
  so is one taken out for a response begun after: that person could not choose it. The codebook's value labels carry
  `offered` for that — the times an option was offered (`from`, `until`), only for an option that came or went while
  the survey ran. Needs platform 0.140 or later; without `started_at` in the rows it stays 0.

# sondavi 0.11.1

* `unnest()` no longer makes a field of an empty row or entry. A dynamic matrix nobody filled in arrives as a list
  of empty rows from SurveyJS 3.2.4 on, and a dynamic panel always kept its empty entries; both became fields like
  `q.0` holding `{}`. Now they give no field at all, as in the R package.

# sondavi 0.11.0

## The panel's columns

Needs platform 0.114 or later.

* `responses()` brings the columns of the participants' panel, as the platform's data files do:
  `panel` (the panel's name, with one panel per cohort the cohort) and your own columns as
  `panel_<column>`, for example `panel_patient_code` (first name, last name and e-mail address only
  for an identified study). They come with the respondent identifier; `con.last_panel_columns`
  names them.
* `waves()` keeps them once per person instead of one copy per wave (`panel_patient_code`, not
  `panel_patient_code_wave1`, `panel_patient_code_wave2`). A value one wave gives, such as the
  name from an identified wave, is not lost to another wave that does not have it.
* A text question for a number (input type Number or Range) is numeric in the codebook now, also
  as a matrix cell or a field of Multiple Textboxes, so it arrives as a number.

# sondavi 0.10.0

## Fixed

* `snapshot()` without `since` failed with "The since field must be a valid date" (422): it sent
  an empty `since`, which the platform refused. It now leaves it out; platforms from 0.110.1 on
  also accept an empty one, so 0.9.0 works there too.

## Simulations

Play a study's AI interviews from a script (platform 0.107, needs a token with the
permission "Run simulations").

* `components()` lists what can be simulated, each with its parameters — `default` is the
  value the study has now.
* `start_simulation()` begins one with your own parameters and inputs; `Simulation.respond()`
  answers the current stimulus with text, a value or a summary choice. A model call that
  fails records nothing on the platform, so the same response is sent again.
* A question the interview answers with buttons (`stimulus["expects"] == "choice"`) takes
  one of the values it offers, as in the interview: `respond(value=..., other=..., comment=...)`,
  or `respond(skip=True)` where `question["can_skip"]`. Text is not taken there. The
  stimulus lists what the buttons offer (`choices`, `special_items`, `rate_values`, …).
* `simulate()` plays a whole simulation with a function of yours as the respondent.
* `Simulation.attach()` keeps your own data with it; `simulations()` lists them again,
  by run, component or status.
* A used-up daily budget raises `BudgetExhausted` at once, with `retry_after`, instead of
  waiting until midnight. `ApiError` now carries the platform's `reason`.
* `examples/`: prompt optimisation with GEPA, and a plain evolutionary search.

Same as the R package 0.10.0.

# sondavi 0.9.0

## Scale scores of the questionnaire, worked out again

* `scale(data, score="sdq_emo")` works out a scale score the questionnaire computes itself
  (Σ in the editor): the codebook now says which rows it counts - those of its subscales, in a
  loop those of the same copy -, mean or sum, and how many have to be answered. That is the
  way to give responses recorded before a score was added or changed the score of now; the
  platform keeps every response's score as it was computed then. Needs a platform that
  describes its scale scores (version 0.106 or later); with an older one, name the items.
* `scale()` takes `method="sum"` as well as the mean, and gives whole numbers as the platform
  writes them (4, not 4.0) for rows.
* The codebook carries `subscale` on a matrix row and `scale_score` on a scale score.

## Questions with several answers

* `options()` gives one field per option of a multiple-choice question, a tag box, a picture
  choice or a ranking, as the export files have them: 1 when the option was chosen, 0 when the
  question was answered without it, None when it was not answered; for a ranking the option's
  place. In a frame the columns are integers that can be missing (`Int64`).
* `unnest()` adds those fields right after the list (`options=False` leaves them out).

## Tested against more of what researchers ask

The tests now include a study with multiple choice ("None", "Other" with its text), a tag box,
a ranking, a rating, yes/no, a drop-down with "Don't know", text boxes, a constant sum with its
total, an SDQ-like matrix with subscales and the questionnaire's own scale scores, and a loop
with a score per copy - recorded from the platform, and checked value by value against the
platform's own export file. The platform's scale score cases now include sums.

## The files participants uploaded

`con.files(survey_id)` downloads the files of a study's "File Upload" questions and unpacks
them: a folder per question, the files named by response (`drawing/1234-1.png`) rather than by
the name a participant gave them, and a list with one row per file - whose it is
(`response_id`, and `respondent_id` where your token may read it), the original name, type,
size, checksum and `local_path`, where the file now is. Join it to `responses()` over
`response_id`.

In the responses themselves an uploaded file now appears as its name, type, size and a
reference; the file is no longer in the row.

# sondavi 0.8.0

## Verifying a certified dataset

* `verify(data, certificate)` checks a certified dataset — a CSV file the platform issued with
  a `.certificate.json` — and returns a `Verification`: whether every certified cell is what
  participants entered, which survey, organisation and issuer it belongs to, which columns and
  rows were left out and which columns are in the file without being certified — appended
  ones, and a removed column put back. `print()` it for a summary; it is true only when the
  file is valid.
* The file is read strictly, exactly as the platform reads it: UTF-8, quotes as in RFC 4180,
  every row as wide as the header. A file two programs could read differently — a stray quote,
  a lone carriage return, a NUL, a row with more fields than the header — cannot be verified.
* The summary sorts the columns of the file as the platform's verify page does, each in one
  place: certified, in the file but not certified (left out when the certificate was issued,
  computed by the platform, or added afterwards) and missing from the file;
  `Verification.column_groups()` gives the same as lists. It also names the values the
  participant's browser reported and the responses collected offline.
* Only `https://sondavi.io` is trusted unless you name another installation with `trust=`.
  The keys of `https://sondavi.io` published when this version was made come with the
  package, so a certificate signed with one of them is checked without a connection. Any
  other key is fetched from the issuer, or given with `keys=` to check offline.
* A certified *file* — your own CSV, Excel or JSON file, compared by the platform with the
  stored responses or with a file certified earlier — is checked by its fingerprint, whatever
  its format: valid when it is that very file, modified otherwise. `result.basis` and the
  printed summary say how the platform read it, how many responses of the survey it holds,
  which were left out (incomplete, screened out, by group), which columns are your own, which
  are written differently, and which certificate it was derived from.
* To share fewer columns or rows, or another format, certify the changed file on the platform
  that issued the certificate; that works even after the responses were deleted there.
  Deleting columns or rows by hand, or opening the file in a spreadsheet program and saving it
  again, makes the certificate fail.
* Still the standard library alone — the signature check is part of the package.

The package checks itself against certificates the platform itself issued, so the two cannot
read a file differently unnoticed.

# sondavi 0.7.1

## Scale scores as the questionnaire computes them

`scale()` now gives the same numbers as the scale score the platform computes in the
questionnaire ("Add scale score"). Two cases differed:

* An item marked "Reverse-scored" whose scale has no numbers (columns named `column1`,
  `column2` …) was counted as answered, unmirrored. It now counts as unanswered, with a
  warning naming it — its reversed copy is empty in the platform's export, too. `items()`
  gives it as None.
* A `min_items` above the number of items gave None for every row. It now means every item.

The package checks itself against the platform's own cases, so the two cannot drift apart
unnoticed.

# sondavi 0.7.0

## Every row says what became of it

* Each response now carries `response_status`: `"complete"`, `"partial"` (stopped before the
  end) or `"screened_out"`. In `frame()` it is a Categorical with all three categories, in
  this order, so `value_counts()` shows a 0 where nobody was screened out.
* A status this version does not know is kept as a category of its own, with a warning.
* The client now names its own version when it talks to the platform (it said 0.4.0).

# sondavi 0.6.1

## Screened-out participants and bot checks

* A study can now screen people out (the platform's "Screen out participant" rule). Such a
  person is a row like an unfinished one - `completed_at` is None - and carries
  `screened_out_at` and `screen_out_reason` instead. `screened_out_at` arrives as a
  `datetime` like `completed_at`, also in `frame()`.
* A bot check asked as a question arrives as a field of its own, `"passed"` / `"failed"`
  (in `frame()` with its labels), and `bot_check_passed` is filled for every study that checks.

The tests now include a study with a screen-out and a bot check question, recorded from a
real instance.

# sondavi 0.6.0

## AI interviews

* `unnest()` writes an AI interview question the way the platform's export and codebook do:
  `<question>.status`, `.turns`, and where they apply `.answered`, `.skipped` and `.summary`.
  It used to spread the stored conversation into one column per message and field
  (`talk.messages.3.text` …), and the columns the codebook names for the question were missing.
* `conversations(rows)` is the conversation as a long table, one row per message: who
  wrote it, the respondent's answer number, the text, typed or spoken, and when.

The tests now include a study with AI interviews, recorded from a real run.

# sondavi 0.5.0

## Scale scores

* `scale(data, names)` is the scale score per row, `items(data, names)` the items as
  numbers (a DataFrame for `corr()` or a reliability analysis). Name the items as in the
  questionnaire: a reverse-scored one is taken from its reversed copy by itself. Works on a
  frame (which carries its codebook) and on rows (pass `codebook=con.codebook(42)`).
* They read the numbers from the codebook. In a frame the items are Categoricals, whose
  codes are positions: a "Don't know" offered as sixth option was a 6.
* By default every item has to be answered; `min_items` allows gaps on purpose.

The tests now also compare the reversed copies with the platform's own export file of the
same study, value by value.

# sondavi 0.4.0

## Reverse-scored items

On the platform you can mark a matrix row as "Reverse-scored": an item worded the
other way round within a scale. The answer is stored as given, and the platform's
export files add a reversed copy `<name>_r` = (smallest + largest scale value) −
answer.

* `unnest()` now adds the same field, right after the item it mirrors: a number,
  computed from the answer as given, and None for an answer off the scale such as
  "don't know". Name and arithmetic are the platform's, so `b5.worry_r` means the same
  in an exported file and in data read through the API. It needs the codebook: pass
  `codebook=con.codebook(42)` with rows; a DataFrame from `frame()` brings its own.
* The codebook's variables carry `reverse_scored: {"min", "max"}` for a marked row.

This needs a platform that sends `reverse_scored` in the codebook; with an older one
there is simply no copy.

## unnest() takes a DataFrame, and labels the cells

`unnest(con.frame(42))` spreads the nested columns of a frame in place and gives the
new columns the codebook's treatment, as `frame()` does for the questions at the top
level: a matrix cell with value labels becomes a Categorical, a numeric one a number.
`frame()` keeps its codebook in `df.attrs["sondavi_codebook"]` for this;
`codebook=[]` leaves the cells as stored. `frame(42, unnest=True)` gives the same
result.

## Answers without a label are kept (changes existing behaviour)

A value the codebook has no label for — an answer to an option deleted after people
had chosen it, a code added later without a label — used to become NaN in `frame()`.
NaN reads as "not answered", so the answer was lost without notice. It is now kept as
a category of its own, named by the value, after the labelled ones, and a warning
names the column and the values.

A numeric variable holding something that is no number still has NaN there, but now
with a warning saying what was dropped.

## Fixed

* In `frame()`, three kinds of column came out entirely NaN: yes/no questions (the
  codebook writes `true`/`false`, the answers were compared as `True`/`False`),
  numerically coded questions with at least one missing answer (pandas makes such a
  column float, and `4.0` did not match `4`), and multiple-choice questions (a list
  compared as text). The first two now read as their labels; a multiple-choice answer
  stays a list, as in the R package.
* `unnest()` dropped nested fields whose name starts with `__`. They are part of the
  stored answer and are now kept, as the R package always did.

## On the platform's side

The rows now also carry the platform's internal fields under their own names
(`__locale`, `__randomization_order`, …), and a question named like one of the row's
own fields (`source`, `locale`, `completed_at`, …) arrives as `<name>_answer`. The
package passes both through unchanged. **Server-side change — your platform needs
updating for it.**

The features match the R package 0.4.0.

# sondavi 0.3.0

## Image marking questions

The platform has a new question type: participants paint areas or set pins on an
image. Its answer arrives as the stored object — the image, the grid and the cells or
pins.

* `markings()` turns these into one row per painted cell or pin, with the position
  relative to the image and in pixels of the original — the same table as
  `markings.csv` in the platform's image-markings export. This is what a heatmap is
  drawn from.
* `unnest()` writes them the way the CSV export does: one field per marking type,
  cells as row runs (`"2:3-5 3:4"`), pins as `"x,y"` pairs. Before, it spread the
  stored object into `map.image.src`, `map.grid.cols`, … — names the codebook does not
  know.

Same as the R package 0.3.0.

# sondavi 0.2.1

Test infrastructure only; the package itself is unchanged.

The run now picks a free port instead of a fixed one, and checks that the answer on it
comes from the fixture server rather than merely that something is listening — a foreign
service passed the old check, and the tests then ran against it and hung. When the server
does not come up, its output is printed instead of a bare timeout.

# sondavi 0.2.0

Functional parity with the R package.

## Timestamps are timestamps (changes existing behaviour)

`completed_at` and `started_at` now arrive from `responses()` as `datetime` objects in
the platform's own time zone, which the API states in its response. They used to be
strings, and `frame()` was the only place they became dates.

This was worth a breaking change because the old behaviour failed **silently**: strings
sort lexically and compare against a `datetime` without complaining. Pass
`parse_dates=False` if you need the raw strings, e.g. to `json.dumps()` the rows.

The time zone uses `zoneinfo` only when the platform runs on something other than UTC,
and falls back to naive datetimes if the zone database is unavailable — on Windows that
would otherwise mean depending on `tzdata`, and this package depends on nothing.

## New

* `unnest()` spreads matrices and dynamic panels into one field each, using exactly the
  names the platform's own export writes — so an analysis built on an exported file and
  one built on the API agree on variable names. Also as `frame(42, unnest=True)`.
* `Connection.waves()` joins the waves of a study series on the respondent identifier.
  Everyone seen in any wave is kept, so the people who stopped answering stay in the
  table instead of being dropped by an inner join.
* `Connection.fingerprint()` returns the line that belongs next to a published result.
* `snapshot_responses()` now warns when responses have been deleted since the snapshot
  was recorded, and separately when their contents have changed. A replay with fewer
  abilities than the snapshot was recorded with stays quiet — the digests cannot be
  compared there, and a warning that fires when nothing is wrong teaches you to ignore
  the one case it exists for.

## Fixed

* The Windows test run died with a `UnicodeEncodeError`: the console is cp1252 and the
  tick in the output is not in it. The run no longer goes through a shell script either,
  so it is the same on every system.
* The package carried the operator's own institute as the name of the platform. It is
  called Sondavi wherever it runs.

# sondavi 0.1.0

First release: `connect()`, `surveys()`, `codebook()`, `responses()`,
`iter_responses()`, `frame()`, and snapshots for citable datasets.
