"""Public service functions of linuxlab.exam (ADR-017).

Phase 2 backlog E2: an exam, and freezing a paper drawn from a blueprint
into an immutable ExamVersion. The blueprint and the draw belong to
linuxlab.assessment and are reached through its public functions only.
"""

import hashlib
import json

from django.db import models, transaction

from linuxlab.assessment.blueprints import draw_from_blueprint
from linuxlab.exam.models import Exam, ExamVersion

# Layout of ExamVersion.payload. A change of layout is a new number; rows
# already frozen keep theirs.
FORMAT_VERSION = 1

# How a frozen version is scored (ADR-017 point 4: the scoring policy is
# part of the frozen version). "item-points-proportional-v1": each item is
# worth its `points`; a candidate earns points x (score / max_score) as the
# question-type provider grades the answer, and the exam score is the sum.
SCORING_POLICY = "item-points-proportional-v1"

_NAME_LIMIT = 255


def create_exam(*, name):
    if not isinstance(name, str):
        raise ValueError("exam name must be text")  # noqa: TRY004
    name = name.strip()
    if not name:
        raise ValueError("exam name must not be empty")
    if len(name) > _NAME_LIMIT:
        raise ValueError(f"exam name is longer than {_NAME_LIMIT} characters")
    return Exam.objects.create(name=name)


def _content_hash(payload):
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def freeze_exam_version(exam, *, blueprint_public_id, duration_minutes, seed=None):
    """Draw one paper from the blueprint and freeze it as the exam's next
    version. With no `seed` a random one is generated; either way the seed
    is recorded in the frozen version.

    Raises linuxlab.assessment.blueprints.BlueprintNotFeasible when the
    bank cannot fill the blueprint; nothing is frozen then.
    """
    if type(duration_minutes) is not int or duration_minutes < 1:
        raise ValueError("duration_minutes must be a positive whole number")

    with transaction.atomic():
        # The exam row is the mutex for version allocation, as the question
        # row is in create_question_version().
        locked_exam = Exam.objects.select_for_update().get(pk=exam.pk)
        paper = draw_from_blueprint(blueprint_public_id, seed=seed)
        current_max = (
            ExamVersion.objects.filter(exam=locked_exam)
            .order_by("-version")
            .values_list("version", flat=True)
            .first()
        )
        version = (current_max or 0) + 1
        payload = {
            "format_version": FORMAT_VERSION,
            "exam_public_id": str(locked_exam.public_id),
            "version": version,
            "name": locked_exam.name,
            "duration_minutes": duration_minutes,
            "scoring_policy": SCORING_POLICY,
            "sections": [
                {
                    "items": [
                        {
                            "question_public_id": item["question_public_id"],
                            "question_version": item["question_version"],
                            "points": item["points"],
                        }
                        for item in paper["items"]
                    ]
                }
            ],
            "draw": {
                "blueprint_public_id": paper["blueprint_public_id"],
                "seed": paper["seed"],
                "algorithm": paper["algorithm"],
            },
        }
        frozen = ExamVersion(
            exam=locked_exam,
            version=version,
            payload=payload,
            content_hash=_content_hash(payload),
        )
        # ExamVersion.save() rejects every ordinary write; this is the one
        # controlled insertion (the PublicationSnapshot pattern).
        models.Model.save_base(frozen, force_insert=True)
        return frozen


def get_exam_version(exam_public_id, version):
    return ExamVersion.objects.get(exam__public_id=exam_public_id, version=version)
