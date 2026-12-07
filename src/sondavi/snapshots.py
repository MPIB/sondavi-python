"""Citable datasets.

A live query is not a dataset: run the analysis again next month and it may
return more rows, or fewer. A snapshot records the exact set a result was
computed from — the membership, never a copy of the answers, so that retention
and the right to erasure keep working."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import warnings

from .client import Connection, Rows, _moment, _test_only, _with_real_dates

__all__ = ["Snapshot"]


@dataclass
class Snapshot:
    id: str
    survey_id: int
    label: str | None
    recorded_at: str
    digest: str
    recorded_rows: int
    present_rows: int
    missing_rows: int
    complete: bool
    raw: dict[str, Any]
    # Unfinished responses the platform left out when recording (0 for a snapshot read back later): a snapshot holds
    # complete and screened-out responses only, because an unfinished one goes on changing.
    unfinished_left_out: int = 0

    @classmethod
    def _from(cls, body: dict) -> "Snapshot":
        return cls(
            id=body["id"], survey_id=body["survey_id"], label=body.get("label"),
            recorded_at=body["recorded_at"], digest=body["digest"],
            recorded_rows=body["recorded_rows"], present_rows=body["present_rows"],
            missing_rows=body["missing_rows"], complete=body["complete"], raw=body,
        )

    def citation(self) -> str:
        """The line that belongs in the paper."""
        return (f"snapshot {self.id} (survey {self.survey_id}, "
                f"{self.recorded_rows} responses, recorded {self.recorded_at}, "
                f"digest {self.digest[:16]})")


def _snapshot(self: Connection, survey_id: int, label: str | None = None,
              since: str | None = None, include_test: bool = False) -> Snapshot:
    # Only what was given: `"since": null` was refused by the platform with 422 until 10/2026, so a snapshot
    # without a date failed every time (found live, 29.10.2026).
    # `since` as responses() takes it: a datetime with its zone is that moment (pakete-2811-49: it raised a TypeError).
    _test_only(include_test, "a snapshot of the test responses")
    fields = {"label": label, "since": _moment(since)}
    body = self._request("POST", f"surveys/{survey_id}/snapshots",
                         body={**{k: v for k, v in fields.items() if v is not None},
                               "include_test": bool(include_test)})
    snapshot = Snapshot._from(body["data"])
    # Since December 2026 the platform takes finished responses only (complete or screened out) and says how many
    # unfinished ones it left out: an unfinished response in a snapshot changed after it was recorded.
    snapshot.unfinished_left_out = int((body.get("meta") or {}).get("unfinished_left_out") or 0)
    if snapshot.unfinished_left_out:
        warnings.warn(
            f"{snapshot.unfinished_left_out} unfinished response(s) were left out: a snapshot holds complete and "
            f"screened-out responses only.",
            stacklevel=2,
        )
    return snapshot


def _snapshots(self: Connection) -> list[Snapshot]:
    return [Snapshot._from(s) for s in self._request("GET", "snapshots")["data"]]


def _snapshot_responses(self: Connection, snapshot_id: str,
                        parse_dates: bool = True) -> tuple[list[dict], bool]:
    """The rows of a recorded set, and whether it is still complete.

    `False` means the dataset behind a published result has changed — responses deleted
    through retention or an erasure request, or (since December 2026 the platform says it
    here too) an answer changed. That is information, not an error, and it comes with a
    warning naming which.

    Deliberately NOT `meta["matches_recorded"]`: the digest covers the RENDERED
    rows, so a token that reads fewer columns than the snapshot was recorded with
    produces a different one by design. That field is `None` in exactly that case,
    and `bool(None)` would report a deletion that never happened.
    """
    body = self._request("GET", f"snapshots/{snapshot_id}/responses")
    meta = body["meta"]
    snapshot = meta["snapshot"]
    complete = bool(snapshot["complete"])

    rows = Rows(body["data"])
    if parse_dates:
        rows = Rows(_with_real_dates(row, meta.get("timezone")) for row in rows)
    # As responses(): which answer is a ranking, for options() and unnest() (pakete-2811-01).
    rows.types = self._types(snapshot["survey_id"]) if rows and snapshot.get("survey_id") else {}
    # How many of the recorded responses are gone NOW (pakete-2811-18): `Snapshot.missing_rows` is the count when the
    # snapshot was made, and the README's example printed "0 … deleted since" after a deletion.
    rows.missing_rows = int(snapshot.get("missing_rows") or 0)

    # Three different things, which one message used to conflate. Responses can be gone;
    # the answers themselves can have changed; or this token simply reads fewer columns
    # than the snapshot was recorded with, in which case the digests cannot be compared
    # at all and nothing is wrong.
    if not complete and int(snapshot.get("missing_rows") or 0) > 0:
        warnings.warn(
            f"This snapshot is no longer complete: {snapshot['missing_rows']} of "
            f"{snapshot['recorded_rows']} responses have been deleted since it was "
            f"recorded. The dataset behind a result computed from it has changed.",
            stacklevel=2,
        )
    elif not complete or (meta.get("read_as_recorded") and meta.get("matches_recorded") is False):
        # every response is there, but the platform reads them differently from when they were recorded (a narrower
        # token learns it from `complete`, which the platform works out with the recorded columns)
        warnings.warn(
            "Every recorded response is still there, but their contents no longer match "
            "what was recorded. A result computed from this snapshot may no longer "
            "reproduce.",
            stacklevel=2,
        )

    return rows, complete


Connection.snapshot = _snapshot
Connection.snapshots = _snapshots
Connection.snapshot_responses = _snapshot_responses
