"""Central: what was received, what failed, and whether a Node's dossier
and Central agree (Phase 2 backlog E13, closing the reconciliation debts
of E12; ADR-017 points 8 and 9; requirements R28, R43).

Three read-only views. None of them changes a copy Central holds, an
Inbox row or anything else:

- received_results(): the results Central holds for one session;
- failed_result_events(): the received results Central could NOT store,
  each with the reason (they stay in the sync Inbox as evidence);
- reconcile_dossier(): a Node's dossier against Central's copies.

A reconciliation first establishes whose dossier it is: the dossier must
verify, and the key that signed it must be one Central holds for the
Node the dossier names -- the active key or one retired since. Then,
submission by submission:

    matched    Central holds the same sealed content, received from that
               Node, and the grading Central holds is the Node's grading
               of the same number
    missing    the Node sealed it; Central does not hold it
    conflict   Central holds something else under this submission
    only on Central
               Central holds a result of this session that the dossier
               does not contain

A regrade is none of these. Only the grading in force when the result
was sent travels (a regrade is not sent yet), so after a regrade the
Node's grading in force has a higher number than the one Central holds.
That is reported as "regraded on the Node", beside a matched submission.

Central stores nothing of the dossier: the roster and the names in it
are read for the report's candidate numbers and are not kept.
"""

import uuid
from dataclasses import dataclass, field

from linuxlab.exam.dossier_reader import (
    DossierRecords,
    DossierVerification,
    results_rows,
    verify_dossier,
)
from linuxlab.exam.models import ExamReceivedSubmission
from linuxlab.exam.results import EVENT_TYPE
from linuxlab.sync.dossier_keys import known_node_signing_key
from linuxlab.sync.status import failed_inbox_events


def _decimal(amount):
    return format(amount.normalize(), "f")


def _received(row):
    return {
        "submission_public_id": row.submission_public_id,
        "attempt_public_id": row.attempt_public_id,
        "candidate_public_id": row.candidate_public_id,
        "source_node_id": row.source_node_id,
        "event_id": row.event_id,
        "content_hash": row.content_hash,
        "sealed_at": row.sealed_at,
        "sealed_how": row.sealed_how,
        "grading_number": row.grading_number,
        # The first grading of a submission, or a later one.
        "grading_kind": "initial" if row.grading_number == 1 else "regrade",
        "graded_at": row.graded_at,
        "score": _decimal(row.score),
        "max_score": _decimal(row.max_score),
        "received_at": row.received_at,
    }


def _as_uuid(value):
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def received_results(session_public_id):
    """The results Central holds for one session, in the order they were
    sealed: identifiers, hashes, times and scores -- no name, and not the
    sealed content itself."""
    session_public_id = _as_uuid(session_public_id)
    if session_public_id is None:
        return []
    return [
        _received(row)
        for row in ExamReceivedSubmission.objects.filter(
            session_public_id=session_public_id
        ).order_by("sealed_at", "pk")
    ]


def failed_result_events(*, limit=200):
    """The exam results Central received and could not store, the longest
    waiting first, each with the reason. `aggregate_public_id` is the
    submission the event is about."""
    return failed_inbox_events(EVENT_TYPE, limit=limit)


@dataclass(frozen=True)
class Reconciliation:
    session_public_id: uuid.UUID | None
    node_id: uuid.UUID | None
    verification: DossierVerification
    # "active" or "retired" when the key that signed the dossier is one
    # Central holds for the Node the dossier names; None when it is not.
    key_state: str | None
    # False when the dossier does not verify: nothing was compared.
    compared: bool
    # One per sealed submission of the dossier, in roster order.
    rows: list = field(default_factory=list)
    only_on_central: list = field(default_factory=list)
    # Failed Inbox events about the submissions of the dossier.
    failed_events: list = field(default_factory=list)
    received: int = 0

    @property
    def counts(self):
        def having(status):
            return sum(1 for row in self.rows if row["status"] == status)

        return {
            "sealed": len(self.rows),
            "received": self.received,
            "matched": having("matched"),
            "missing": having("missing"),
            "conflicting": having("conflict"),
            "only_on_central": len(self.only_on_central),
            "regraded": sum(1 for row in self.rows if row["regraded_on_node"]),
            "failed_events": len(self.failed_events),
        }

    @property
    def agrees(self):
        """The dossier is the Node's, it verifies, and Central holds
        exactly its sealed submissions with the Node's gradings."""
        return (
            self.compared
            and self.key_state is not None
            and all(row["status"] == "matched" for row in self.rows)
            and not self.only_on_central
        )


def _compare(row, held, node_id, records):
    """One sealed submission of the dossier against Central's copy."""
    submission, in_force = row["submission"], row["grading"]
    line = {
        "candidate_number": row["candidate_number"],
        "candidate_public_id": row["candidate_public_id"],
        "submission_public_id": submission["public_id"],
        "content_hash": submission["content_hash"],
        "node_grading": in_force["number"] if in_force else None,
        "node_score": in_force["score"] if in_force else None,
        "central_grading": None,
        "central_score": None,
        "regraded_on_node": False,
        "reasons": [],
    }
    if held is None:
        return {**line, "status": "missing"}
    line["central_grading"] = held.grading_number
    line["central_score"] = _decimal(held.score)
    reasons = line["reasons"]
    payload = submission["payload"]
    if held.content_hash != submission["content_hash"] or held.sealed != payload:
        reasons.append("Central holds another content hash for this submission")
    if held.source_node_id != node_id:
        reasons.append("Central received this submission from another Node")
    if (
        str(held.attempt_public_id) != payload["attempt_public_id"]
        or str(held.candidate_public_id) != payload["candidate_public_id"]
    ):
        reasons.append("Central holds this submission for another attempt or candidate")
    same_number = next(
        (
            grading
            for grading in records.gradings_by_submission.get(submission["public_id"], [])
            if grading["number"] == held.grading_number
        ),
        None,
    )
    if same_number is None:
        reasons.append(f"Central holds grading {held.grading_number}, which the Node does not have")
    elif (
        same_number["outcome"] != held.grading
        or same_number["graded_at"] != held.graded_at.isoformat()
    ):
        reasons.append(
            f"Central's grading {held.grading_number} differs from the Node's "
            f"grading {held.grading_number}"
        )
    line["regraded_on_node"] = bool(in_force and in_force["number"] > held.grading_number)
    return {**line, "status": "conflict" if reasons else "matched"}


def reconcile_dossier(dossier):
    """Compare an opened dossier with what Central holds for its session
    and return a Reconciliation. Reads only."""
    manifest = dossier.manifest
    session = manifest.get("session")
    session_public_id = _as_uuid(session.get("public_id")) if isinstance(session, dict) else None
    node_id = _as_uuid(manifest.get("node_id"))
    known = known_node_signing_key(node_id, dossier.signature["key_fingerprint"])
    verification = verify_dossier(
        dossier, trusted_public_key=known.public_key if known is not None else None
    )
    base = {
        "session_public_id": session_public_id,
        "node_id": node_id,
        "verification": verification,
        "key_state": known.state if known is not None else None,
    }
    if verification.problems or session_public_id is None or node_id is None:
        return Reconciliation(**base, compared=False)

    records = DossierRecords(dossier)
    held = {
        row.submission_public_id: row
        for row in ExamReceivedSubmission.objects.filter(session_public_id=session_public_id)
    }
    rows = []
    in_dossier = set()
    for row in results_rows(records):
        if row["submission"] is None:
            continue
        submission_public_id = uuid.UUID(row["submission"]["public_id"])
        in_dossier.add(submission_public_id)
        rows.append(_compare(row, held.get(submission_public_id), node_id, records))
    return Reconciliation(
        **base,
        compared=True,
        rows=rows,
        only_on_central=[
            _received(row)
            for submission_public_id, row in sorted(held.items(), key=lambda item: item[1].pk)
            if submission_public_id not in in_dossier
        ],
        failed_events=[
            event
            for event in failed_result_events(limit=10_000)
            if event["aggregate_public_id"] in in_dossier
        ],
        received=len(held),
    )
