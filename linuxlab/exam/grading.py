"""Grading sealed submissions (Phase 2 backlog E9; ADR-017 point 5;
requirement R34).

A submission is graded on the Node, from its sealed content alone, through
the question types of linuxlab.assessment: this module never reads an
answer key. A response names the option it picked by the option's id, so
the order in which a candidate saw the options plays no part.

Scoring policy "item-points-proportional-v1": each question is worth its
`points`; an answer earns points x (score / max_score) as its question
type grades it, kept to four decimals; an unanswered question earns 0;
the score of the paper is the sum.

Every grading is a new ExamGrading row. The one in force is the latest.
"""

from decimal import ROUND_HALF_UP, Decimal

from django.db import models
from django.utils import timezone

from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.services import grade_question_response
from linuxlab.exam.events import record_event
from linuxlab.exam.models import ExamGrading

# Layout of ExamGrading.outcome. A change of layout is a new number.
GRADING_FORMAT_VERSION = 1

_SCORING_POLICY = "item-points-proportional-v1"
_FOUR_DECIMALS = Decimal("0.0001")


def _text(amount):
    """A decimal as plain text without trailing zeros: 1.2500 -> "1.25"."""
    return format(amount.normalize(), "f")


def score_submission(payload, corrections=None, *, grade=None):
    """The outcome of grading a sealed submission's `payload`: per
    question of the variant, in its order, whether it was answered, whether
    the answer is correct and the points earned; and the totals.

    `corrections` maps a question public_id (text) to the published
    version of that question to grade by instead of the frozen one --
    the corrected answer key. Questions not named are graded by the
    version frozen in the paper.

    `grade(question_public_id, version, response)` returns a question
    type's outcome for one response. Left out, the published versions of
    this instance grade. A reader of a session dossier passes one that
    grades from the dossier's own question records, so the same scoring
    runs with no database (requirement R43).
    """
    corrections = corrections or {}
    variant = payload["variant"]
    if variant["scoring_policy"] != _SCORING_POLICY:
        raise ValueError(f"unknown scoring policy {variant['scoring_policy']!r}")
    if grade is None:
        registry = build_default_question_registry()

        def grade(question, version, response):
            return grade_question_response(question, version, response, registry)

    answers = payload["answers"]
    items = []
    total = maximum = Decimal(0)
    for section in variant["sections"]:
        for item in section["items"]:
            question = item["question_public_id"]
            graded_version = corrections.get(question, item["question_version"])
            points = Decimal(item["points"])
            answered = question in answers
            correct = False
            earned = Decimal(0)
            if answered:
                outcome = grade(question, graded_version, answers[question])
                correct = bool(outcome["correct"])
                earned = (points * outcome["score"] / outcome["max_score"]).quantize(
                    _FOUR_DECIMALS, rounding=ROUND_HALF_UP
                )
            items.append(
                {
                    "question_public_id": question,
                    "question_version": item["question_version"],
                    "graded_version": graded_version,
                    "points": _text(points),
                    "answered": answered,
                    "correct": correct,
                    "earned": _text(earned),
                }
            )
            total += earned
            maximum += points
    return {
        "format_version": GRADING_FORMAT_VERSION,
        "scoring_policy": _SCORING_POLICY,
        "corrections": dict(corrections),
        "items": items,
        "score": _text(total),
        "max_score": _text(maximum),
    }


def grade_submission(locked_session, submission, *, actor, role="", reason="", corrections=None):
    """Grade a sealed submission and store the result as its next
    ExamGrading, with its ExamEvent. Called with the session row locked:
    at sealing (the first grading, by the Node itself) and by a regrade
    (linuxlab.exam.regrading). Earlier gradings are left as they are."""
    outcome = score_submission(submission.payload, corrections)
    last = (
        ExamGrading.objects.filter(submission=submission)
        .order_by("-number")
        .values_list("number", flat=True)
        .first()
    )
    grading = ExamGrading(
        submission=submission,
        number=(last or 0) + 1,
        graded_at=timezone.now(),
        reason=reason,
        outcome=outcome,
        score=Decimal(outcome["score"]),
        max_score=Decimal(outcome["max_score"]),
    )
    # ExamGrading.save() rejects every ordinary write; this is the one
    # controlled insertion (the ImmutableArtifact pattern).
    models.Model.save_base(grading, force_insert=True)
    details = {"number": grading.number}
    if corrections:
        details["corrections"] = dict(corrections)
    record_event(
        locked_session,
        actor=actor,
        role=role,
        action="submission.graded",
        target=("submission", submission.public_id),
        reason=reason,
        details=details,
    )
    return grading


def current_grading(submission):
    """The grading in force for a submission: its latest."""
    return ExamGrading.objects.filter(submission=submission).order_by("-number").first()
