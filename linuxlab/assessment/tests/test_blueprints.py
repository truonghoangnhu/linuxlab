"""Phase 2 backlog E2, assessment half (ADR-017 section 2; requirements R03
and R04): a blueprint -- the "ma trận đề" -- says how many questions an
exam takes per topic and level and what each is worth; a seeded draw picks
exact published question versions that satisfy it.

The draw returns plain data. Freezing it into an immutable ExamVersion is
linuxlab.exam's part (linuxlab/exam/tests/test_exam_versions.py).
"""

import hashlib
import itertools
import uuid
from collections import Counter

import pytest

from linuxlab.assessment.blueprints import (
    DRAW_ALGORITHM,
    BlueprintNotFeasible,
    blueprint_shortages,
    create_blueprint,
    draw_from_blueprint,
    get_blueprint,
)
from linuxlab.assessment.models import Blueprint
from linuxlab.assessment.providers import SingleChoiceProvider
from linuxlab.assessment.registry import QuestionRegistry
from linuxlab.assessment.services import (
    QUESTION_LEVELS,
    create_question,
    create_question_version,
    get_question_version,
    publish_question_version,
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


@pytest.fixture
def registry():
    reg = QuestionRegistry()
    reg.register(SingleChoiceProvider())
    return reg


def _classification(topic, level, subject=SUBJECT, grade=GRADE):
    return {"subject": subject, "grade": grade, "topic": topic, "level": level}


def _draft(classification, question=None):
    question = question or create_question(name="q")
    return create_question_version(
        question, "single_choice", CONTENT, ANSWER_KEY, SCORING, classification=classification
    )


def _published(registry, classification, question=None):
    return publish_question_version(_draft(classification, question), registry)


def _fill_bank(registry, per_cell):
    """`per_cell` published questions in each of the 2 topics x 4 levels."""
    for topic, level in itertools.product(TOPICS, QUESTION_LEVELS):
        for _ in range(per_cell):
            _published(registry, _classification(topic, level))


def _cell(topic, level, count, points_each="0.5"):
    return {"topic": topic, "level": level, "count": count, "points_each": points_each}


# 2 topics x 4 levels, 20 questions, 10 points: the R03 acceptance matrix.
MATRIX_COUNTS = {
    (TOPICS[0], "recognition"): 4,
    (TOPICS[0], "comprehension"): 3,
    (TOPICS[0], "application"): 2,
    (TOPICS[0], "high_application"): 1,
    (TOPICS[1], "recognition"): 4,
    (TOPICS[1], "comprehension"): 3,
    (TOPICS[1], "application"): 2,
    (TOPICS[1], "high_application"): 1,
}


def _matrix_cells():
    return [_cell(topic, level, count) for (topic, level), count in MATRIX_COUNTS.items()]


def _matrix(name="Kiểm tra giữa kỳ"):
    return create_blueprint(name=name, subject=SUBJECT, grade=GRADE, cells=_matrix_cells())


def _refs(paper):
    return [(item["question_public_id"], item["question_version"]) for item in paper["items"]]


# --- R03: the blueprint ------------------------------------------------------


def test_blueprint_keeps_what_it_was_given():
    blueprint = _matrix()

    stored = get_blueprint(blueprint.public_id)
    assert isinstance(stored.public_id, uuid.UUID)
    assert stored.name == "Kiểm tra giữa kỳ"
    assert (stored.subject, stored.grade) == (SUBJECT, GRADE)
    assert stored.cells == _matrix_cells()
    assert sum(cell["count"] for cell in stored.cells) == 20


def test_acceptance_matrix_is_feasible_when_the_bank_has_enough_questions(registry):
    _fill_bank(registry, per_cell=5)
    blueprint = _matrix()

    assert blueprint_shortages(blueprint.public_id) == []


def test_acceptance_matrix_is_refused_with_reasons_when_the_bank_is_short(registry):
    _fill_bank(registry, per_cell=2)
    blueprint = _matrix()

    # 2 available per cell: the cells asking for 4 and 3 are short, in
    # blueprint order; the cells asking for 2 and 1 are not reported.
    assert blueprint_shortages(blueprint.public_id) == [
        {"topic": TOPICS[0], "level": "recognition", "required": 4, "available": 2},
        {"topic": TOPICS[0], "level": "comprehension", "required": 3, "available": 2},
        {"topic": TOPICS[1], "level": "recognition", "required": 4, "available": 2},
        {"topic": TOPICS[1], "level": "comprehension", "required": 3, "available": 2},
    ]

    with pytest.raises(BlueprintNotFeasible) as refused:
        draw_from_blueprint(blueprint.public_id, seed="s")
    assert refused.value.shortages == blueprint_shortages(blueprint.public_id)
    assert "Hệ điều hành" in str(refused.value)
    assert "needs 4, bank has 2" in str(refused.value)


def test_only_published_questions_of_the_same_subject_and_grade_count(registry):
    blueprint = create_blueprint(
        name="m", subject=SUBJECT, grade=GRADE, cells=[_cell(TOPICS[0], "recognition", 1)]
    )
    _draft(_classification(TOPICS[0], "recognition"))
    _published(registry, _classification(TOPICS[0], "recognition", subject="Toán"))
    _published(registry, _classification(TOPICS[0], "recognition", grade="11"))
    _published(registry, _classification(TOPICS[0], "comprehension"))
    _published(registry, _classification(TOPICS[1], "recognition"))

    assert blueprint_shortages(blueprint.public_id) == [
        {"topic": TOPICS[0], "level": "recognition", "required": 1, "available": 0}
    ]


def test_a_reclassified_question_counts_under_its_latest_published_version_only(registry):
    first = _published(registry, _classification(TOPICS[0], "recognition"))
    _published(registry, _classification(TOPICS[0], "comprehension"), question=first.question)
    old_cell = create_blueprint(
        name="old", subject=SUBJECT, grade=GRADE, cells=[_cell(TOPICS[0], "recognition", 1)]
    )
    new_cell = create_blueprint(
        name="new", subject=SUBJECT, grade=GRADE, cells=[_cell(TOPICS[0], "comprehension", 1)]
    )

    assert blueprint_shortages(old_cell.public_id)[0]["available"] == 0
    paper = draw_from_blueprint(new_cell.public_id, seed="s")
    assert _refs(paper) == [(str(first.question.public_id), 2)]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"name": ""}, "name"),
        ({"name": "   "}, "name"),
        ({"name": "x" * 256}, "name"),
        ({"name": 5}, "name"),
        ({"subject": ""}, "subject"),
        ({"subject": "x" * 101}, "subject"),
        ({"grade": ""}, "grade"),
        ({"grade": 10}, "grade"),
        ({"cells": []}, "at least one cell"),
        ({"cells": "20 questions"}, "list"),
        ({"cells": ["recognition"]}, "cell"),
    ],
)
def test_invalid_blueprint_is_refused(changes, message):
    fields = {"name": "m", "subject": SUBJECT, "grade": GRADE, "cells": _matrix_cells()}
    fields.update(changes)

    with pytest.raises(ValueError, match=message):
        create_blueprint(**fields)

    assert not Blueprint.objects.exists()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"topic": ""}, "topic"),
        ({"topic": "x" * 201}, "topic"),
        ({"topic": 3}, "topic"),
        ({"level": "hard"}, "level"),
        ({"level": ""}, "level"),
        ({"count": 0}, "count"),
        ({"count": -1}, "count"),
        ({"count": "4"}, "count"),
        ({"count": True}, "count"),
        ({"count": 1.5}, "count"),
        ({"points_each": "0"}, "points_each"),
        ({"points_each": "0.00"}, "points_each"),
        ({"points_each": "-1"}, "points_each"),
        ({"points_each": "0.125"}, "points_each"),
        ({"points_each": "1e2"}, "points_each"),
        ({"points_each": "NaN"}, "points_each"),
        ({"points_each": 0.5}, "points_each"),
        ({"points_each": ""}, "points_each"),
        ({"extra": 1}, "unexpected"),
    ],
)
def test_invalid_cell_is_refused(changes, message):
    cell = _cell(TOPICS[0], "recognition", 4)
    cell.update(changes)

    with pytest.raises(ValueError, match=message):
        create_blueprint(name="m", subject=SUBJECT, grade=GRADE, cells=[cell])


def test_cell_with_a_missing_field_is_refused():
    cell = _cell(TOPICS[0], "recognition", 4)
    del cell["points_each"]

    with pytest.raises(ValueError, match="missing"):
        create_blueprint(name="m", subject=SUBJECT, grade=GRADE, cells=[cell])


def test_two_cells_for_the_same_topic_and_level_are_refused():
    cells = [_cell(TOPICS[0], "recognition", 1), _cell(f" {TOPICS[0]} ", "recognition", 2)]

    with pytest.raises(ValueError, match="more than one cell"):
        create_blueprint(name="m", subject=SUBJECT, grade=GRADE, cells=cells)


def test_text_is_stored_trimmed():
    blueprint = create_blueprint(
        name="  m  ",
        subject=f" {SUBJECT} ",
        grade=f" {GRADE} ",
        cells=[_cell(f" {TOPICS[0]} ", "recognition", 1, points_each=" 0.25 ")],
    )

    stored = get_blueprint(blueprint.public_id)
    assert (stored.name, stored.subject, stored.grade) == ("m", SUBJECT, GRADE)
    assert stored.cells == [_cell(TOPICS[0], "recognition", 1, points_each="0.25")]


def test_unknown_blueprint_is_not_found():
    with pytest.raises(Blueprint.DoesNotExist):
        get_blueprint(uuid.uuid4())


# --- a blueprint never changes: a different matrix is a new blueprint ---------


def test_blueprint_cannot_be_changed_or_deleted():
    blueprint = _matrix()

    blueprint.name = "changed"
    with pytest.raises(ValueError, match="immutable"):
        blueprint.save()
    with pytest.raises(ValueError, match="immutable"):
        blueprint.delete()
    with pytest.raises(ValueError, match="immutable"):
        Blueprint.objects.filter(pk=blueprint.pk).update(name="changed")
    with pytest.raises(ValueError, match="immutable"):
        Blueprint.objects.bulk_update([blueprint], ["name"])
    with pytest.raises(ValueError, match="immutable"):
        Blueprint.objects.filter(pk=blueprint.pk).delete()
    with pytest.raises(ValueError, match="immutable"):
        Blueprint._base_manager.filter(pk=blueprint.pk).update(name="changed")

    assert get_blueprint(blueprint.public_id).name == "Kiểm tra giữa kỳ"


def test_blueprint_is_created_only_by_the_service():
    fields = {"name": "m", "subject": SUBJECT, "grade": GRADE, "cells": "not validated"}

    with pytest.raises(ValueError, match="create_blueprint"):
        Blueprint(**fields).save()
    with pytest.raises(ValueError, match="create_blueprint"):
        Blueprint.objects.create(**fields)
    with pytest.raises(ValueError, match="create_blueprint"):
        Blueprint.objects.bulk_create([Blueprint(**fields)])

    assert not Blueprint.objects.exists()


# --- R04: the seeded draw ------------------------------------------------------


def test_drawn_paper_satisfies_the_matrix(registry):
    _fill_bank(registry, per_cell=6)
    blueprint = _matrix()

    paper = draw_from_blueprint(blueprint.public_id, seed="de-01")

    assert paper["blueprint_public_id"] == str(blueprint.public_id)
    assert paper["seed"] == "de-01"
    assert paper["algorithm"] == DRAW_ALGORITHM
    assert len(paper["items"]) == 20
    assert Counter((item["topic"], item["level"]) for item in paper["items"]) == MATRIX_COUNTS
    assert {item["points"] for item in paper["items"]} == {"0.5"}
    # No question twice.
    assert len({item["question_public_id"] for item in paper["items"]}) == 20


def test_every_paper_drawn_satisfies_the_matrix_and_names_published_versions(registry):
    _fill_bank(registry, per_cell=6)
    blueprint = _matrix()

    for number in range(25):
        paper = draw_from_blueprint(blueprint.public_id, seed=f"seed-{number}")

        assert Counter((item["topic"], item["level"]) for item in paper["items"]) == MATRIX_COUNTS
        for item in paper["items"]:
            version = get_question_version(item["question_public_id"], item["question_version"])
            assert (version.subject, version.grade) == (SUBJECT, GRADE)
            assert (version.topic, version.level) == (item["topic"], item["level"])


def test_items_follow_the_order_of_the_cells(registry):
    _fill_bank(registry, per_cell=6)
    blueprint = _matrix()

    paper = draw_from_blueprint(blueprint.public_id, seed="de-01")

    in_paper = [(item["topic"], item["level"]) for item in paper["items"]]
    expected = [key for key, count in MATRIX_COUNTS.items() for _ in range(count)]
    assert in_paper == expected


def test_same_seed_draws_the_same_paper(registry):
    _fill_bank(registry, per_cell=6)
    blueprint = _matrix()

    first = draw_from_blueprint(blueprint.public_id, seed="de-01")
    second = draw_from_blueprint(blueprint.public_id, seed="de-01")

    assert first == second


def test_different_seeds_draw_different_papers(registry):
    _fill_bank(registry, per_cell=6)
    blueprint = _matrix()

    papers = {
        tuple(_refs(draw_from_blueprint(blueprint.public_id, seed=f"seed-{number}")))
        for number in range(10)
    }

    assert len(papers) > 1


def test_the_draw_does_not_depend_on_the_order_questions_were_entered(registry):
    """The selection is a function of the seed and the questions' public
    ids, not of local row order: this test fixes that by computing the
    expected selection independently, from the documented rule."""
    versions = [_published(registry, _classification(TOPICS[0], "recognition")) for _ in range(8)]
    blueprint = create_blueprint(
        name="m", subject=SUBJECT, grade=GRADE, cells=[_cell(TOPICS[0], "recognition", 3)]
    )

    def rank(version):
        text = "\n".join(["rank-seed", TOPICS[0], "recognition", str(version.question.public_id)])
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    expected = [(str(v.question.public_id), 1) for v in sorted(versions, key=rank)[:3]]

    assert _refs(draw_from_blueprint(blueprint.public_id, seed="rank-seed")) == expected


def test_a_seed_is_generated_and_reported_when_none_is_given(registry):
    _fill_bank(registry, per_cell=6)
    blueprint = _matrix()

    first = draw_from_blueprint(blueprint.public_id)
    second = draw_from_blueprint(blueprint.public_id)

    assert len(first["seed"]) == 32
    assert first["seed"] != second["seed"]
    # The reported seed reproduces the paper.
    assert draw_from_blueprint(blueprint.public_id, seed=first["seed"]) == first


@pytest.mark.parametrize("seed", ["", "   ", "x" * 65, 42, "two\nlines"])
def test_invalid_seed_is_refused(registry, seed):
    _fill_bank(registry, per_cell=6)
    blueprint = _matrix()

    with pytest.raises(ValueError, match="seed"):
        draw_from_blueprint(blueprint.public_id, seed=seed)


def test_the_drawn_paper_carries_no_question_content_or_answer_key(registry):
    _fill_bank(registry, per_cell=6)
    blueprint = _matrix()

    paper = draw_from_blueprint(blueprint.public_id, seed="de-01")

    assert set(paper) == {"blueprint_public_id", "seed", "algorithm", "items"}
    for item in paper["items"]:
        assert set(item) == {"question_public_id", "question_version", "topic", "level", "points"}
