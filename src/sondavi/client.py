"""Talking to the platform. Deliberately on the standard library alone, so an
analysis environment needs nothing installed to read its own data."""

from __future__ import annotations

import json
import math
import numbers
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import warnings
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone as _timezone
from typing import Any, Iterator

__all__ = ["connect", "Connection", "ApiError", "BudgetExhausted", "unnest", "markings"]

_USER_AGENT = "sondavi-python/0.11.1"

# The platform's own timestamps, which every study carries. They arrive as wall-clock
# strings without a zone ("2026-09-23 10:45:29"); left as text they sort lexically and
# compare against a datetime without complaining, which is the kind of mistake that
# reaches a paper.
# `screened_out_at` only comes for a study that can screen people out.
_TIMESTAMPS = ("completed_at", "started_at", "screened_out_at")

# What became of each response, in this order (the field `response_status`). In `frame()` a
# Categorical with all three categories, so a count shows 0 for nobody screened out.
RESPONSE_STATUSES = ("complete", "partial", "screened_out")


class ApiError(RuntimeError):
    """The platform refused, and said why. `reason` is the machine-readable cause the
    simulation endpoints give (`budget_exhausted`, `model_failed`, `busy`, …), else None."""

    def __init__(self, status: int, message: str, reason: str | None = None):
        self.status = status
        self.reason = reason
        super().__init__(message)


class BudgetExhausted(ApiError):
    """Your organisation's simulated turns for today are used up.

    Waiting inside the package would mean waiting until midnight, so it stops instead;
    `retry_after` says how many seconds that is.
    """

    def __init__(self, message: str, retry_after: int | None):
        self.retry_after = retry_after
        super().__init__(429, message, "budget_exhausted")


def connect(base_url: str, token: str | None = None) -> "Connection":
    """Open a connection.

    `token` defaults to the SONDAVI_TOKEN environment variable, and that is
    where it belongs.
    """
    token = token if token is not None else os.environ.get("SONDAVI_TOKEN", "")
    if not base_url:
        raise ValueError("base_url is empty.")
    if not token:
        raise ValueError(
            "No token. Export it as\n"
            "    SONDAVI_TOKEN=sdv_...\n"
            "Create one under your account on the platform."
        )
    return Connection(base_url.rstrip("/"), token)



class OnlyTestResponses(UserWarning):
    """`include_test=True` was given: the rows are the test responses only, not the real ones as well."""


def _test_only(include_test: bool, what: str) -> None:
    """Says that `include_test=True` gives test responses INSTEAD of the real ones (pakete-2811-02, round 7): the name reads
    like "as well", and 153 test rows came where 15 real ones were meant. Raised at the caller's line."""
    if include_test:
        warnings.warn(f"include_test=True gives {what} only, not the real ones.", OnlyTestResponses, stacklevel=3)

@dataclass
class Connection:
    base_url: str
    token: str = field(repr=False)

    # ── plumbing ─────────────────────────────────────────────────────────────

    def _request(self, method: str, path: str, query: dict | None = None,
                 body: dict | None = None, max_tries: int = 4, raw: bool = False) -> Any:
        url = f"{self.base_url}/api/v1/{path}"
        if query:
            url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})

        data = json.dumps(body).encode() if body is not None else None
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
        }
        if data is not None:
            headers["Content-Type"] = "application/json"

        for attempt in range(max_tries):
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req) as resp:
                    content = resp.read()
                    return content if raw else json.loads(content.decode())
            except urllib.error.HTTPError as err:
                payload = err.read().decode(errors="replace")
                try:
                    decoded = json.loads(payload)
                    message = decoded.get("message", "")
                    reason = decoded.get("reason")
                except (ValueError, AttributeError):
                    message, reason = "", None

                # The day's simulated turns are used up: waiting for Retry-After would mean
                # waiting until midnight. Say so instead.
                if err.code == 429 and reason == "budget_exhausted":
                    retry = err.headers.get("Retry-After")
                    raise BudgetExhausted(message, int(retry) if retry and retry.isdigit() else None) from None

                # The platform limits per token and says how long to wait.
                # Retrying without reading Retry-After turns a small limit into a
                # long outage — and getting this right is half the reason to ship
                # a package rather than let everyone write their own call.
                if err.code == 429 and attempt < max_tries - 1:
                    time.sleep(float(err.headers.get("Retry-After", 1)))
                    continue

                raise ApiError(err.code, _explain(err.code, message), reason) from None

        raise ApiError(429, "Still rate limited after several attempts.")

    # ── what a researcher asks for ───────────────────────────────────────────

    def surveys(self) -> list[dict]:
        """The studies this token may read."""
        return self._request("GET", "surveys")["data"]

    def codebook(self, survey_id: int) -> list[dict]:
        """Variable names, labels, types and value labels, as the API sends them.

        A matrix row the researcher marked "Reverse-scored" carries
        `reverse_scored: {"min": ..., "max": ...}`, the smallest and largest number on its
        scale; both are None when the scale has no numbers (marked, but nothing to reverse).
        Its reversed copy is (min + max) − answer, which `unnest()` adds as `<name>_r`. The
        copy is not a variable here: the API lists what its rows hold.

        A value the study's randomizer sets for each experimental group (a condition code, a
        dose) carries `values_per_group: {"groups": [{"group": "A", "value": "C1"}, ...],
        "otherwise": ""}` — which group gets which value, and what someone without a group gets
        (platform 0.140 or later).
        """
        return self._request("GET", f"surveys/{survey_id}/codebook")["variables"]

    def responses(self, survey_id: int, since: str | None = None,
                  include_test: bool = False, page_size: int = 500,
                  max_rows: float = float("inf"), parse_dates: bool = True,
                  changed_since: str | None = None) -> list[dict]:
        """All responses, walking the pages for you.

        These are the same rows as the platform's JSON export, which means **partial
        responses are included** when the study saves them: someone who stopped halfway
        is a row whose `completed_at` is None. So is someone the study screened out - their
        row has `screened_out_at` and `screen_out_reason` instead. `len()` is therefore not
        the number of completed participations. Every row says what became of it in
        `response_status` - `"complete"`, `"partial"` or `"screened_out"`:
        `[r for r in rows if r["response_status"] == "complete"]`.

        `since` gives the responses created at or after a moment; `changed_since` those created
        or changed since — a response begun before and finished after it too. A `datetime` with
        a time zone or an ISO string with an offset is that moment; one without a zone is UTC.
        To fetch what is new since the last run, keep the time of the run and replace the rows
        you had by `response_id`:
        `fresh = con.responses(42, changed_since=last_run)`.

        `include_test=True` gives the responses collected through the test link **instead of**
        the real ones, not in addition to them; a warning (`OnlyTestResponses`) says so.

        Afterwards, `fingerprint()` gives the line that belongs next to a published
        result; for a citable dataset use `snapshot()`.
        """
        _test_only(include_test, "the test responses")
        rows = Rows(self._iter_responses(survey_id, since, include_test, page_size, max_rows,
                                         parse_dates, changed_since=changed_since))
        # What kind of question each answer is (pakete-2811-01): without it a ranking's list read as ticked options,
        # every place 1. The answers stay as stored; only options() and unnest() look at it.
        # Also when nothing came (pakete-2811-53): the daily run that finds nothing new is the most common one, and
        # `kept + fresh` lost the types — every place of a ranking 1 again.
        codebook = self._codebook_or_none(survey_id)
        rows.types = {v.get("name"): v.get("surveyjs_type") for v in codebook}
        # When each option was there to choose (gesamt9-0512-29): options() and unnest() of these rows write None, not 0
        # ("not chosen"), for a response begun when an option was not offered — as the export does — without a codebook.
        rows.offered = _offered_windows(codebook)
        # A question nobody answered has no key in any row (gesamt5-0412-14): row["q"] was a KeyError and waves() had no
        # q_wave9, while the CSV had the column. Its key, empty, as in the files.
        if rows:
            absent = [n for n in _own_questions(codebook) if not any(n in row for row in rows)]
            for row in rows:
                for name in absent:
                    row.setdefault(name, None)
        return _with_types(rows)

    def _codebook_or_none(self, survey_id: int) -> list[dict]:
        try:
            return self.codebook(survey_id)
        except ApiError:
            return []

    def _types(self, survey_id: int) -> dict:
        try:
            return {v.get("name"): v.get("surveyjs_type") for v in self.codebook(survey_id)}
        except ApiError:
            return {}

    def iter_responses(self, survey_id: int, since: str | None = None,
                       include_test: bool = False, page_size: int = 500,
                       max_rows: float = float("inf"), parse_dates: bool = True,
                       changed_since: str | None = None) -> Iterator[dict]:
        """The same, one row at a time — for studies too large to hold at once."""
        _test_only(include_test, "the test responses")
        return self._iter_responses(survey_id, since, include_test, page_size, max_rows, parse_dates,
                                    changed_since=changed_since)

    def _iter_responses(self, survey_id: int, since: str | None = None,
                        include_test: bool = False, page_size: int = 500,
                        max_rows: float = float("inf"), parse_dates: bool = True,
                        changed_since: str | None = None) -> Iterator[dict]:
        query = {"per_page": page_size, "since": _moment(since), "changed_since": _moment(changed_since)}
        if include_test:
            query["include_test"] = 1

        seen = 0
        cursor = None
        first = True
        while True:
            if cursor is not None:
                query["cursor"] = cursor
            # No more rows asked for than kept (pakete-2811-35): the fingerprint names exactly the rows you hold.
            if max_rows != float("inf"):
                query["per_page"] = max(1, min(page_size, int(max_rows - seen)))
            body = self._request("GET", f"surveys/{survey_id}/responses", query)
            meta = body["meta"]

            if first:
                first = False
                self.last_fingerprint = dict(meta.get("fingerprint") or {}, survey_id=survey_id)
                if changed_since is not None:
                    self.last_fingerprint["changed_since"] = changed_since
                self.last_timezone = meta.get("timezone") or "UTC"
                # The columns of the people's panel (`panel`, `panel_<column>`): they describe the
                # person, not one response — `waves()` keeps them once.
                self.last_panel_columns = list(meta.get("panel_columns") or [])
            # The digest of every row of the walk, carried from page to page (pakete-2811-35); a platform
            # without it gives the first page's.
            chain = (meta.get("fingerprint") or {}).get("chain")
            if chain:
                query["chain_from"] = chain
                self.last_fingerprint["digest"] = chain

            for row in body["data"]:
                if seen >= max_rows:
                    return
                seen += 1
                self.last_fingerprint["rows"] = seen
                yield _with_real_dates(row, self.last_timezone) if parse_dates else row

            cursor = meta.get("next_cursor")
            if cursor is None or not body["data"] or seen >= max_rows:
                return

    def deleted(self, survey_id: int, since=None, include_test: bool = False) -> list[dict]:
        """The responses deleted since a moment — by your team, at a participant's request, or when the
        study's retention period ran out: `[{"response_id": 17, "deleted_at": datetime(...)}]`, oldest
        deletion first, nothing else of them.

        A copy brought up to date with `changed_since` never hears of them; drop these ids from it:

            fresh = con.responses(42, changed_since=last_run)
            gone = {r["response_id"] for r in con.deleted(42, since=last_run)}
            ids = {r["response_id"] for r in fresh} | gone
            rows = [r for r in rows if r["response_id"] not in ids] + fresh

        `since` takes the forms `responses()` takes. The platform remembers a deletion for two years
        (`con.last_kept_days`); a copy brought up to date less often should be fetched in full again.
        `include_test=True` lists the deleted test responses **instead of** the real ones; a warning says so.
        """
        import datetime as _dt

        _test_only(include_test, "the deleted test responses")
        query = {"per_page": 5000, "since": _moment(since)}
        if include_test:
            query["include_test"] = 1
        rows: list[dict] = []
        cursor = None
        while True:
            if cursor is not None:
                query["cursor"] = cursor
            try:
                body = self._request("GET", f"surveys/{survey_id}/deleted", query)
            except ApiError as err:
                if err.status != 404:
                    raise
                # The route is new: an older platform knows the study but not this question about it.
                raise ApiError(404, f"{err}" + " If the study is in your token's scope, the platform may be older than "
                               "version 0.140, the first to say which responses were deleted.") from None
            for row in body["data"]:
                rows.append({"response_id": row["response_id"],
                             "deleted_at": _dt.datetime.fromisoformat(str(row["deleted_at"]).replace("Z", "+00:00"))})
            self.last_kept_days = (body.get("meta") or {}).get("kept_days")
            cursor = (body.get("meta") or {}).get("next_cursor")
            if cursor is None or not body["data"]:
                return rows

    def files(self, survey_id: int, folder: str | None = None,
              include_test: bool = False) -> list[dict]:
        """The files participants uploaded, downloaded and unpacked — one row per file.

        The platform keeps an uploaded file as a file; the responses only name it
        (`{"name", "type", "size", "content": "sondavi-file:<id>"}`). This fetches all of a
        study's files as one ZIP and unpacks it into `folder` (default:
        `sondavi-files-<survey_id>` in the working directory): a folder per question, named
        like its column (`drawing`, in a loop `child.0.drawing`), the files named by
        response — `<response_id>-<n>.<extension>`, never by the name the participant gave
        them. So the files of one task can be rated together without seeing whose they are.

        Each row: `response_id`, `respondent_id` and the panel columns (only when the token
        may read identifiers and the study shows them), `question`, `question_text`,
        `file_number`, `original_name`, `type`, `size` (bytes), `saved_at`, `test`, `path`
        (inside the ZIP), `sha256`, and `local_path` — where the file now is on this
        computer. Join it to `responses()` over `response_id`.

        `include_test=True` gives the files of the test responses instead; a warning says so.
        """
        import csv
        import io
        import zipfile

        _test_only(include_test, "the files of the test responses")
        query = {"include_test": 1} if include_test else None
        try:
            content = self._request("GET", f"surveys/{survey_id}/files", query, raw=True)
        except ApiError as err:
            if err.status != 404:
                raise
            # The route is new: an older platform knows the study but not this question about it.
            raise ApiError(404, f"{err}" + " If the study is in your token's scope, the platform may be older than "
                           "version 0.106, the first to keep uploaded files as files.") from None
        target = os.path.abspath(folder or f"sondavi-files-{survey_id}")
        os.makedirs(target, exist_ok=True)

        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            for name in archive.namelist():
                # Nothing is written outside the folder, whatever a name in the ZIP says.
                destination = os.path.abspath(os.path.join(target, name))
                if os.path.commonpath([target, destination]) != target:
                    raise ApiError(200, f"The ZIP holds a path outside its folder: {name}")
            archive.extractall(target)
            listing = archive.read("files.csv").decode("utf-8-sig")

        rows = []
        for row in csv.DictReader(io.StringIO(listing)):
            for key in ("response_id", "file_number", "size"):
                if row.get(key, "") != "":
                    row[key] = int(row[key])
            row["local_path"] = os.path.join(target, row["path"])
            rows.append(row)
        return rows

    def fingerprint(self) -> str:
        """The line that belongs next to a published result.

        A live query is not a dataset: run the same script tomorrow and it may return
        different rows. Record this, and a later run that differs is recognisable as a
        different dataset rather than a silent correction. For something citable, use
        `snapshot()`.

        After a fetch of the changes only (`changed_since`) there is no such line: the rows you hold — the earlier ones
        brought up to date — are not one set the platform returned. Fetch them with `responses()` again, or take a
        snapshot. R's `sondavi_fingerprint()` says the same.
        """
        # pakete-2811-55 (round 8): the line named the empty last fetch while 16 rows were held.
        fp = getattr(self, "last_fingerprint", None)
        if not fp:
            raise RuntimeError("Nothing fetched yet — call responses() first.")
        if fp.get("changed_since") is not None:
            raise RuntimeError("The last fetch brought only the changes since " + str(fp["changed_since"]) + ": the rows you "
                               "hold are not one set the platform returned. To cite them, fetch them again with "
                               "responses(), or take a snapshot.")

        # After waves(), one part per study joined (pakete-2811-15: the line named the last wave fetched, without its id).
        def line(part):
            survey = f"survey {part['survey_id']}, " if part.get("survey_id") is not None else ""
            return (f"{survey}{part.get('rows')} rows, fetched {part.get('generated_at')}, "
                    f"digest {str(part.get('digest', ''))[:16]}")

        return "; ".join(line(part) for part in fp["waves"]) if fp.get("waves") else line(fp)

    def waves(self, survey_ids: list[int], names: list[str] | None = None,
              by: str = "respondent_id", **kwargs) -> list[dict]:
        """Join the waves of a study series into one row per person.

        Each wave's fields are suffixed with its name, so `mood` becomes `mood_wave1`
        and `mood_wave2` instead of colliding. The columns of the person's panel — `panel`
        (its name, with a panel per cohort the cohort) and your own, such as `panel_patient_code` —
        describe the person, not a wave: they appear once, unsuffixed, from the last wave that has them —
        each response keeps the panel as it was when it was sent, so a class corrected in between shows its newer value.

        **Everyone is kept, including those who did not take part in every wave** —
        their later fields are simply absent. That is a full outer join rather than an
        inner one on purpose: attrition is usually what a longitudinal design is about,
        and quietly dropping the people who stopped answering would remove exactly the
        cases you want to describe.

        The match needs an identifier, so the token must carry the respondent ability
        and the studies must not be anonymous.

        A response without the identifier — collected while the study was anonymous —
        matches nobody: it stays a row of its own, with only its own wave's fields. The
        platform's export of the study series leaves such responses out and says how many,
        so this list can have more rows than that file. Partial and screened-out responses
        are rows too, as in `responses()`; filter on `response_status_<wave>` for complete ones.

        A person with more than one response in a wave (a second browser after completing it) counts with the most
        finished, of equals the latest — as the platform's export of the series does —, with a warning.
        """
        if len(survey_ids) < 2:
            raise ValueError("Give at least two studies to join.")

        labels = names or [f"wave{i + 1}" for i in range(len(survey_ids))]
        if len(labels) != len(survey_ids):
            raise ValueError("`names` must have one entry per study.")

        joined: dict[Any, dict] = {}
        parts = []
        empty_columns: list[str] = []
        # What each wave's rows know, under the joined names (gesamt9-0512-29): a ranking's order and when each option
        # was there to choose, read against that wave's own start.
        types: dict = {}
        offered: dict = {}
        began: dict = {}
        for survey_id, label in zip(survey_ids, labels):
            rows = self.responses(survey_id, **kwargs)
            parts.append(dict(getattr(self, "last_fingerprint", None) or {}))
            person = set(getattr(self, "last_panel_columns", []) or [])
            for name, kind in _types_of(rows).items():
                if name and name != by and name not in person:
                    types[f"{name}_{label}"] = kind
            for name, windows in _offered_of(rows)[0].items():
                if name != by and name not in person:
                    offered[f"{name}_{label}"] = windows
                    began[f"{name}_{label}"] = f"started_at_{label}"
            if not rows:
                # A wave without responses yet brings its columns, empty, as R does and frame() of such a study
                # (pakete-2811-47): a script written for the wave runs before it starts.
                names = [*ROW_COLUMNS, *(v.get("name") for v in self.codebook(survey_id) if v.get("name") not in ROW_COLUMNS)]
                empty_columns += [f"{name}_{label}" for name in names if name and name != by and name not in person]

            if rows and by not in rows[0]:
                raise ApiError(200, (
                    f"Study {survey_id} returned no `{by}`, so its responses cannot be "
                    f"matched to another wave. Either the token was created without the "
                    f"respondent identifier, or the study is anonymous — in which case the "
                    f"answers are not linkable by design."
                ))

            rows = _one_per_person(rows, by, label)
            for row in rows:
                # A response without a key (collected while the study was anonymous) is a row of its own
                # (pakete-2811-43): under the key None every such response became one person.
                key = row[by] if row[by] not in (None, "") else object()
                target = joined.setdefault(key, {by: row[by]})
                for key, value in row.items():
                    if key == by:
                        continue
                    if key in person:
                        if value is not None or key not in target:
                            target[key] = value
                        continue
                    target[f"{key}_{label}"] = value

        for target in joined.values():
            for column in empty_columns:
                target.setdefault(column, None)

        # The joined data come from every wave: fingerprint() names each, not the last one fetched.
        self.last_fingerprint = {"waves": parts}
        out = Rows(joined.values())
        out.types, out.offered, out.began = types, offered, began
        return _with_types(out)

    def frame(self, survey_id: int, **kwargs):
        """The responses as a pandas DataFrame, with the codebook applied.

        Categorical questions become pandas Categoricals with their real labels
        rather than bare codes — that is what a CSV cannot carry. A value the codebook has
        no label for (an answer to an option deleted after people had chosen it, a code
        added without a label) becomes a category of its own, named by the value, with a
        warning naming the column — not NaN, which would read as "not answered".

        The codebook is kept in `df.attrs["sondavi_codebook"]`, so that `unnest(df)` gives
        the matrix cells it spreads out the same treatment. Pass `unnest=True` to do that
        here: one column per cell, under the names the platform's own export writes, and
        the reversed copy `<name>_r` after a reverse-scored item.
        """
        try:
            import pandas as pd
        except ImportError:  # pragma: no cover - depends on the environment
            raise RuntimeError("frame() needs pandas: pip install 'sondavi[pandas]'") from None

        spread = kwargs.pop("unnest", False)

        df = pd.DataFrame(self.responses(survey_id, **kwargs))
        if df.empty:
            # Before the first response (pakete-2811-14): 0 rows with the columns of the codebook, so a script written
            # before the field opens runs — `df["q1"]` was a KeyError on a frame without any column.
            codebook = self.codebook(survey_id)
            names = [*ROW_COLUMNS, *(v["name"] for v in codebook if v.get("name") not in ROW_COLUMNS)]
            df = pd.DataFrame(columns=names)
            df.attrs["mpi_fingerprint"] = getattr(self, "last_fingerprint", None)
            df.attrs["sondavi_codebook"] = codebook
            return df

        # No date handling here: `responses()` already yields real datetimes, which pandas
        # turns into a datetime64 column by itself. Doing it twice raised
        # "Already tz-aware, use tz_convert" — the kind of error that only appears once
        # both halves are right.

        df = _with_status_categories(df)
        codebook = self.codebook(survey_id)
        df = _apply_codebook(df, codebook)
        df.attrs["mpi_fingerprint"] = getattr(self, "last_fingerprint", None)
        df.attrs["sondavi_codebook"] = codebook

        # Unnested after the codebook rather than before, so the cells are labelled by the
        # same code path as `unnest(con.frame(42))` - one way to get a column, one result.
        return unnest(df) if spread else df


def _own_questions(codebook: list[dict]) -> list[str]:
    """The variables that are a key of a row of their own: not a matrix row or a field of a loop (`parent`), not the
    figures of an interview (`talk.status`) — `unnest()` makes those from their question."""
    names = [v.get("name") for v in codebook or [] if v.get("name")]
    known = set(names)
    return [v["name"] for v in codebook or [] if v.get("name") and not v.get("parent")
            and not ("." in v["name"] and v["name"].split(".", 1)[0] in known)]


# How far a response got, for choosing one per person and wave (as the platform's export of a study series).
_STATUS_RANK = {"partial": 0, "screened_out": 1, "complete": 2}


def _one_per_person(rows: list[dict], by: str, label: str) -> list[dict]:
    """One response per person in a wave: the most finished, of equals the latest (gesamt9-0512-28).

    A person who opened their link in a second browser after completing the wave left an unfinished response there;
    joined by the key, it replaced the completed one without a word. The platform's export of the study series keeps
    the most finished; so does this, and it says how many people had more than one.
    """
    def rank(row: dict) -> tuple:
        try:
            number = float(row.get("response_id"))
        except (TypeError, ValueError):
            number = -1.0
        return (_STATUS_RANK.get(row.get("response_status"), -1), number)

    best: dict = {}
    twice: set = set()
    for index, row in enumerate(rows):
        key = row.get(by)
        if key in (None, ""):
            continue
        if key in best:
            twice.add(key)
            if rank(row) < rank(rows[best[key]]):
                continue
        best[key] = index
    if not twice:
        return rows
    import warnings
    warnings.warn(
        f"{len(twice)} {'person' if len(twice) == 1 else 'people'} answered {label} more than once; the most finished "
        "response of each is kept, as the platform's export of the study series does.",
        stacklevel=3,
    )
    keep = set(best.values())
    return [row for index, row in enumerate(rows) if row.get(by) in (None, "") or index in keep]


# What every row of the API holds (resources/api/openapi-v1.json, ResponseRow, required): the first columns of a frame without rows.
ROW_COLUMNS = ["response_id", "response_status", "completed_at", "started_at"]


def _explain(status: int, message: str) -> str:
    if status == 401:
        return ("The platform rejected the token (401). It may be unknown, expired or revoked — "
                "the answer is deliberately the same for all three. Check your account page.")
    if status == 404:
        return ("Not found (404). Either it does not exist, or this token was not given access "
                "to it — the platform does not distinguish the two on purpose. A token also reads "
                "nothing of a project where you see the results only as a summary.")
    if status == 403:
        return f"Refused (403): {message}"
    return f"The platform answered {status}. {message}".strip()


# ── turning what the platform sends into what Python works with ──────────────────────

def _zone(name: str | None):
    """The platform's time zone, without adding a dependency.

    `zoneinfo` is standard library but needs the `tzdata` package on Windows, which has
    no system zone database — so a named zone falls back to naive datetimes rather than
    making the whole package depend on it. The platform itself runs on UTC, which needs
    neither.
    """
    if not name or name.upper() == "UTC":
        return _timezone.utc
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:
        return None


def _with_real_dates(row: dict, timezone_name: str | None) -> dict:
    tz = _zone(timezone_name)

    for column in _TIMESTAMPS:
        value = row.get(column)
        if not isinstance(value, str):
            continue
        try:
            moment = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        row[column] = moment.replace(tzinfo=tz) if tz is not None else moment

    return row


def _with_status_categories(df):
    """`response_status` as a Categorical with all three categories, in their order. A value
    this version does not know stays, as a category of its own, with a warning."""
    if "response_status" not in df.columns:
        return df
    import pandas as pd

    seen = [v for v in pd.unique(df["response_status"]) if isinstance(v, str)]
    unknown = [v for v in seen if v not in RESPONSE_STATUSES]
    if unknown:
        warnings.warn(f"`response_status` holds {_quoted(unknown)}, which this version of the package "
                      "does not know. It is kept as a category of its own; a newer version may know "
                      "what it means.", stacklevel=3)
    df["response_status"] = pd.Categorical(df["response_status"], categories=[*RESPONSE_STATUSES, *unknown])
    return df


# pakete-2811-57 (round 8): a list filtered by hand lost the types, and every place of a ranking was 1 again.
class Row(dict):
    """One row of `responses()`: the answers as stored, and in `types` what kind of question each is — the same dict as
    its `Rows`. A list of rows filtered or sliced by hand (`[r for r in rows if …]`, the README's first recipe) is a plain
    list; its rows still know their types, so `unnest()` and `options()` tell a ranking's order from ticked options."""
    types: dict = {}
    # When each option was there to choose, and which field holds the start a question is read against (see Rows).
    offered: dict = {}
    began: dict = {}


def _types_of(data) -> dict:
    """The question types of rows: of the `Rows`, else of the rows themselves (a list made of them)."""
    types = getattr(data, "types", None)
    if types:
        return dict(types)
    if isinstance(data, list):
        for row in data:
            if isinstance(row, Row) and row.types:
                return dict(row.types)
    return {}


def _offered_of(data) -> tuple[dict, dict]:
    """When each option was there to choose, and the field of each question's start: of the `Rows`, else of its rows."""
    offered = getattr(data, "offered", None)
    if offered:
        return dict(offered), dict(getattr(data, "began", None) or {})
    if isinstance(data, list):
        for row in data:
            if isinstance(row, Row) and row.offered:
                return dict(row.offered), dict(row.began or {})
    return {}, {}


def _offered_windows(codebook: list[dict]) -> dict:
    """The codebook's `offered` by question and option value (only the options that came or went)."""
    out: dict = {}
    for variable in codebook or []:
        windows = {_value_key(label.get("value")): label["offered"]
                   for label in variable.get("value_labels") or [] if label.get("offered")}
        if windows and variable.get("name"):
            out[variable["name"]] = windows
    return out


def _with_types(rows: "Rows") -> "Rows":
    """Every row of `rows` as a `Row` that knows the types of the whole."""
    for i, row in enumerate(rows):
        if not isinstance(row, Row):
            row = Row(row)
            rows[i] = row
        row.types = rows.types
        row.offered = rows.offered
        row.began = rows.began
    return rows


def _outside_stacklevel() -> int:
    """The `stacklevel` that names the first line outside this package (pakete-2811-57: the warning named
    client.py, the line of `unnest()` inside, not the user's)."""
    import inspect
    package = os.path.dirname(os.path.abspath(__file__))
    for level, frame in enumerate(inspect.stack()[1:], start=1):
        if not os.path.abspath(frame.filename).startswith(package + os.sep):
            return level
    return 2


class Rows(list):
    """What `responses()` returns: the rows, and in `types` what kind of question each answer
    belongs to (from the codebook), so that `options()` and `unnest()` tell a ranking's order
    from ticked options. The answers themselves are as stored. `offered` keeps when each option of a question was there
    to choose (the codebook's `offered`, gesamt9-0512-29), `began` which field holds the start a question's answer is
    read against when it is not `started_at` (the joined waves: `started_at_wave1`)."""
    types: dict = {}
    offered: dict = {}
    began: dict = {}
    # A snapshot's replay: how many of its recorded responses are gone since (see `snapshot_responses()`).
    missing_rows: int = 0

    # Rows put together keep what kind of question each answer is (pakete-2811-50): the README's
    # `[r for r in rows if …] + fresh` gave a plain list, and unnest() read a ranking's places as ticked options, every
    # place 1. `list + Rows` comes here first, because Rows is a subclass of list.
    def __add__(self, other):
        return self._joined(list(self) + list(other), self, other)

    def __radd__(self, other):
        return self._joined(list(other) + list(self), other, self)

    @staticmethod
    def _joined(rows, first, second):
        out = Rows(rows)
        out.types = {**_types_of(first), **_types_of(second)}
        (o1, b1), (o2, b2) = _offered_of(first), _offered_of(second)
        out.offered, out.began = {**o1, **o2}, {**b1, **b2}
        # A copy brought up to date with `changed_since` (the README's recipe) is no set the platform returned: its
        # fingerprint is not the one of the last fetch (pakete-2811-55).
        out.updated = True
        return _with_types(out)


def _moment(value):
    """A moment for `since`/`changed_since`: a datetime with its zone as an ISO string (one without a
    zone is UTC, like the timestamps), a date as its day, a string as given."""
    import datetime as _dt
    if value is None:
        return None
    if isinstance(value, _dt.datetime):
        return value.isoformat() if value.tzinfo else value.replace(tzinfo=_dt.timezone.utc).isoformat()
    if isinstance(value, _dt.date):
        return value.isoformat()
    return str(value)


# What a person was shown, the platform's record of the visit: unnest() keeps it as one value.
SHOWN = "__shown"
# The names of the answers the research team corrected after the response was sent (since December 2026): one value, as in
# the export file.
CORRECTED = "corrected_answers"


def unnest(rows, columns: list[str] | None = None, codebook: list[dict] | None = None, options: bool = True):
    """Spread nested answers into one field each.

    Matrices and dynamic panels arrive nested, because flattening them on arrival would
    invent a shape the platform did not give. This produces exactly the fields the
    platform's own export writes, so a script built on the export file and one built on
    the API agree on the variable names.

    A matrix cell becomes `question.row.column`, an entry of a dynamic panel
    `question.0.field` — counting from zero, as the export does. A multiple-choice answer
    is a list of values and stays one field: there the list IS the answer. Right after it
    come one field per option, as in the export files (see `options()`); `options=False`
    leaves them out.

    `__shown` stays one field: it is the platform's record of what the person was shown
    (platform 0.140 and later), kept for every response from then on, not an answer. Name
    it in `columns` to spread it all the same.

    An image marking answer becomes one field per marking type, as in the export:
    painted cells as row runs ("12:31-40 13:30" = row 12, columns 31 to 40, and row 13,
    column 30), pins as "x,y" pairs. For a heatmap use `markings()` instead, on the rows
    before unnesting.

    `rows` is either what `responses()` returns or a DataFrame from `frame()`.

    With a codebook, a matrix row marked "Reverse-scored" gets its reversed copy
    `<name>_r` right after it, as in the platform's export file: (smallest + largest
    scale value) − answer, computed from the answer as given; an answer off the scale
    ("dk", empty) gives None there. The name is `<name>_r2`, `_r3` … when another variable
    is already called `<name>_r` — the platform's rule. A DataFrame from `frame()` carries
    its codebook, so this happens by itself, and the new columns also become Categoricals
    and numbers like the questions beside them; `codebook=[]` leaves them as stored. For
    rows, pass `codebook=con.codebook(42)`; dicts keep the codes, so only the copies are
    added.
    """
    pd = sys.modules.get("pandas")
    if pd is not None and isinstance(rows, pd.DataFrame):
        return _unnest_frame(rows, columns, codebook, options)

    copies = _reversed_copies(codebook or [])
    leaves = _codebook_leaves(codebook or [])
    out = Rows()
    out.types = _types_of(rows)
    out.offered, out.began = _offered_of(rows)
    lists: dict[str, None] = {}

    for row in rows:
        flat: dict = {}
        # A question the codebook names fields of gets them all, answered or not (pakete-2811-29), where the row
        # would have held it: also a row without the question.
        for parent in leaves:
            if parent not in row and (columns is None or parent in columns):
                row = {**row, parent: None}
        for key, value in row.items():
            if columns is not None and key not in columns:
                flat[key] = value
                continue
            # What the person was shown (`__shown`, platform 0.140) is the platform's record of the visit, not an
            # answer: it stays one value, as in the platform's JSON file. Spread, it made some 30 fields that differ
            # from response to response. Name it in `columns` to spread it all the same.
            if key == SHOWN and columns is None:
                flat[key] = value
                continue
            # What the platform keeps about the link (meta_url_params_from_default) is one value, as in the export
            # file (pakete-2811-21) — not an option field each.
            # So are the names of the answers the research team corrected (`corrected_answers`, since December 2026).
            if (key.startswith("meta_") or key == CORRECTED) and isinstance(value, list):
                flat[key] = _joined(value)
                continue
            pieces = _flatten_answer(value, key)
            if key in leaves:
                pieces = _in_codebook_order(pieces, leaves[key], key)
            for name, leaf in pieces.items():
                flat[name] = leaf
                # What the platform keeps about the visit (`__shown.q` …) holds lists of names, no ticked options.
                if _is_option_list(leaf) and not name.startswith("__"):
                    lists[name] = None
                if name in copies and copies[name]["name"] not in row:
                    flat[copies[name]["name"]] = _reversed(leaf, copies[name]["sum"])
        out.append(flat)

    if options and lists:
        out = _spread_options(out, names=list(lists), codebook=codebook)
    return _with_types(out) if isinstance(out, Rows) else out


def _unnest_frame(df, columns: list[str] | None, codebook: list[dict] | None, options: bool = True):
    import pandas as pd

    codebook = df.attrs.get("sondavi_codebook") if codebook is None else codebook
    df = df.copy()
    for column in [c for c in df.columns if (str(c).startswith("meta_") or c == CORRECTED) and df[c].dtype == object]:
        df[column] = df[column].map(lambda v: _joined(v) if isinstance(v, list) else v)
    nested = [c for c in df.columns
              if df[c].dtype == object and df[c].map(lambda v: isinstance(v, (dict, list))).any()
              and (c != SHOWN or columns is not None)]
    targets = nested if columns is None else [c for c in nested if c in columns]
    if not targets:
        return df

    parts = []
    for column in df.columns:
        if column not in targets:
            parts.append(df[[column]])
            continue
        # A missing answer contributes no fields — the rows path leaves the key out, and a
        # stray column of None named after the question would be a variable nobody asked.
        flats = [{} if _is_missing(v) else _flatten_answer(v, column) for v in df[column]]
        names = list(dict.fromkeys(k for flat in flats for k in flat))
        # Every field the codebook names for the question, in its order, answered or not (pakete-2811-29).
        own = _codebook_leaves(codebook or []).get(column)
        if own:
            names = list(_in_codebook_order(dict.fromkeys(names), own, column))
        # From the dicts, so pandas infers the types exactly as it does for frame()'s own rows.
        spread = pd.DataFrame(flats, columns=names, index=df.index)
        # The codebook used to reach the cells only when it happened to be applied after
        # unnesting; this way a cell gets what a question of its own gets, reversed copy
        # from the raw answer first.
        if codebook:
            spread = _apply_codebook(spread, codebook)
        parts.append(spread)

    out = pd.concat(parts, axis=1)
    out.attrs = dict(df.attrs)
    if options:
        lists = [c for c in out.columns
                 if out[c].dtype == object and not str(c).startswith("__") and _holds_options(list(out[c]))]
        if lists:
            out = _spread_options(out, names=lists, codebook=codebook)
    return out


def _flatten_answer(value: Any, prefix: str) -> dict:
    # An image marking is one answer with its own column rule, not a tree of fields: the
    # export writes one column per marking type, and so does this.
    if _is_image_marking(value):
        return _image_marking_columns(value, prefix)
    # So is an AI interview: the export's columns, not one per message (see conversations()).
    if _is_interview_answer(value):
        return _interview_columns(value, prefix)
    # And a File Upload answer: the question's own column and .name/.type/.size, as the export (pakete-2811-03).
    if _is_file_answer(value):
        return _file_columns(value, prefix)

    if not isinstance(value, (dict, list)) or not value:
        return {prefix: value}

    # A list of scalars is a single answer (checkbox, ranking, tagbox).
    if isinstance(value, list) and not isinstance(value[0], (dict, list)):
        return {prefix: value}

    pairs = value.items() if isinstance(value, dict) else enumerate(value)

    # Every key, those starting with "__" included: this is the raw answer, and a field the
    # platform stored inside it is data, not noise. They used to be dropped here - and only
    # here, so the R package and this one disagreed about what an answer holds.
    flat: dict = {}
    for key, child in pairs:
        # An empty row or entry holds no answer and gets no field, as in the R package: survey-core keeps the
        # empty entries of a dynamic panel in the answer, and from SurveyJS 3.2.4 the empty rows of a dynamic
        # matrix too, so an untouched one arrives as [{}, {}]. They used to become fields `q.0`, `q.1` holding {}.
        if isinstance(child, (dict, list)) and not child:
            continue
        flat.update(_flatten_answer(child, f"{prefix}.{key}"))

    return flat


def _codebook_leaves(codebook: list[dict]) -> dict[str, list[str]]:
    """The fields the codebook names for each nested question (its `parent`), in the codebook's order."""
    leaves: dict[str, list[str]] = {}
    for variable in codebook or []:
        parent, name = variable.get("parent"), variable.get("name")
        if isinstance(parent, str) and isinstance(name, str) and name != parent and name.startswith(parent + "."):
            leaves.setdefault(parent, []).append(name)
    return leaves


def _in_codebook_order(pieces: dict, leaves: list[str], key: str) -> dict:
    """The codebook's fields first, in its order (None where the answer had none), then what else the answer held."""
    ordered = {name: pieces.get(name) for name in leaves}
    for name, value in pieces.items():
        if name not in ordered and not (name == key and value is None):
            ordered[name] = value
    return ordered


def _joined(values: list) -> str:
    """A list as the export file writes it in one cell."""
    return "; ".join("" if v is None else str(v) for v in values)


def _is_file_answer(value: Any) -> bool:
    """A File Upload answer: a list of files, each with a name and its content (the platform's rule)."""
    return isinstance(value, list) and bool(value) and all(
        isinstance(f, dict) and "name" in f and "content" in f for f in value)


def _file_size(file: dict) -> int | None:
    """Bytes of one file: stored with a reference, worked out from a data URL of before."""
    size = file.get("size")
    if isinstance(size, numbers.Number) and not isinstance(size, bool):
        return int(size)
    if isinstance(size, str) and re.fullmatch(r"\s*-?\d+(\.\d+)?\s*", size):
        return int(float(size))
    content = file.get("content")
    if isinstance(content, str) and content.startswith("data:") and "," in content:
        head, body = content.split(",", 1)
        if ";base64" in head:
            return math.floor(len(body.rstrip("=")) * 3 / 4)
    return None


def _readable_size(size: int) -> str:
    # PHP's round(): halves away from zero (Python's round() goes to the even number).
    if size < 1024:
        return f"{size} bytes"
    if size < 1048576:
        return f"{math.floor(size / 1024 + 0.5)} KB"
    mb = math.floor(size / 1048576 * 10 + 0.5) / 10
    return f"{int(mb) if mb.is_integer() else mb} MB"


def _file_columns(value: list, prefix: str) -> dict:
    """The export's columns of a File Upload answer (App\\Support\\FileColumns, ResponseFiles::describe())."""
    def name_of(f):
        return str(f.get("name") or "").strip() or "file"

    def described(f):
        size = _file_size(f)
        parts = [p for p in (str(f.get("type") or "").strip(), None if size is None else _readable_size(size)) if p]
        return name_of(f) + (f" ({', '.join(parts)})" if parts else "")

    sizes = [s for s in (_file_size(f) for f in value) if s is not None]
    return {
        prefix: "; ".join(described(f) for f in value),
        f"{prefix}.name": "; ".join(name_of(f) for f in value),
        f"{prefix}.type": "; ".join(str(f.get("type") or "").strip() for f in value),
        f"{prefix}.size": sum(sizes) if sizes else None,
    }


def _is_option_list(value: Any) -> bool:
    """The options chosen, in order: a non-empty list of single values."""
    return isinstance(value, list) and bool(value) and all(not isinstance(v, (dict, list)) for v in value)


def _holds_options(cells: list) -> bool:
    """A field whose answers are lists of options (or empty) — what `options()` spreads."""
    return any(_is_option_list(c) for c in cells) and all(
        _is_option_list(c) or c is None or c == [] or (not isinstance(c, (dict, list)) and _is_missing(c)) for c in cells)


def _utc(moment) -> "datetime | None":
    """A time as the API writes it (ISO with Z, or 'Y-m-d H:i:s' in UTC) or a datetime, as an aware datetime."""
    if moment is None or moment != moment:   # None or NaT/NaN
        return None
    if isinstance(moment, str):
        try:
            moment = datetime.fromisoformat(moment.replace("Z", "+00:00").replace(" ", "T"))
        except ValueError:
            return None
    if hasattr(moment, "to_pydatetime"):
        moment = moment.to_pydatetime()
    if not isinstance(moment, datetime):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=_timezone.utc)


def _offered_at(windows, began) -> "bool | None":
    """Could a response begun at `began` choose an option offered in `windows`? None when it cannot be told."""
    began = _utc(began)
    if not windows or began is None:
        return None
    for window in windows:
        start, end = _utc(window.get("from")), _utc(window.get("until"))
        if (start is None or start <= began) and (end is None or began < end):
            return True
    return False


def options(data, names: list[str] | None = None, codebook: list[dict] | None = None):
    """One field per option of a question with several answers.

    A multiple-choice answer arrives as the list of options chosen — `["phone", "other"]` —
    because that is how the platform stores it. For a table or a model you usually want a
    field per option, as the platform's export files have them: `devices.phone` is 1 when the
    option was chosen, 0 when the question was answered without it and None when the question
    was not answered — or when the option was added to the questionnaire after the response
    began, or taken out before (`offered` in the codebook's value labels). For a ranking the
    field holds the option's place, 1 being the first.

    The options and their order come from the codebook — SurveyJS' own "None", "Other" and
    "Don't know" included —; an answer the codebook does not list (an option deleted later)
    gets a field of its own after them. Without a codebook the options are the answers that
    occur, in the order they first occur. The new fields stand right after the question's own,
    which stays as it is.

    `data` is what `responses()` returns or a DataFrame from `frame()` (which carries its
    codebook); `names` picks the questions — by default every field whose answers are lists.
    """
    pd = sys.modules.get("pandas")
    frame = pd is not None and isinstance(data, pd.DataFrame)
    if codebook is None and frame:
        codebook = data.attrs.get("sondavi_codebook")
    variables = {v.get("name"): v for v in (codebook or [])}
    # Without a codebook the rows of responses() still say which answer is a ranking (pakete-2811-01).
    types = _types_of(data) or dict((data.attrs.get("sondavi_types") if frame else None) or {})
    offered_by_rows, began_by_rows = ({}, {}) if frame else _offered_of(data)
    if frame:
        fields = list(data.columns)
        cells = {f: list(data[f]) for f in fields}
    else:
        fields = list(dict.fromkeys(k for row in data for k in row))
        cells = {f: [row.get(f) for row in data] for f in fields}
    if names is None:
        # The questions only: what the platform keeps about the visit (meta_…, __…) is no list of options
        # (pakete-2811-46: the URL parameters the page filled in were spread and warned about as a ranking).
        names = [f for f in fields if _holds_options(cells[f]) and not f.startswith(("meta_", "__"))]
    for name in names:
        if name not in cells:
            raise KeyError(f"Not a field of the data: {name!r}")
        if not _holds_options(cells[name]):
            raise ValueError(f"{name!r} holds no list of options.")

    # Said only when nothing at all tells the kinds apart: a codebook's own gaps (the fields of a loop) are no reason.
    unknown = [n for n in names if n not in types] if not variables else []
    if unknown:
        warnings.warn(
            f"Without the codebook, {', '.join(repr(n) for n in unknown[:3])}{' …' if len(unknown) > 3 else ''} "
            "read as ticked options: a ranking's places cannot be told from them. Pass codebook=con.codebook(<id>), "
            "or use the rows responses() returns, which know their question types.", stacklevel=_outside_stacklevel())

    added: dict[str, dict[str, list]] = {}
    for name in names:
        variable = variables.get(name, {})
        known = [_value_key(label.get("value")) for label in variable.get("value_labels") or []]
        seen = [_value_key(v) for c in cells[name] if _is_option_list(c) for v in c]
        choices = known + [o for o in dict.fromkeys(seen) if o is not None and o not in known]
        ranking = (variable.get("surveyjs_type") or types.get(name)) == "ranking"
        # An option that came or went while the survey ran (platform 0.140): None, not 0, for a response begun
        # when it was not there to choose.
        windows = {_value_key(label.get("value")): label["offered"]
                   for label in variable.get("value_labels") or [] if label.get("offered")}
        # Without a codebook, the rows of responses() and waves() still know it (gesamt9-0512-29).
        if not variables:
            windows = offered_by_rows.get(name, {})
        began = cells.get(began_by_rows.get(name, "started_at")) or [None] * len(cells[name])
        columns: dict[str, list] = {}
        for choice in choices:
            column = []
            for row, cell in enumerate(cells[name]):
                if not _is_option_list(cell):
                    column.append(None)
                    continue
                keys = [_value_key(v) for v in cell]
                if ranking:
                    column.append(keys.index(choice) + 1 if choice in keys else None)
                elif choice in keys:
                    column.append(1)
                else:
                    column.append(None if _offered_at(windows.get(choice), began[row]) is False else 0)
            columns[f"{name}.{choice}"] = column
        added[name] = columns

    new_fields = {f for columns in added.values() for f in columns}
    if frame:
        out = data.drop(columns=[c for c in data.columns if c in new_fields])
        for name, columns in added.items():
            at = list(out.columns).index(name) + 1
            for offset, (field, column) in enumerate(columns.items()):
                out.insert(at + offset, field, pd.array(column, dtype="Int64"))
        out.attrs = dict(data.attrs)
        return out

    out = Rows()
    out.types = types
    out.offered, out.began = offered_by_rows, began_by_rows
    for i, row in enumerate(data):
        new_row: dict = {}
        for key, value in row.items():
            if key in new_fields:
                continue
            new_row[key] = value
            for field, column in added.get(key, {}).items():
                new_row[field] = column[i]
        # A question this row did not answer at all has no key; its option fields are empty.
        for name, columns in added.items():
            if name not in row:
                for field, column in columns.items():
                    new_row[field] = column[i]
        out.append(new_row)
    return out


# unnest() has a parameter of the same name.
_spread_options = options


# ── Applying the codebook ────────────────────────────────────────────────────────────────

def _apply_codebook(df, codebook: list[dict]):
    """The point of shipping a codebook: real Categoricals, right types. On the top level in
    frame() and on the new columns in unnest(), so a matrix cell is treated like a question
    of its own."""
    import pandas as pd

    # The reversed copies first, from the answers as given: once a column is a Categorical its
    # values are labels, and "Agree" has no arithmetic.
    df = _add_reversed_copies(df, codebook)

    for var in codebook:
        name = var.get("name")
        if name not in df.columns:
            continue
        column = df[name]
        # Nested answers are left alone, as in the R package. A multiple-choice answer is a
        # list; matched against the labels as text it used to become an empty Categorical.
        if column.dtype == object and column.map(lambda v: isinstance(v, (dict, list))).any():
            continue
        labels = var.get("value_labels") or []
        if labels:
            df[name] = _labelled(column, labels, name)
        elif var.get("type") == "numeric":
            df[name] = _numbers(column, name)
    return df


def _labelled(column, labels: list[dict], name: str):
    """A Categorical that keeps every answer.

    Matching against the value labels alone turned a value without one — an answer to an
    option deleted after people had chosen it, a "don't know" coded 99 and added later
    without a label — into NaN, and NaN reads as "not answered". Such a value becomes a
    category of its own, named by the value, after the labelled ones; the analyst hears
    about it once per column.
    """
    import pandas as pd

    mapping: dict[str, str] = {}
    for label in labels:
        # Two options with the same value: the first names it, as the platform lets the first
        # question define a shared variable.
        mapping.setdefault(_value_key(label.get("value")), label.get("text"))

    keys = [_value_key(v) for v in column]
    # An empty string is no answer, not an unknown one.
    keys = [None if k == "" and "" not in mapping else k for k in keys]
    unknown = list(dict.fromkeys(k for k in keys if k is not None and k not in mapping))
    if unknown:
        warnings.warn(
            f"`{name}` holds {'a value' if len(unknown) == 1 else 'values'} the codebook has no "
            f"label for: {_quoted(unknown)}. "
            f"{'It is kept as a category of its own' if len(unknown) == 1 else 'They are kept as categories of their own'}, "
            f"named by the value, rather than turned into NaN — usually an option deleted after "
            f"people had chosen it, or a code added without a label.",
            stacklevel=4,
        )

    texts = [None if k is None else mapping.get(k, k) for k in keys]
    categories = list(dict.fromkeys(list(mapping.values()) + unknown))
    return pd.Categorical(texts, categories=categories)


def _numbers(column, name: str):
    """A numeric variable as numbers. What is no number ("dk" in a rating, stray text) cannot
    stay in a numeric column, but it must not vanish into NaN unannounced either."""
    import pandas as pd

    out = pd.to_numeric(column, errors="coerce")
    lost = list(dict.fromkeys(str(v) for v, n in zip(column, out)
                              if pd.isna(n) and not _is_missing(v) and str(v) != ""))
    if lost:
        warnings.warn(
            f"`{name}` is numeric in the codebook but holds answers that are no numbers: "
            f"{_quoted(lost)}. They are NaN here; responses() gives the answers as stored.",
            stacklevel=4,
        )
    return out


def _quoted(values: list, at_most: int = 10) -> str:
    shown = ", ".join(f'"{v}"' for v in values[:at_most])
    return shown + (f" and {len(values) - at_most} more" if len(values) > at_most else "")


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    # pandas' own markers, without importing pandas for the comparison.
    return type(value).__name__ in ("NAType", "NaTType")


def _value_key(value: Any) -> str | None:
    """What an answer is compared with the value labels by, written the way the codebook
    writes values.

    Matched as `str()`, a yes/no answer was "True" against the codebook's "true", and a
    numeric code in a column with one missing answer was "4.0" (pandas makes such a
    column float) against "4" — either way every answer of the column became NaN.
    """
    if _is_missing(value):
        return None
    if isinstance(value, bool) or type(value).__name__ == "bool_":
        return "true" if value else "false"
    if isinstance(value, numbers.Real):
        number = float(value)
        if number.is_integer() and abs(number) < 1e15:
            return str(int(number))
        return repr(number)
    return str(value)


# ── Reverse-scored items ─────────────────────────────────────────────────────────────────
#
# The platform stores an answer as it was given and mirrors it only when the data are read
# (its SPECS §75): the reversed copy `<name>_r` = (smallest + largest scale value) − answer.
# Its data files carry that column; the API does not, and names the range instead
# (`reverse_scored: {min, max}` on the variable), so the copy is built here. Name, arithmetic
# and what counts as a number follow the platform, so `b5.worry_r` means the same thing in an
# exported file and in data read through the API.

# What PHP's is_numeric() accepts, which is what the platform mirrors: " 4" is a number,
# "0x1A", "inf" and "1_000" are not (float() would take the last two).
_NUMBER = re.compile(r"^\s*[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?\s*$")


def _reversed_copies(codebook: list[dict]) -> dict[str, dict]:
    """source name → {"name", "sum", "label"} for each copy to make, in codebook order."""
    taken = {v.get("name") for v in codebook}
    copies: dict[str, dict] = {}
    for var in codebook:
        scale = var.get("reverse_scored") or {}
        if scale.get("min") is None or scale.get("max") is None:
            continue
        source = var["name"]
        # `<name>_r`, or `_r2`, `_r3` … when another variable already has that name.
        name, n = f"{source}_r", 2
        while name in taken:
            name, n = f"{source}_r{n}", n + 1
        taken.add(name)
        copies[source] = {"name": name, "sum": scale["min"] + scale["max"], "label": var.get("label")}
    return copies


def _reversed(value: Any, total: float) -> float | int | None:
    """(min + max) − answer for an answer that is a number; None for "dk", an empty answer,
    yes/no and anything else off the scale."""
    if isinstance(value, bool) or type(value).__name__ == "bool_" or _is_missing(value):
        return None
    if isinstance(value, numbers.Real):
        result = total - value
    elif isinstance(value, str) and _NUMBER.match(value):
        result = total - float(value)
    else:
        return None
    # 6.0 → 6, as the platform writes it: whole numbers stay whole.
    return int(result) if float(result).is_integer() else result


def _add_reversed_copies(df, codebook: list[dict]):
    """Each copy right after the column it mirrors, as the export file has it. A numeric
    column, whatever the source becomes afterwards: it is for computing a scale score with."""
    import pandas as pd

    for source, copy in _reversed_copies(codebook).items():
        if source not in df.columns or copy["name"] in df.columns:
            continue
        if df[source].map(lambda v: isinstance(v, (dict, list))).any():
            continue   # a nested answer has no single value to mirror
        values = [_reversed(v, copy["sum"]) for v in df[source]]
        df.insert(df.columns.get_loc(source) + 1, copy["name"],
                  pd.to_numeric(pd.Series(values, index=df.index, dtype=object), errors="coerce"))
    return df


# ── Scales ───────────────────────────────────────────────────────────────────────────────

def items(data, names: list[str], codebook: list[dict] | None = None, reverse: bool = True):
    """The items of a scale as numbers, reverse-scored ones reversed.

    A scale is computed from numbers, but `frame()` hands a choice item out as a
    Categorical with its labels — what a table or a plot needs. Its category codes are
    positions, not answers: on a 1–5 scale with "Don't know" as a sixth option, "Don't
    know" is 6. This takes the numbers from the codebook instead.

    An item the researcher marked "Reverse-scored" in the editor comes reversed —
    (smallest + largest scale value) − answer — under the name of its reversed copy
    (`b5.worry_r`), so you name the items as they are called in the questionnaire and do
    not need to remember which are worded the other way round. `reverse=False` gives
    every item as answered. An answer that is no number ("dk") is None (NaN in a frame).
    An item marked "Reverse-scored" whose scale has no numbers (columns `column1`,
    `column2` …) cannot be mirrored: it is None, with a warning, as its reversed copy is
    empty in the platform's export.

    `data` is what `unnest()` returns: rows (then pass `codebook=con.codebook(42)`) or a
    DataFrame, which carries its codebook. Returns the same kind: rows of numbers, or a
    DataFrame of floats.
    """
    # One name as text, as R takes it (gesamt5-0412-25): "pss" was read letter by letter, KeyError 'p'.
    if isinstance(names, str):
        names = [names]
    pd = sys.modules.get("pandas")
    frame = pd is not None and isinstance(data, pd.DataFrame)
    if codebook is None and frame:
        codebook = data.attrs.get("sondavi_codebook")
    if codebook is None:
        raise ValueError("items() reads the numbers from the codebook: pass codebook=con.codebook(<survey id>).")

    variables = {v.get("name"): v for v in codebook}
    copies = _reversed_copies(codebook)
    # Marked, but no numbers on the scale to mirror against: the platform leaves the reversed
    # copy empty, and its scale score counts the item as unanswered. Counted as answered, the
    # unmirrored answer went into the mean.
    unmirrored = [name for name in names if reverse and name not in copies
                  and isinstance(variables.get(name, {}).get("reverse_scored"), dict)]
    if unmirrored:
        warnings.warn("Marked reverse-scored, but the scale has no numbers to mirror against — counted as "
                      "unanswered: " + ", ".join(repr(n) for n in unmirrored) + ".", stacklevel=2)
    # A matrix named as an item (gesamt5-0412-22): its answer is a row of numbers per response, not one number — the score
    # came out empty for everyone without a word. Its rows are the items.
    fields = set(data.columns) if frame else {k for row in data for k in row}
    for name in names:
        rows_of = [v for v in variables if v and v.startswith(f"{name}.")]
        values = list(data[name]) if frame and name in fields else [row.get(name) for row in data] if name in fields else []
        nested = any(isinstance(v, (dict, list)) for v in values)
        if rows_of and (nested or name not in fields):
            shown = ", ".join(repr(r) for r in rows_of[:3]) + (", ..." if len(rows_of) > 3 else "")
            raise KeyError(f"{name!r} is a question with several rows, not one number per response: name its rows ({shown})"
                           + (" after unnest(data)" if nested else "") + ", or a scale score of the questionnaire with score=.")
    columns: dict[str, list] = {}
    for name in names:
        if frame:
            if name not in data.columns:
                raise KeyError(f"Not a column of the data: {name!r}")
            # Only a Categorical holds labels; in rows and in plain columns the codes are the answers.
            labelled = isinstance(data[name].dtype, pd.CategoricalDtype)
            raw = list(data[name])
        else:
            if name not in variables and not any(name in row for row in data):
                raise KeyError(f"Not a field of the rows: {name!r}")
            labelled = False
            raw = [row.get(name) for row in data]
        values = [_item_number(v, variables.get(name) if labelled else None) for v in raw]
        if reverse and name in copies:
            values = [None if v is None else _whole(copies[name]["sum"] - v) for v in values]
            name = copies[name]["name"]
        elif name in unmirrored:
            values = [None] * len(values)
        columns[name] = values

    if frame:
        return pd.DataFrame(columns, index=data.index, dtype=float)
    return [dict(zip(columns, values)) for values in zip(*columns.values())]


def scale(data, names: list[str] | None = None, codebook: list[dict] | None = None, min_items: int | None = None,
          method: str = "mean", score: str | None = None):
    """The scale score per row: the mean of `items()`, or their sum with `method="sum"`.

    None (NaN in a frame) for a row with fewer than `min_items` numbers — by default every
    item has to be answered, so a score over fewer items never happens unnoticed. Lower it to
    allow gaps, e.g. `min_items=3` for three of four; more than there are items means every
    item. The rule is the platform's own (its scale score in the questionnaire gives the same
    numbers): an item a condition hid from the participant is empty in the data and counts
    as unanswered.

    `score="sdq_emo"` works out a scale score the questionnaire computes itself (Σ in the
    editor): the codebook says which rows it counts — those of its subscales, in a loop those
    of the same copy —, mean or sum, and how many have to be answered (`min_items` lowers that
    on purpose). That is the way to give responses recorded before a score was added or changed
    the score of now; the platform keeps every response's score as it was computed then. It
    needs a platform that describes its scale scores in the codebook (version 0.106 or later).
    """
    pd = sys.modules.get("pandas")
    frame = pd is not None and isinstance(data, pd.DataFrame)
    if codebook is None and frame:
        codebook = data.attrs.get("sondavi_codebook")
    if score is not None:
        rule = _scale_rule(score, codebook)
        names, method = list(rule["items"]), rule["method"]
        if min_items is None:
            min_items = rule["min_items"]
        # A row of the score that no response answered has no column of its own: unanswered, not unknown.
        absent = [n for n in names if (n not in data.columns if frame else not any(n in row for row in data))]
        # But data not unnested have none of them, and the matrix itself is there (pakete-2811-17): every score was NaN.
        fields = list(data.columns) if frame else list(dict.fromkeys(k for row in data for k in row))
        nested = sorted({n.split(".")[0] for n in names} & set(fields))
        if names and len(absent) == len(names) and nested:
            raise KeyError(f"The rows of {', '.join(repr(n) for n in nested)} are not columns of the data yet: "
                           f"use scale(unnest(data), score={score!r}).")
        if frame and absent:
            data = data.assign(**{n: [None] * len(data) for n in absent})
    if isinstance(names, str):
        names = [names]
    if method not in ("mean", "sum"):
        raise ValueError(f"method has to be 'mean' or 'sum', not {method!r}.")
    if names is None:
        raise ValueError("Name the items, or a scale score of the questionnaire with score=.")
    if not names:
        # No item at all (a subscale no row has): no score, as in the questionnaire.
        empty = [None] * len(data)
        return pd.Series(empty, index=data.index, dtype=float) if frame else empty
    need = len(names) if min_items is None else min_items
    if need < 1:
        raise ValueError("min_items has to be at least 1.")
    # More than there are items means every item, as in the platform's scale score.
    need = min(need, len(names))
    table = items(data, names, codebook=codebook)

    def worked_out(values):
        numbers_ = [v for v in values if not _is_missing(v)]
        if len(numbers_) < need:
            return None
        # 4.0 → 4, as the platform writes it.
        return _whole(sum(numbers_) if method == "sum" else sum(numbers_) / len(numbers_))

    if pd is not None and isinstance(table, pd.DataFrame):
        return pd.Series([worked_out(list(r)) for r in table.itertuples(index=False)], index=table.index, dtype=float)
    return [worked_out(list(row.values())) for row in table]


def _scale_rule(score: str, codebook: list[dict] | None) -> dict:
    """How a scale score of the questionnaire is worked out, from the codebook (platform SPECS §66.4)."""
    if codebook is None:
        raise ValueError("No codebook to read the scale score from: pass codebook=con.codebook(<survey id>).")
    variable = next((v for v in codebook if v.get("name") == score), None)
    if variable is None:
        raise KeyError(f"Not a variable of the codebook: {score!r}")
    rule = variable.get("scale_score")
    if not rule:
        raise ValueError(f"{score!r} is no scale score the codebook describes. Platforms before version 0.106 do "
                         "not describe their scale scores; name the items and the method then.")
    if rule.get("method") not in ("mean", "sum"):
        raise ValueError(f"{score!r} is worked out as {rule.get('method')!r}, which this version does not know.")
    return {"items": rule.get("items") or [], "method": rule["method"], "min_items": rule.get("min_items")}


def _item_number(value: Any, variable: dict | None) -> float | int | None:
    """The stored number of one answer. With a variable, `value` is a label and is turned
    back into its value first; a category the codebook has no label for is named by its
    value already. What is no number is None — the same rule as the reversed copies."""
    if _is_missing(value) or isinstance(value, bool) or type(value).__name__ == "bool_":
        return None
    if isinstance(value, numbers.Real):
        return _whole(float(value))
    text = str(value)
    for label in (variable or {}).get("value_labels") or []:
        if label.get("text") == text:
            text = _value_key(label.get("value")) or ""
            break
    return _whole(float(text)) if _NUMBER.match(text) else None


def _whole(number: float) -> float | int:
    # 6.0 → 6, as the platform writes it: whole numbers stay whole.
    return int(number) if float(number).is_integer() else number


# ── Image marking ────────────────────────────────────────────────────────────────────────
#
# The stored answer of an image marking question carries its own image and grid:
#   {"mode": "area", "image": {"src", "width", "height"}, "grid": {"cols", "rows"},
#    "cells": {<category>: [<cell index>, ...]}}
#   {"mode": "point", "image": {...}, "points": [{"x", "y", "category"}, ...]}
# A cell index is row * cols + col, counted from 0 at the top left. The conventions are the
# platform's (App\Support\ImageAnnotation) and must stay identical to it: a heatmap drawn
# from the API has to agree with one drawn from the export file.

_MARKING_COLUMNS = ("response_id", "respondent_id", "completed_at", "question", "category",
                    "row", "col", "x_norm", "y_norm", "x_px", "y_px", "image_src")


def _is_image_marking(value: Any) -> bool:
    return (isinstance(value, dict) and value.get("mode") in ("area", "point")
            and isinstance(value.get("image"), dict))


def _short_number(x: Any) -> str:
    # 0.5 rather than 0.5000 or 5e-01, like the export.
    return f"{round(float(x), 4):.4f}".rstrip("0").rstrip(".") or "0"


def _cell_runs(cells: list, cols: int) -> str:
    out: list[str] = []
    ids = sorted({int(c) for c in cells})
    start = prev = None
    for cell in ids + [None]:
        # A run continues only with the right-hand neighbour in the same row.
        if cell is not None and prev is not None and cell == prev + 1 and cell // cols == prev // cols:
            prev = cell
            continue
        if start is not None:
            row, a, b = start // cols, start % cols, prev % cols
            out.append(f"{row}:{a}" if a == b else f"{row}:{a}-{b}")
        start = prev = cell
    return " ".join(out)


def _image_marking_columns(value: dict, prefix: str) -> dict:
    if value.get("mode") == "point":
        by_category: dict[str, list[str]] = {}
        for p in value.get("points") or []:
            by_category.setdefault(str(p.get("category", "")), []).append(
                f"{_short_number(p.get('x', 0))},{_short_number(p.get('y', 0))}")
        return {f"{prefix}.{cat}": " ".join(pairs) for cat, pairs in by_category.items()}

    cols = max(1, int((value.get("grid") or {}).get("cols") or 1))
    return {f"{prefix}.{cat}": _cell_runs(ids or [], cols) for cat, ids in (value.get("cells") or {}).items()}


# The fields of a markings() row and of a conversations() row, in their order — the columns of an empty table too.
MARKING_FIELDS = ["response_id", "respondent_id", "completed_at", "question", "category", "row", "col",
                  "x_norm", "y_norm", "x_px", "y_px", "image_src"]
CONVERSATION_FIELDS = ["response_id", "respondent_id", "completed_at", "question", "mode", "message", "role",
                       "answer", "text", "input", "at", "state"]


def _as_frame(out: list[dict], fields: list[str], with_respondent: bool):
    """A pandas DataFrame of the rows, with every column also when there is no row (pakete-2811-32: `[]` became a
    DataFrame without columns, and `m[m.question == "map"]` raised AttributeError)."""
    import pandas as pd
    return pd.DataFrame(out, columns=[f for f in fields if with_respondent or f != "respondent_id"])


def markings(rows: list[dict], columns: list[str] | None = None, frame: bool = False):
    """One row per marked cell or pin, for a heatmap.

    Image marking questions arrive as the stored answer: the image it was given on, the
    grid, and the painted cells or the pins. This turns them into the long table a heatmap
    is drawn from — the same rows and fields as `markings.csv` in the platform's
    image-markings export, so a script can switch between the file and the API unchanged.

    Every row carries its position twice: `x_norm`/`y_norm` between 0 and 1 (left to right,
    top to bottom), and `x_px`/`y_px` in pixels of the original image — the mapping,
    already done. For a painted cell that is the cell's centre; `row` and `col` say which
    cell (counted from 0 at the top left) and are None for pins. A cell covers `x_norm`
    from `col / cols` to `(col + 1) / cols`. Nothing is aggregated.

        m = markings(con.responses(42), frame=True)              # a pandas DataFrame
        m[m.question == "map"].groupby(["row", "col"]).size()   # people per cell

    `columns` limits it to some questions; default is every image marking question found.
    `respondent_id` is included when the rows carry it. `frame=True` gives a pandas DataFrame with
    its columns also when nobody marked anything yet; otherwise a list of dicts.
    """
    pd = sys.modules.get("pandas")
    if pd is not None and isinstance(rows, pd.DataFrame):
        rows = rows.to_dict("records")

    found: list[str] = []
    for row in rows:
        for key, value in row.items():
            if key not in found and _is_image_marking(value):
                found.append(key)
    targets = found if columns is None else [c for c in found if c in columns]
    with_respondent = any("respondent_id" in r for r in rows)

    out: list[dict] = []
    for question in targets:
        for row in rows:
            answer = row.get(question)
            if not _is_image_marking(answer):
                continue
            lead = {"response_id": row.get("response_id")}
            if with_respondent:
                lead["respondent_id"] = row.get("respondent_id")
            lead["completed_at"] = row.get("completed_at")
            lead["question"] = question
            for mark in _image_marking_rows(answer):
                out.append({**lead, **mark})

    return _as_frame(out, MARKING_FIELDS, with_respondent) if frame else out


def _image_marking_rows(answer: dict) -> list[dict]:
    image = answer.get("image") or {}
    width = float(image.get("width") or 0)
    height = float(image.get("height") or 0)
    src = str(image.get("src") or "")

    def place(category, row, col, x, y):
        return {"category": category, "row": row, "col": col,
                "x_norm": round(x, 6), "y_norm": round(y, 6),
                "x_px": round(x * width, 2), "y_px": round(y * height, 2), "image_src": src}

    if answer.get("mode") == "point":
        return [place(str(p.get("category", "")), None, None, float(p.get("x", 0)), float(p.get("y", 0)))
                for p in answer.get("points") or []]

    grid = answer.get("grid") or {}
    cols = max(1, int(grid.get("cols") or 1))
    rows = max(1, int(grid.get("rows") or 1))
    marks = []
    for category, ids in (answer.get("cells") or {}).items():
        for cell in ids or []:
            r, c = divmod(int(cell), cols)
            # The centre of the cell — the platform's +0.5 convention.
            marks.append(place(category, r, c, (c + 0.5) / cols, (r + 0.5) / rows))
    return marks


# ── AI interview question ────────────────────────────────────────────────────────────────
#
# The stored answer of an interview question is the whole conversation:
#   {"mode": "free" | "state" | "flow", "status", "turns",
#    "messages": [{"role": "assistant" | "user", "text", "at", "input"?, "state"?}, ...],
#    "questionStatus"?, "statePath"?, "microNarrative"?, "voiceConsent"?, ...}
# unnest() writes the columns the platform's export file and codebook have
# (App\Support\LlmInterviewAnswer); the conversation itself is the long table of
# conversations().

_CONVERSATION_COLUMNS = ("response_id", "respondent_id", "completed_at", "question", "mode",
                         "message", "role", "answer", "text", "input", "at", "state")
_ROLES = {"assistant": "interviewer", "user": "respondent"}


def _is_interview_answer(value: Any) -> bool:
    return isinstance(value, dict) and all(k in value for k in ("mode", "status", "turns", "messages"))


def _interview_columns(value: dict, prefix: str) -> dict:
    out = {f"{prefix}.status": value.get("status"), f"{prefix}.turns": int(value.get("turns") or 0)}
    # Only an interview with a list of questions has these; elsewhere there is no column
    # rather than a 0 of nothing - the export's rule.
    if value.get("mode") == "state":
        statuses = [q.get("status") for q in value.get("questionStatus") or [] if isinstance(q, dict)]
        out[f"{prefix}.answered"] = statuses.count("answered")
        out[f"{prefix}.skipped"] = statuses.count("skipped_anticipated")
    # Only when the interview offers summaries; None when none was chosen.
    narrative = value.get("microNarrative")
    if isinstance(narrative, dict):
        chosen = narrative.get("chosen")
        out[f"{prefix}.summary"] = chosen if isinstance(chosen, str) and chosen.strip() else None
    return out


def conversations(rows, columns: list[str] | None = None, frame: bool = False):
    """One row per message of an AI interview question.

    An interview question arrives as its stored answer: the whole conversation, with
    how it ended and, where the interview offers one, the summary the respondent
    chose. `unnest()` turns that into the export's columns (`<question>.status`,
    `.turns`, `.answered`, `.skipped`, `.summary`); this turns the conversation itself
    into a long table, the shape for coding answers, counting words or measuring how
    long people took:

        c = conversations(con.responses(42), frame=True)          # a pandas DataFrame
        said = c[c.role == "respondent"]
        said.groupby("response_id").text.apply(" ".join)       # everything a person said
        said.groupby("input").size()                            # typed or spoken

    Fields: `response_id`, `respondent_id` (when the rows carry it), `completed_at`,
    `question`, `mode` (free, state or flow), `message` (1, 2, ... in the order of the
    conversation), `role` ("interviewer" or "respondent"), `answer` (the respondent's
    1st, 2nd ... answer; None for the interviewer), `text`, `input` ("text" or "voice",
    for answers), `at` (when it was written, ISO 8601 in UTC) and `state` (the stage of
    a flow interview the interviewer was in; None otherwise).

    `rows` is what `responses()` returns or a DataFrame from `frame()`, before
    `unnest()`. `columns` limits it to some questions; default is every interview
    question found. People who never started the interview contribute no rows. `frame=True` gives a
    pandas DataFrame with its columns also when nobody has started an interview yet; otherwise a list of dicts.
    """
    pd = sys.modules.get("pandas")
    if pd is not None and isinstance(rows, pd.DataFrame):
        rows = rows.to_dict("records")

    found: list[str] = []
    for row in rows:
        for key, value in row.items():
            if key not in found and _is_interview_answer(value):
                found.append(key)
    targets = found if columns is None else [c for c in found if c in columns]
    with_respondent = any("respondent_id" in r for r in rows)

    out: list[dict] = []
    for question in targets:
        for row in rows:
            answer = row.get(question)
            if not _is_interview_answer(answer):
                continue
            lead = {"response_id": row.get("response_id")}
            if with_respondent:
                lead["respondent_id"] = row.get("respondent_id")
            lead["completed_at"] = row.get("completed_at")
            lead["question"] = question
            lead["mode"] = answer.get("mode")
            given = 0
            for number, message in enumerate(answer.get("messages") or [], start=1):
                if not isinstance(message, dict):
                    continue
                role = _ROLES.get(message.get("role"), message.get("role"))
                if role == "respondent":
                    given += 1
                out.append({**lead, "message": number, "role": role,
                            "answer": given if role == "respondent" else None,
                            "text": message.get("text"), "input": message.get("input"),
                            "at": message.get("at"), "state": message.get("state")})

    return _as_frame(out, CONVERSATION_FIELDS, with_respondent) if frame else out
