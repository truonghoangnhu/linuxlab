"""Exam attempts and their variants (Phase 2 backlog E6; ADR-017 point 4;
spec section 14.1; requirement R12).

Each candidate has one ExamAttempt. Its variant -- this candidate's own
order of questions and of choices -- is drawn once from a recorded seed
and never again.
"""

import hashlib
import json
import secrets

from django.db import models

from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.services import question_choice_ids
from linuxlab.exam.events import record_event
from linuxlab.exam.models import ExamAttempt

# Layout of ExamAttempt.variant. A change of layout is a new number.
VARIANT_FORMAT_VERSION = 1

# How a variant is ordered; recorded in every variant.
#
# Within each section of the frozen paper, questions are sorted by
#   SHA-256(seed + "\n" + "question" + "\n" + question public_id)
# and the choices of each question by
#   SHA-256(seed + "\n" + "choice" + "\n" + question public_id + "\n" + choice id)
# (UTF-8, hexadecimal). Sections keep their order. The result depends only
# on the seed and on identifiers, so anyone can recompute it by hand.
VARIANT_ALGORITHM = "sha256-rank-v1"

# How many seeds are tried before a candidate is given a variant that
# repeats another candidate's of the same session. A paper of ordinary
# size never needs a second try; a paper too small to give everyone a
# different order still gives everyone an attempt.
_DISTINCT_TRIES = 20


def _new_seed():
    return secrets.token_hex(16)


def _rank(*parts):
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def build_variant(exam_version_payload, seed, choice_ids_by_question):
    """The variant of a frozen paper for one seed -- a pure function, so
    the stored seed rebuilds the stored variant. `choice_ids_by_question`
    maps each question public_id to its choice ids."""
    sections = []
    for section in exam_version_payload["sections"]:
        ordered = sorted(
            section["items"], key=lambda item: _rank(seed, "question", item["question_public_id"])
        )
        sections.append(
            {
                "items": [
                    {
                        "question_public_id": item["question_public_id"],
                        "question_version": item["question_version"],
                        "points": item["points"],
                        "choice_order": sorted(
                            choice_ids_by_question[item["question_public_id"]],
                            key=lambda choice_id, item=item: _rank(
                                seed, "choice", item["question_public_id"], choice_id
                            ),
                        ),
                    }
                    for item in ordered
                ]
            }
        )
    return {
        "format_version": VARIANT_FORMAT_VERSION,
        "algorithm": VARIANT_ALGORITHM,
        "seed": seed,
        "exam_public_id": exam_version_payload["exam_public_id"],
        "exam_version": exam_version_payload["version"],
        "scoring_policy": exam_version_payload["scoring_policy"],
        "sections": sections,
    }


def variant_signature(variant):
    """SHA-256 of the variant's order alone -- which question versions, in
    which order, with which order of choices. Two variants with the same
    signature are the same paper, whatever seeds produced them."""
    order = [
        [
            [item["question_public_id"], item["question_version"], item["choice_order"]]
            for item in section["items"]
        ]
        for section in variant["sections"]
    ]
    canonical = json.dumps(order, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def get_attempt(candidate):
    """The candidate's attempt; ExamAttempt.DoesNotExist before the
    candidate has signed in for the first time."""
    return ExamAttempt.objects.get(candidate=candidate)


def ensure_attempt(locked_session, candidate):
    """The candidate's one attempt, created with a freshly drawn variant
    if there is none yet. Called from a successful sign-in, inside its
    transaction, with the session row already locked: so no two attempts
    of a session are created at the same moment, and none is created for
    a session that is not open.
    """
    existing = ExamAttempt.objects.filter(candidate=candidate).first()
    if existing is not None:
        return existing

    payload = locked_session.exam_version.payload
    registry = build_default_question_registry()
    choice_ids = {
        item["question_public_id"]: question_choice_ids(
            item["question_public_id"], item["question_version"], registry
        )
        for section in payload["sections"]
        for item in section["items"]
    }
    taken = set(
        ExamAttempt.objects.filter(session=locked_session).values_list(
            "variant_signature", flat=True
        )
    )
    for _ in range(_DISTINCT_TRIES):
        variant = build_variant(payload, _new_seed(), choice_ids)
        signature = variant_signature(variant)
        if signature not in taken:
            break

    attempt = ExamAttempt(
        session=locked_session,
        candidate=candidate,
        variant=variant,
        variant_signature=signature,
    )
    # ExamAttempt.save() rejects every ordinary write; this is the one
    # controlled insertion (the ImmutableArtifact pattern).
    models.Model.save_base(attempt, force_insert=True)
    record_event(
        locked_session,
        actor=candidate,
        action="attempt.created",
        target=("attempt", attempt.public_id),
        details={"variant_signature": signature},
    )
    return attempt
