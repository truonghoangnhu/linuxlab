"""Public service functions of linuxlab.exam (ADR-017).

Phase 2 backlog E2: an exam, and freezing a paper drawn from a blueprint
into an immutable ExamVersion. The blueprint and the draw belong to
linuxlab.assessment and are reached through its public functions only.
"""

import hashlib
import json
import uuid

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


def exam_version_content_hash(payload):
    """SHA-256 (hexadecimal) of a frozen paper's payload in its canonical
    serialization: what ExamVersion.content_hash holds, for anyone who
    checks a copy of the paper (the session dossier)."""
    return _content_hash(payload)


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


def install_exam_version(payload, content_hash):
    """Make exactly this frozen exam version exist on this instance, under
    the identity it has where it was frozen, and return it. For a Node
    opening an exam package (Phase 2 backlog E11): `payload` and
    `content_hash` come from a VERIFIED package.

    The hash is recomputed and must match. When the version exists here
    with the same hash, nothing changes; with another hash, ValueError --
    a frozen version is never overwritten.
    """
    if not isinstance(payload, dict) or payload.get("format_version") != FORMAT_VERSION:
        raise ValueError("unsupported exam version format")
    if _content_hash(payload) != content_hash:
        raise ValueError("the exam version does not match its content hash")
    exam_public_id = uuid.UUID(str(payload["exam_public_id"]))
    version = payload["version"]
    name = payload["name"]
    if type(version) is not int or version < 1:
        raise ValueError("exam version number must be a whole number from 1")
    if not isinstance(name, str) or not name.strip() or len(name) > _NAME_LIMIT:
        raise ValueError("exam name must be text that fits")
    with transaction.atomic():
        exam, _ = Exam.objects.get_or_create(public_id=exam_public_id, defaults={"name": name})
        locked_exam = Exam.objects.select_for_update().get(pk=exam.pk)
        existing = ExamVersion.objects.filter(exam=locked_exam, version=version).first()
        if existing is not None:
            if existing.content_hash != content_hash:
                raise ValueError(
                    f"exam {exam_public_id} v{version} already exists with different content"
                )
            return existing
        frozen = ExamVersion(
            exam=locked_exam, version=version, payload=payload, content_hash=content_hash
        )
        models.Model.save_base(frozen, force_insert=True)
        return frozen
