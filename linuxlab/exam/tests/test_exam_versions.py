"""Phase 2 backlog E2, exam half (ADR-017 points 1 and 4; requirement R04):
a paper drawn from a blueprint is frozen as an ExamVersion -- the "đề gốc" --
which names exact question versions and can never change afterwards.
"""

import hashlib
import itertools
import json
import uuid

import pytest
from django.core.exceptions import ObjectDoesNotExist
from django.db.models import ProtectedError

from linuxlab.assessment.blueprints import BlueprintNotFeasible, create_blueprint
from linuxlab.assessment.providers import SingleChoiceProvider
from linuxlab.assessment.registry import QuestionRegistry
from linuxlab.assessment.services import (
    QUESTION_LEVELS,
    create_question,
    create_question_version,
    get_question_version,
    publish_question_version,
)
from linuxlab.exam.models import Exam, ExamVersion
from linuxlab.exam.services import (
    SCORING_POLICY,
    create_exam,
    freeze_exam_version,
    get_exam_version,
)

pytestmark = pytest.mark.django_db

CONTENT = {
    "prompt": "Which command lists files?",
    "options": [{"id": "a", "text": "ls"}, {"id": "b", "text": "rm"}],
}
ANSWER_KEY = {"correct_option_id": "a"}
SCORING = {"max_score": 1}
SUBJECT = "Tin học"
GRADE = "10"
TOPICS = ("Hệ điều hành", "Mạng máy tính")
# 2 topics x 4 levels, 20 questions of 0.5 points: the acceptance matrix.
COUNTS = {"recognition": 4, "comprehension": 3, "application": 2, "high_application": 1}


@pytest.fixture
def registry():
    reg = QuestionRegistry()
    reg.register(SingleChoiceProvider())
    return reg


def _publish(registry, topic, level, question=None):
    question = question or create_question(name="q")
    version = create_question_version(
        question,
        "single_choice",
        CONTENT,
        ANSWER_KEY,
        SCORING,
        classification={"subject": SUBJECT, "grade": GRADE, "topic": topic, "level": level},
    )
    return publish_question_version(version, registry)


@pytest.fixture
def bank(registry):
    for topic, level in itertools.product(TOPICS, QUESTION_LEVELS):
        for _ in range(6):
            _publish(registry, topic, level)


def _matrix():
    cells = [
        {"topic": topic, "level": level, "count": COUNTS[level], "points_each": "0.5"}
        for topic, level in itertools.product(TOPICS, QUESTION_LEVELS)
    ]
    return create_blueprint(name="Ma trận giữa kỳ", subject=SUBJECT, grade=GRADE, cells=cells)


def _freeze(exam=None, blueprint=None, seed="de-01", duration_minutes=45):
    exam = exam or create_exam(name="Kiểm tra giữa kỳ I")
    blueprint = blueprint or _matrix()
    return freeze_exam_version(
        exam, blueprint_public_id=blueprint.public_id, duration_minutes=duration_minutes, seed=seed
    )


def _items(exam_version):
    return [item for section in exam_version.payload["sections"] for item in section["items"]]


# --- Exam ----------------------------------------------------------------------


def test_exam_has_a_stable_public_id_and_a_name():
    exam = create_exam(name="  Kiểm tra giữa kỳ I  ")

    stored = Exam.objects.get(pk=exam.pk)
    assert isinstance(stored.public_id, uuid.UUID)
    assert stored.name == "Kiểm tra giữa kỳ I"


@pytest.mark.parametrize("name", ["", "   ", "x" * 256, None, 7])
def test_exam_needs_a_name(name):
    with pytest.raises(ValueError, match="name"):
        create_exam(name=name)

    assert not Exam.objects.exists()


# --- freezing ---------------------------------------------------------------------


def test_freezing_records_the_drawn_paper(bank):
    exam = create_exam(name="Kiểm tra giữa kỳ I")
    blueprint = _matrix()

    frozen = _freeze(exam, blueprint, seed="de-01", duration_minutes=45)

    assert frozen.version == 1
    assert frozen.frozen_at is not None
    payload = frozen.payload
    assert set(payload) == {
        "format_version",
        "exam_public_id",
        "version",
        "name",
        "duration_minutes",
        "scoring_policy",
        "sections",
        "draw",
    }
    assert payload["format_version"] == 1
    assert payload["exam_public_id"] == str(exam.public_id)
    assert payload["version"] == 1
    assert payload["name"] == "Kiểm tra giữa kỳ I"
    assert payload["duration_minutes"] == 45
    assert payload["scoring_policy"] == SCORING_POLICY
    assert payload["draw"] == {
        "blueprint_public_id": str(blueprint.public_id),
        "seed": "de-01",
        "algorithm": "sha256-rank-v1",
    }
    assert len(payload["sections"]) == 1
    assert len(_items(frozen)) == 20


def test_frozen_items_name_exact_published_question_versions_that_satisfy_the_matrix(bank):
    frozen = _freeze()

    per_cell = {}
    for item in _items(frozen):
        assert set(item) == {"question_public_id", "question_version", "points"}
        assert item["points"] == "0.5"
        version = get_question_version(item["question_public_id"], item["question_version"])
        assert (version.subject, version.grade) == (SUBJECT, GRADE)
        per_cell[(version.topic, version.level)] = per_cell.get((version.topic, version.level), 0) + 1

    assert per_cell == {
        (topic, level): COUNTS[level] for topic, level in itertools.product(TOPICS, QUESTION_LEVELS)
    }


def test_frozen_version_carries_no_question_content_or_answer_key(bank):
    frozen = _freeze()

    text = json.dumps(frozen.payload, ensure_ascii=False)
    assert "answer_key" not in text
    assert "correct_option_id" not in text
    assert "Which command lists files?" not in text


def test_content_hash_is_the_sha256_of_the_canonical_payload(bank):
    frozen = _freeze()

    canonical = json.dumps(
        frozen.payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    assert frozen.content_hash == hashlib.sha256(canonical).hexdigest()


def test_same_seed_gives_the_same_paper(bank):
    exam = create_exam(name="Kiểm tra giữa kỳ I")
    blueprint = _matrix()

    first = _freeze(exam, blueprint, seed="de-01")
    second = _freeze(exam, blueprint, seed="de-01")
    other = _freeze(exam, blueprint, seed="de-02")

    assert (first.version, second.version, other.version) == (1, 2, 3)
    assert second.payload["sections"] == first.payload["sections"]
    assert other.payload["sections"] != first.payload["sections"]


def test_a_generated_seed_is_recorded_when_none_is_given(bank):
    frozen = _freeze(seed=None)

    assert len(frozen.payload["draw"]["seed"]) == 32


def test_versions_are_numbered_per_exam(bank):
    blueprint = _matrix()
    first_exam = create_exam(name="A")
    second_exam = create_exam(name="B")

    assert _freeze(first_exam, blueprint).version == 1
    assert _freeze(first_exam, blueprint).version == 2
    assert _freeze(second_exam, blueprint).version == 1


def test_frozen_version_is_found_by_exam_public_id_and_version(bank):
    frozen = _freeze()
    exam_public_id = frozen.payload["exam_public_id"]

    assert get_exam_version(exam_public_id, 1).pk == frozen.pk
    with pytest.raises(ObjectDoesNotExist):
        get_exam_version(exam_public_id, 2)
    with pytest.raises(ObjectDoesNotExist):
        get_exam_version(uuid.uuid4(), 1)


def test_nothing_is_frozen_when_the_bank_cannot_fill_the_matrix(registry):
    _publish(registry, TOPICS[0], "recognition")

    with pytest.raises(BlueprintNotFeasible) as refused:
        _freeze()

    assert len(refused.value.shortages) == 8
    assert not ExamVersion.objects.exists()


def test_nothing_is_frozen_for_an_unknown_blueprint(bank):
    exam = create_exam(name="A")

    with pytest.raises(ObjectDoesNotExist):
        freeze_exam_version(exam, blueprint_public_id=uuid.uuid4(), duration_minutes=45)

    assert not ExamVersion.objects.exists()


@pytest.mark.parametrize("duration", [0, -5, "45", 45.0, True, None])
def test_duration_must_be_a_positive_whole_number_of_minutes(bank, duration):
    with pytest.raises(ValueError, match="duration_minutes"):
        _freeze(duration_minutes=duration)

    assert not ExamVersion.objects.exists()


# --- R04: "đề gốc không sửa được sau khi chốt" -------------------------------------


def test_frozen_version_cannot_be_changed_or_deleted(bank):
    frozen = _freeze()
    before = (json.dumps(frozen.payload, sort_keys=True), frozen.content_hash)

    frozen.payload = {"sections": []}
    with pytest.raises(ValueError, match="immutable"):
        frozen.save()
    with pytest.raises(ValueError, match="immutable"):
        frozen.delete()
    with pytest.raises(ValueError, match="immutable"):
        ExamVersion.objects.filter(pk=frozen.pk).update(payload={})
    with pytest.raises(ValueError, match="immutable"):
        ExamVersion.objects.bulk_update([frozen], ["payload"])
    with pytest.raises(ValueError, match="immutable"):
        ExamVersion.objects.filter(pk=frozen.pk).delete()
    with pytest.raises(ValueError, match="immutable"):
        ExamVersion._base_manager.filter(pk=frozen.pk).update(payload={})

    stored = ExamVersion.objects.get(pk=frozen.pk)
    assert (json.dumps(stored.payload, sort_keys=True), stored.content_hash) == before


def test_exam_version_is_created_only_by_freezing(bank):
    exam = create_exam(name="A")
    fields = {"exam": exam, "version": 1, "payload": {}, "content_hash": "0" * 64}

    with pytest.raises(ValueError, match="freeze_exam_version"):
        ExamVersion(**fields).save()
    with pytest.raises(ValueError, match="freeze_exam_version"):
        ExamVersion.objects.create(**fields)
    with pytest.raises(ValueError, match="freeze_exam_version"):
        ExamVersion.objects.bulk_create([ExamVersion(**fields)])

    assert not ExamVersion.objects.exists()


def test_later_changes_do_not_reach_a_frozen_version(bank, registry):
    exam = create_exam(name="Kiểm tra giữa kỳ I")
    frozen = _freeze(exam)
    before = json.dumps(frozen.payload, sort_keys=True)
    first_item = _items(frozen)[0]

    # The exam is renamed and a drawn question gets a new published version
    # under another classification.
    exam.name = "Tên mới"
    exam.save()
    drawn = get_question_version(first_item["question_public_id"], first_item["question_version"])
    _publish(registry, "Chủ đề khác", "recognition", question=drawn.question)

    stored = get_exam_version(exam.public_id, 1)
    assert json.dumps(stored.payload, sort_keys=True) == before
    # The exact version the paper names is still there, unchanged.
    still = get_question_version(first_item["question_public_id"], first_item["question_version"])
    assert (still.pk, still.topic) == (drawn.pk, drawn.topic)


def test_an_exam_with_a_frozen_version_cannot_be_deleted(bank):
    exam = create_exam(name="A")
    _freeze(exam)

    with pytest.raises(ProtectedError):
        exam.delete()

    assert Exam.objects.filter(pk=exam.pk).exists()
