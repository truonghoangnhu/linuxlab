"""Reading a session dossier with no database (Phase 2 backlog E13;
ADR-017 point 9; requirement R43).

A dossier is the archive linuxlab.exam.dossier exports on a Node. This
module is everything a reader needs, on any LinuxLab install and years
later: it opens the archive, checks it, and rebuilds one candidate's
paper, answers and score from the files alone. Nothing here reads or
writes a database.

Format 1 -- a ZIP archive holding exactly these members:

    manifest.json      what the dossier is: session, Node, paper, counts,
                       the end of the event log, and the SHA-256 and size
                       of every file below
    signature.json     the Node's Ed25519 signature over the bytes of
                       manifest.json, with the public key and fingerprint
    exam-version.json  the frozen paper
    questions.json     every question version the paper or a regrade
                       names: content, ANSWER KEY, scoring
    roster.json        the candidates (the fields of ADR-018 point 1)
    staff.json         who held which role in the session
    attempts.json      each candidate's variant and times
    submissions.json   the sealed submissions, each with its content hash
    gradings.json      every grading: the first and each regrade
    events.json        the whole ExamEvent log, hash-chained
    results.csv        the result per candidate, readable by anyone
    README.txt         what the dossier is and its limits, in plain words

verify_dossier() checks, in this order: every file against the manifest;
the signature against the manifest; then the records against each other
-- the paper against its hash, the log against its chain and against the
end the manifest states, every variant against its seed, every sealed
submission against its hash, its attempt and its sealing event, every
grading by GRADING AGAIN from the sealed answers and the question
records, the results table against all of it, and the conditions the
manifest states against the ones the log recorded when the session began.

A valid signature says the manifest was signed by the key in
signature.json. Whose key that is, the reader must know from elsewhere:
pass `trusted_public_key`, or compare the fingerprint by hand.
"""

import base64
import binascii
import csv
import hashlib
import io
import json
import zipfile
from dataclasses import dataclass, field

from linuxlab.assessment.archive import (
    archived_choice_ids,
    archived_learner_payload,
    check_archived_question,
    grade_archived_response,
)
from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.exam.attempts import build_variant, variant_signature
from linuxlab.exam.conditions import conditions_problem
from linuxlab.exam.events import verify_event_records
from linuxlab.exam.grading import score_submission
from linuxlab.exam.services import exam_version_content_hash
from linuxlab.exam.submissions import submission_content_hash
from linuxlab.sync.dossier_keys import (
    SIGNATURE_ALGORITHM,
    DossierSignatureError,
    signing_key_fingerprint,
    verify_dossier_signature,
)

DOSSIER_FORMAT_VERSION = 1
DOSSIER_TYPE = "exam-session-dossier"

MANIFEST = "manifest.json"
SIGNATURE = "signature.json"
JSON_FILES = (
    "attempts.json",
    "events.json",
    "exam-version.json",
    "gradings.json",
    "questions.json",
    "roster.json",
    "staff.json",
    "submissions.json",
)
TEXT_FILES = ("README.txt", "results.csv")
DATA_FILES = tuple(sorted(JSON_FILES + TEXT_FILES))

RESULTS_HEADER = (
    "so_bao_danh",
    "ho_ten",
    "nhom",
    "trang_thai",
    "diem",
    "diem_toi_da",
    "lan_cham",
    "cach_nop",
    "thoi_diem_niem_phong",
    "ma_bam_bai_nop",
)

# More than any session produces; an archive claiming more is not read.
_MAX_TOTAL_BYTES = 256 * 1024 * 1024

# The events a session's log takes its conditions from: planned on this
# instance, or installed from an exam package. The software writes exactly
# one of them, once -- package.unlocked after the package's import and
# every refused unlock, so it is found by its action, not by its place.
_ORIGIN_ACTIONS = ("session.created", "package.unlocked")

# What a record that is not what the format says makes the checks raise.
_MALFORMED = (LookupError, TypeError, ValueError, AttributeError, ArithmeticError)


class DossierError(ValueError):
    """The bytes are not a session dossier of a format this version reads."""


def canonical_json(value):
    """The bytes a JSON member of a dossier is written as."""
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8")


@dataclass(frozen=True)
class Dossier:
    """An opened archive: the bytes of every member, and the two files
    that describe it, parsed. Opening checks the shape only -- call
    verify_dossier() before believing anything in it."""

    manifest: dict
    signature: dict
    files: dict = field(repr=False)

    def data(self, name):
        """The parsed content of a JSON member."""
        return json.loads(self.files[name].decode("utf-8"))


def _parse(name, content):
    try:
        return json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise DossierError(f"{name} is not JSON") from None


def _check_manifest_shape(manifest):
    if (
        not isinstance(manifest, dict)
        or manifest.get("type") != DOSSIER_TYPE
        or type(manifest.get("format_version")) is not int
    ):
        raise DossierError(f"{MANIFEST} is not the manifest of a session dossier")
    if manifest["format_version"] != DOSSIER_FORMAT_VERSION:
        raise DossierError(
            f"dossier format {manifest['format_version']} is not read by this version "
            f"(it reads format {DOSSIER_FORMAT_VERSION})"
        )
    listed = manifest.get("files")
    if not isinstance(listed, list) or not all(
        isinstance(entry, dict)
        and set(entry) == {"name", "sha256", "bytes"}
        and isinstance(entry["name"], str)
        and isinstance(entry["sha256"], str)
        and type(entry["bytes"]) is int
        for entry in listed
    ):
        raise DossierError(f"{MANIFEST} does not list its files as the format says")
    if sorted(entry["name"] for entry in listed) != list(DATA_FILES):
        raise DossierError(f"{MANIFEST} does not list exactly the files of the format")


def read_dossier(archive_bytes):
    """Open a dossier. DossierError unless the bytes are a ZIP archive
    holding exactly the members of the format, each JSON member parsing,
    under a manifest of a format this version reads."""
    if not isinstance(archive_bytes, bytes):
        raise DossierError("a dossier is read from bytes")
    try:
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as bundle:
            infos = bundle.infolist()
            names = [info.filename for info in infos]
            if len(names) != len(set(names)):
                raise DossierError("a file is in the archive more than once")
            expected = {MANIFEST, SIGNATURE, *DATA_FILES}
            for name in sorted(expected - set(names)):
                raise DossierError(f"{name} is missing from the archive")
            for name in sorted(set(names) - expected):
                raise DossierError(f"{name} is not a file of a session dossier")
            if sum(info.file_size for info in infos) > _MAX_TOTAL_BYTES:
                raise DossierError("the archive is too large to be a session dossier")
            files = {name: bundle.read(name) for name in names}
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, RuntimeError, EOFError):
        raise DossierError("the file is not a readable ZIP archive") from None
    manifest = _parse(MANIFEST, files[MANIFEST])
    _check_manifest_shape(manifest)
    signature = _parse(SIGNATURE, files[SIGNATURE])
    if (
        not isinstance(signature, dict)
        or set(signature) != {"algorithm", "key_fingerprint", "public_key", "signature"}
        or not all(isinstance(value, str) for value in signature.values())
    ):
        raise DossierError(f"{SIGNATURE} is not a dossier signature")
    for name in JSON_FILES:
        _parse(name, files[name])
    return Dossier(manifest=manifest, signature=signature, files=files)


# --- the records, indexed --------------------------------------------------------------------


class DossierRecords:
    """The JSON members of a dossier, parsed once and looked up by the
    identifiers that tie them together. Building it reads nothing but
    the dossier; a member of the wrong shape raises one of _MALFORMED."""

    def __init__(self, dossier):
        self.manifest = dossier.manifest
        self.session_public_id = dossier.manifest["session"]["public_id"]
        self.exam_version = dossier.data("exam-version.json")
        self.questions = dossier.data("questions.json")
        self.roster = dossier.data("roster.json")
        self.staff = dossier.data("staff.json")
        self.attempts = dossier.data("attempts.json")
        self.submissions = dossier.data("submissions.json")
        self.gradings = dossier.data("gradings.json")
        self.events = dossier.data("events.json")
        for name in ("questions", "roster", "staff", "attempts", "submissions", "gradings", "events"):
            if not isinstance(getattr(self, name), list):
                raise TypeError(f"{name} is not a list")
        self.registry = build_default_question_registry()
        self.question_by_version = {
            (record["question_public_id"], record["version"]): record for record in self.questions
        }
        self.candidate_by_id = {candidate["public_id"]: candidate for candidate in self.roster}
        self.attempt_by_candidate = {
            attempt["candidate_public_id"]: attempt for attempt in self.attempts
        }
        self.attempt_by_id = {attempt["public_id"]: attempt for attempt in self.attempts}
        self.submission_by_attempt = {
            submission["attempt_public_id"]: submission for submission in self.submissions
        }
        self.gradings_by_submission = {}
        for grading in self.gradings:
            self.gradings_by_submission.setdefault(grading["submission_public_id"], []).append(
                grading
            )
        for gradings in self.gradings_by_submission.values():
            gradings.sort(key=lambda grading: grading["number"])

    def label(self, candidate_public_id):
        """How a problem names a candidate: by number when on the roster."""
        candidate = self.candidate_by_id.get(candidate_public_id)
        return candidate["candidate_number"] if candidate else str(candidate_public_id)

    def grade(self, question, version, response):
        return grade_archived_response(
            self.question_by_version[(question, version)], response, self.registry
        )

    def recompute(self, submission, grading):
        """Grade the sealed answers again, by the question records of the
        dossier and the corrections the grading names."""
        return score_submission(
            submission["payload"], grading["outcome"]["corrections"], grade=self.grade
        )

    def in_force(self, submission):
        gradings = self.gradings_by_submission.get(submission["public_id"])
        return gradings[-1] if gradings else None


def results_rows(records):
    """The result per candidate of the roster, in roster order: what
    results.csv holds and what a reconciliation compares."""
    rows = []
    for candidate in sorted(records.roster, key=lambda candidate: candidate["candidate_number"]):
        attempt = records.attempt_by_candidate.get(candidate["public_id"])
        submission = records.submission_by_attempt.get(attempt["public_id"]) if attempt else None
        grading = records.in_force(submission) if submission else None
        rows.append(
            {
                "candidate_public_id": candidate["public_id"],
                "candidate_number": candidate["candidate_number"],
                "display_name": candidate["display_name"],
                "group_label": candidate["group_label"],
                "submission": submission,
                "grading": grading,
            }
        )
    return rows


def results_table(records):
    """The bytes of results.csv for these records: UTF-8 with a byte
    order mark, so a spreadsheet shows Vietnamese names correctly."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(RESULTS_HEADER)
    for row in results_rows(records):
        submission, grading = row["submission"], row["grading"]
        writer.writerow(
            [
                row["candidate_number"],
                row["display_name"],
                row["group_label"],
                "da_nop" if submission else "khong_co_bai",
                grading["score"] if grading else "",
                grading["max_score"] if grading else "",
                grading["number"] if grading else "",
                submission["sealed_how"] if submission else "",
                submission["sealed_at"] if submission else "",
                submission["content_hash"] if submission else "",
            ]
        )
    return out.getvalue().encode("utf-8-sig")


def counts(records):
    return {
        "candidates": len(records.roster),
        "attempts": len(records.attempts),
        "submissions": len(records.submissions),
        "gradings": len(records.gradings),
        "events": len(records.events),
        "questions": len(records.questions),
        "staff": len(records.staff),
    }


def _origin_events(events):
    """The events of a log, as records, that say how the session began."""
    return [event for event in events if event["action"] in _ORIGIN_ACTIONS]


def conditions_never_recorded(events):
    """Whether the log shows one beginning of the session, and that event
    holds neither its purpose nor its protection level: what a dossier
    states about them is then only what the Node stored when it exported.
    The exporter asks this for README.txt. Any other flaw of the log is
    not this, and is for verify_dossier() to find."""
    origins = _origin_events(events)
    return (
        len(origins) == 1
        and isinstance(origins[0]["details"], dict)
        and not {"purpose", "protection_level"} & set(origins[0]["details"])
    )


# --- verifying -------------------------------------------------------------------------------


@dataclass(frozen=True)
class DossierVerification:
    # Everything found wrong, as text; empty when nothing was.
    problems: tuple
    # The fingerprint of the key signature.json holds.
    key_fingerprint: str
    # The signature is that key's signature of the manifest.
    signature_valid: bool
    # That key is the `trusted_public_key` the caller gave; None when the
    # caller gave none.
    trusted: bool | None
    # What the dossier cannot show although nothing in it is wrong, as text.
    notes: tuple = ()

    @property
    def intact(self):
        return not self.problems


def _check_files(dossier, problems):
    for entry in dossier.manifest["files"]:
        content = dossier.files[entry["name"]]
        if hashlib.sha256(content).hexdigest() != entry["sha256"] or len(content) != entry["bytes"]:
            problems.append(f"{entry['name']}: does not match the hash in the manifest")


def _check_signature(dossier, trusted_public_key, problems):
    """Returns (signature_valid, trusted)."""
    signature = dossier.signature
    try:
        public_key = base64.b64decode(signature["public_key"], validate=True)
        signed = base64.b64decode(signature["signature"], validate=True)
    except (binascii.Error, ValueError):
        public_key = signed = b""
    valid = True
    if signature["algorithm"] != SIGNATURE_ALGORITHM:
        problems.append(f"{SIGNATURE}: the algorithm is not {SIGNATURE_ALGORITHM}")
        valid = False
    elif signing_key_fingerprint(public_key) != signature["key_fingerprint"]:
        problems.append(f"{SIGNATURE}: the fingerprint is not that of the key")
        valid = False
    else:
        try:
            verify_dossier_signature(dossier.files[MANIFEST], signed, public_key)
        except DossierSignatureError:
            problems.append(f"{SIGNATURE}: the signature does not match the manifest")
            valid = False
    if trusted_public_key is None:
        return valid, None
    trusted = valid and public_key == trusted_public_key
    if not trusted and valid:
        problems.append(f"{SIGNATURE}: the dossier is not signed by the trusted key")
    return valid, trusted


def _check_paper(records, problems):
    paper = records.exam_version
    if exam_version_content_hash(paper["payload"]) != paper["content_hash"]:
        problems.append("exam-version.json: the content does not match the content hash")
    stated = records.manifest["exam"]
    if (
        paper["content_hash"] != stated["content_hash"]
        or paper["payload"]["exam_public_id"] != stated["exam_public_id"]
        or paper["payload"]["version"] != stated["version"]
    ):
        problems.append("exam-version.json: is not the paper the manifest names")


def _check_questions(records, problems):
    if len(records.question_by_version) != len(records.questions):
        problems.append("questions.json: a question version is recorded more than once")
    for record in records.questions:
        try:
            check_archived_question(record, records.registry)
        except _MALFORMED:
            problems.append("questions.json: a record is not a published question version")
    for section in records.exam_version["payload"]["sections"]:
        for item in section["items"]:
            if (item["question_public_id"], item["question_version"]) not in records.question_by_version:
                problems.append(
                    f"questions.json: question {item['question_public_id']} "
                    f"v{item['question_version']} of the paper is missing"
                )


def _check_events(records, problems):
    for found in verify_event_records(records.session_public_id, records.events):
        problems.append(f"events.json: event {found['sequence']}: {found['problem']}")
    last = records.events[-1] if records.events else None
    stated = records.manifest["last_event"]
    if (
        last is None
        or last["sequence"] != stated["sequence"]
        or last["event_hash"] != stated["event_hash"]
    ):
        problems.append("events.json: the log does not end where the manifest says")


def _check_attempts(records, problems):
    paper = records.exam_version["payload"]
    choice_ids = {
        item["question_public_id"]: archived_choice_ids(
            records.question_by_version[(item["question_public_id"], item["question_version"])],
            records.registry,
        )
        for section in paper["sections"]
        for item in section["items"]
    }
    if len(records.attempt_by_candidate) != len(records.attempts):
        problems.append("attempts.json: a candidate has more than one attempt")
    for attempt in records.attempts:
        where = f"attempts.json: candidate {records.label(attempt['candidate_public_id'])}"
        if attempt["candidate_public_id"] not in records.candidate_by_id:
            problems.append(f"{where}: is not on the roster")
        variant = attempt["variant"]
        if variant != build_variant(paper, variant["seed"], choice_ids):
            problems.append(f"{where}: the variant does not rebuild from its seed")
        if attempt["variant_signature"] != variant_signature(variant):
            problems.append(f"{where}: the variant signature does not match the variant")


def _check_submissions(records, problems):
    sealed_events = {
        (event["target_public_id"], event["details"].get("content_hash"))
        for event in records.events
        if event["action"] == "submission.sealed"
    }
    if len(records.submission_by_attempt) != len(records.submissions):
        problems.append("submissions.json: an attempt has more than one submission")
    for submission in records.submissions:
        payload = submission["payload"]
        attempt = records.attempt_by_id.get(submission["attempt_public_id"])
        where = f"submissions.json: candidate {records.label(payload['candidate_public_id'])}"
        if submission_content_hash(payload) != submission["content_hash"]:
            problems.append(f"{where}: the content does not match the content hash")
        if attempt is None:
            problems.append(f"{where}: its attempt is not in the dossier")
        else:
            if (
                payload["attempt_public_id"] != attempt["public_id"]
                or payload["candidate_public_id"] != attempt["candidate_public_id"]
                or payload["session_public_id"] != records.session_public_id
            ):
                problems.append(f"{where}: it names another attempt, candidate or session")
            if payload["variant"] != attempt["variant"]:
                problems.append(f"{where}: the variant is not the one of the attempt")
        if (
            payload["sealed_at"] != submission["sealed_at"]
            or payload["sealed_how"] != submission["sealed_how"]
        ):
            problems.append(f"{where}: the sealing time or manner differs from the sealed content")
        if (submission["public_id"], submission["content_hash"]) not in sealed_events:
            problems.append(f"{where}: no sealing event with this content hash in the log")


def _check_gradings(records, problems):
    graded_events = {
        (event["target_public_id"], event["details"].get("number"))
        for event in records.events
        if event["action"] == "submission.graded"
    }
    submission_ids = {submission["public_id"] for submission in records.submissions}
    for submission_public_id in records.gradings_by_submission:
        if submission_public_id not in submission_ids:
            problems.append(
                f"gradings.json: a grading of submission {submission_public_id}, "
                "which is not in the dossier"
            )
    for submission in records.submissions:
        label = records.label(submission["payload"]["candidate_public_id"])
        gradings = records.gradings_by_submission.get(submission["public_id"], [])
        if not gradings:
            problems.append(f"gradings.json: candidate {label}: has no grading")
        if [grading["number"] for grading in gradings] != list(range(1, len(gradings) + 1)):
            problems.append(f"gradings.json: candidate {label}: the gradings are not numbered 1, 2, ...")
        for grading in gradings:
            where = f"gradings.json: candidate {label}, grading {grading['number']}"
            try:
                recomputed = records.recompute(submission, grading)
            except _MALFORMED:
                recomputed = None
            if (
                recomputed != grading["outcome"]
                or grading["score"] != grading["outcome"]["score"]
                or grading["max_score"] != grading["outcome"]["max_score"]
            ):
                problems.append(f"{where}: the recomputed outcome differs")
            if (submission["public_id"], grading["number"]) not in graded_events:
                problems.append(f"{where}: no grading event with this number in the log")


def _check_people(records, problems):
    for candidate in records.roster:
        if set(candidate) != {
            "public_id",
            "candidate_number",
            "display_name",
            "group_label",
            "external_ref",
        }:
            problems.append("roster.json: an entry holds other fields than the format allows")
    if len(records.candidate_by_id) != len(records.roster):
        problems.append("roster.json: a candidate is listed more than once")
    for member in records.staff:
        if set(member) != {"account_public_id", "display_name", "roles"}:
            problems.append("staff.json: an entry holds other fields than the format allows")


def _check_results(dossier, records, problems):
    if results_table(records) != dossier.files["results.csv"]:
        problems.append("results.csv: does not match the records")


def _check_manifest_facts(records, problems):
    manifest = records.manifest
    if counts(records) != manifest["counts"]:
        problems.append(f"{MANIFEST}: the counts do not match the records")
    checks = manifest["checks_at_export"]
    if checks["event_chain"] or checks["submissions"]:
        problems.append(f"{MANIFEST}: the Node found problems when it exported")


def _check_stated_conditions(conditions, problems):
    """ADR-020 points 4 and 5: the dossier states the purpose and the
    protection level, and they are a pair a session is run under. Returns
    whether they are."""
    if not isinstance(conditions, dict) or set(conditions) != {"purpose", "protection_level"}:
        problems.append(f"{MANIFEST}: the conditions of the session are not stated as the format says")
        return False
    refused = conditions_problem(conditions["purpose"], conditions["protection_level"])
    if refused is not None:
        problems.append(
            f"{MANIFEST}: the conditions of the session are not ones a session is run "
            f"under: {refused}"
        )
        return False
    return True


def _check_conditions(records, problems, notes):
    """The conditions the manifest states, by the rule every session is
    held to, and against what the log recorded when the session began.

    An event from before conditions were recorded (migration 0013) holds
    neither of the two. That is no contradiction, and no evidence either:
    it is noted. The format cannot tell such an event from a later one
    that should hold them and does not. One of the two without the other,
    or a value that is not what the manifest states, is a problem."""
    stated = records.manifest["conditions"]
    accepted = _check_stated_conditions(stated, problems)
    origins = _origin_events(records.events)
    if not origins:
        problems.append(
            "events.json: no session.created or package.unlocked event: "
            "the log does not show under which conditions the session began"
        )
        return
    if len(origins) > 1:
        sequences = ", ".join(str(event["sequence"]) for event in origins)
        problems.append(
            f"events.json: events {sequences} each say how the session began: "
            "the log does not show under which conditions it did"
        )
        return
    (origin,) = origins
    where = f"events.json: event {origin['sequence']} ({origin['action']})"
    details = origin["details"]
    if not isinstance(details, dict):
        problems.append(f"{where}: its details are not what the format says")
        return
    missing = [name for name in ("purpose", "protection_level") if name not in details]
    if len(missing) == 1:
        problems.append(f"{where} records no {missing[0]}, only the other condition of the session")
    elif not accepted:
        # Said above: there is no accepted pair to hold the log against.
        return
    elif missing:
        notes.append(
            f"{where} records neither the purpose nor the protection level of the session: "
            "the conditions in the manifest are what the Node stored when it exported, "
            "not evidence of what was recorded when the session began"
        )
    elif any(details[name] != stated[name] for name in stated):
        problems.append(
            f"{where} records purpose {details['purpose']!r} and protection level "
            f"{details['protection_level']!r}, but the manifest states purpose "
            f"{stated['purpose']!r} and protection level {stated['protection_level']!r}"
        )


def verify_dossier(dossier, *, trusted_public_key=None):
    """Check an opened dossier and return a DossierVerification. Never
    raises for what is wrong INSIDE the dossier: that is a problem in the
    list. `trusted_public_key` is the 32 raw bytes of the Ed25519 key the
    caller knows to be the Node's."""
    problems = []
    notes = []
    _check_files(dossier, problems)
    signature_valid, trusted = _check_signature(dossier, trusted_public_key, problems)
    try:
        records = DossierRecords(dossier)
    except _MALFORMED:
        records = None
        problems.append("the records are not what the format says: they could not be checked")
    if records is not None:
        for name, check in (
            ("exam-version.json", lambda: _check_paper(records, problems)),
            ("questions.json", lambda: _check_questions(records, problems)),
            ("roster.json", lambda: _check_people(records, problems)),
            ("events.json", lambda: _check_events(records, problems)),
            ("attempts.json", lambda: _check_attempts(records, problems)),
            ("submissions.json", lambda: _check_submissions(records, problems)),
            ("gradings.json", lambda: _check_gradings(records, problems)),
            ("results.csv", lambda: _check_results(dossier, records, problems)),
            (MANIFEST, lambda: _check_manifest_facts(records, problems)),
            (MANIFEST, lambda: _check_conditions(records, problems, notes)),
        ):
            try:
                check()
            except _MALFORMED:
                problems.append(f"{name}: not what the format says: it could not be checked")
    return DossierVerification(
        problems=tuple(problems),
        key_fingerprint=signing_key_fingerprint(
            _decoded(dossier.signature["public_key"])
        ),
        signature_valid=signature_valid,
        trusted=trusted,
        notes=tuple(notes),
    )


def _decoded(text):
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return b""


# --- rebuilding one candidate ----------------------------------------------------------------


def _paper(records, variant, answers, outcome):
    """The candidate's paper as it was shown -- questions and choices in
    the order of the variant, with the learner's view of each question --
    and beside each question the answer given and how it was graded."""
    graded = {item["question_public_id"]: item for item in (outcome or {}).get("items", [])}
    number = 0
    sections = []
    for section in variant["sections"]:
        questions = []
        for item in section["items"]:
            number += 1
            question = item["question_public_id"]
            shown = archived_learner_payload(
                records.question_by_version[(question, item["question_version"])],
                records.registry,
            )
            options = {option["id"]: option for option in shown.get("options", [])}
            result = graded.get(question, {})
            questions.append(
                {
                    "number": number,
                    "question_public_id": question,
                    "question_version": item["question_version"],
                    "points": item["points"],
                    "prompt": shown["prompt"],
                    "choices": [options[choice_id] for choice_id in item["choice_order"]],
                    "answer": answers.get(question),
                    "correct": result.get("correct"),
                    "earned": result.get("earned"),
                }
            )
        sections.append({"questions": questions})
    return sections


def _history(records, identifiers):
    return [
        {name: value for name, value in event.items() if name not in ("previous_hash", "event_hash")}
        for event in records.events
        if event["actor_public_id"] in identifiers or event["target_public_id"] in identifiers
    ]


def rebuild_candidate(dossier, candidate_number):
    """One candidate's part of the session, from the dossier alone: who,
    the paper as it was shown, the answers given, every grading with its
    score COMPUTED AGAIN, the score in force, and the events about this
    candidate. LookupError when the number is not on the roster;
    DossierError when the records cannot be read -- verify_dossier() says
    what is wrong with them."""
    try:
        records = DossierRecords(dossier)
        candidate = next(
            (entry for entry in records.roster if entry["candidate_number"] == candidate_number),
            None,
        )
        if candidate is None:
            raise LookupError(f"no candidate {candidate_number!r} on the roster of the dossier")
        attempt = records.attempt_by_candidate.get(candidate["public_id"])
        submission = records.submission_by_attempt.get(attempt["public_id"]) if attempt else None
        gradings = []
        in_force_outcome = None
        if submission is not None:
            stored = records.gradings_by_submission.get(submission["public_id"], [])
            for grading in stored:
                recomputed = records.recompute(submission, grading)
                in_force = grading is stored[-1]
                if in_force:
                    in_force_outcome = recomputed
                gradings.append(
                    {
                        "number": grading["number"],
                        "kind": "initial" if grading["number"] == 1 else "regrade",
                        "graded_at": grading["graded_at"],
                        "reason": grading["reason"],
                        "score": grading["score"],
                        "max_score": grading["max_score"],
                        "recomputed_score": recomputed["score"],
                        "in_force": in_force,
                    }
                )
        identifiers = {candidate["public_id"]}
        if attempt:
            identifiers.add(attempt["public_id"])
        if submission:
            identifiers.add(submission["public_id"])
        return {
            "candidate": candidate,
            "attempt": attempt,
            "paper": (
                _paper(
                    records,
                    attempt["variant"],
                    submission["payload"]["answers"] if submission else {},
                    in_force_outcome,
                )
                if attempt
                else []
            ),
            "submission": (
                {
                    name: submission[name]
                    for name in ("public_id", "content_hash", "sealed_at", "sealed_how")
                }
                if submission
                else None
            ),
            "gradings": gradings,
            "score": in_force_outcome["score"] if in_force_outcome else None,
            "max_score": in_force_outcome["max_score"] if in_force_outcome else None,
            "history": _history(records, identifiers),
        }
    except LookupError as exc:
        if type(exc) is LookupError:
            raise
        raise DossierError("the records of the dossier cannot be read") from None
    except _MALFORMED:
        raise DossierError("the records of the dossier cannot be read") from None
