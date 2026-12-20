"""Phase 2 backlog E11, part 2 (ADR-017 section 2; ADR-019 point 4): a
Node that opened an exam package holds the exact question versions the
paper names -- same identity, same number, same content and key -- put
there through assessment's own function, never by another module writing
assessment's tables.
"""

import uuid

import pytest

from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.models import Question, QuestionVersion
from linuxlab.assessment.services import (
    create_question,
    create_question_version,
    get_question_version,
    grade_question_response,
    install_question_version,
    publish_question_version,
)

pytestmark = pytest.mark.django_db

CONTENT = {
    "prompt": "Lệnh nào liệt kê tệp?",
    "options": [{"id": "a", "text": "ls"}, {"id": "b", "text": "rm"}],
}
ANSWER_KEY = {"correct_option_id": "a"}
SCORING = {"max_score": 1}
CLASSIFICATION = {
    "subject": "Tin học",
    "grade": "10",
    "topic": "Tệp",
    "outcome": "Y1",
    "level": "recognition",
}


@pytest.fixture
def registry():
    return build_default_question_registry()


def _install(registry, **changes):
    arguments = {
        "question_public_id": uuid.UUID("5b1f6a0e-58a4-4a0f-9d7d-3f7a3f1c9a01"),
        "version": 3,
        "type_key": "single_choice",
        "content": CONTENT,
        "answer_key": ANSWER_KEY,
        "scoring": SCORING,
        "classification": CLASSIFICATION,
        **changes,
    }
    return install_question_version(registry=registry, **arguments)


def test_an_installed_version_keeps_its_identity_number_and_content(registry):
    installed = _install(registry)

    stored = get_question_version("5b1f6a0e-58a4-4a0f-9d7d-3f7a3f1c9a01", 3)
    assert stored.pk == installed.pk
    assert stored.is_published
    assert stored.question.public_id == uuid.UUID("5b1f6a0e-58a4-4a0f-9d7d-3f7a3f1c9a01")
    assert stored.version == 3
    assert stored.type_key == "single_choice"
    assert stored.content == CONTENT
    assert stored.answer_key == ANSWER_KEY
    assert stored.scoring == SCORING
    assert (stored.subject, stored.grade, stored.topic, stored.outcome, stored.level) == (
        "Tin học",
        "10",
        "Tệp",
        "Y1",
        "recognition",
    )


def test_an_installed_version_is_graded_like_any_other(registry):
    _install(registry)

    result = grade_question_response(
        "5b1f6a0e-58a4-4a0f-9d7d-3f7a3f1c9a01", 3, {"selected_option_id": "a"}, registry
    )

    assert result["score"] == 1


def test_installing_the_same_version_again_changes_nothing(registry):
    first = _install(registry)

    second = _install(registry)

    assert second.pk == first.pk
    assert Question.objects.count() == 1
    assert QuestionVersion.objects.count() == 1


def test_two_versions_of_one_question_share_the_question(registry):
    _install(registry, version=1)
    _install(registry, version=3)

    assert Question.objects.count() == 1
    assert sorted(QuestionVersion.objects.values_list("version", flat=True)) == [1, 3]


@pytest.mark.parametrize(
    "changes",
    [
        {"content": {**CONTENT, "prompt": "Câu khác?"}},
        {"answer_key": {"correct_option_id": "b"}},
        {"scoring": {"max_score": 2}},
        {"classification": {**CLASSIFICATION, "level": "application"}},
        {"classification": None},
    ],
)
def test_a_version_that_exists_with_other_content_is_never_overwritten(registry, changes):
    _install(registry)

    with pytest.raises(ValueError, match="already exists with different content"):
        _install(registry, **changes)

    assert get_question_version("5b1f6a0e-58a4-4a0f-9d7d-3f7a3f1c9a01", 3).content == CONTENT


def test_a_version_authored_here_and_published_with_the_same_content_is_accepted(registry):
    question = create_question(name="q")
    version = create_question_version(
        question, "single_choice", CONTENT, ANSWER_KEY, SCORING, classification=CLASSIFICATION
    )
    publish_question_version(version, registry)

    installed = _install(registry, question_public_id=question.public_id, version=1)

    assert installed.pk == version.pk


def test_an_unpublished_draft_with_that_number_blocks_the_install(registry):
    question = create_question(name="q")
    create_question_version(question, "single_choice", CONTENT, ANSWER_KEY, SCORING)

    with pytest.raises(ValueError, match="not published"):
        _install(registry, question_public_id=question.public_id, version=1)


def test_what_the_question_type_would_not_publish_is_not_installed(registry):
    with pytest.raises(ValueError):
        _install(registry, answer_key={"correct_option_id": "z"})
    with pytest.raises(LookupError):
        _install(registry, type_key="no_such_type")

    assert not Question.objects.exists()
    assert not QuestionVersion.objects.exists()


@pytest.mark.parametrize(
    "changes",
    [
        {"question_public_id": "not-a-uuid"},
        {"version": 0},
        {"version": True},
        {"version": "3"},
        {"classification": {"level": "expert"}},
    ],
)
def test_malformed_identity_or_classification_is_refused(registry, changes):
    with pytest.raises(ValueError):
        _install(registry, **changes)

    assert not QuestionVersion.objects.exists()


def test_the_question_may_be_named_by_the_text_of_its_uuid(registry):
    installed = _install(registry, question_public_id="5b1f6a0e-58a4-4a0f-9d7d-3f7a3f1c9a01")

    assert installed.question.public_id == uuid.UUID("5b1f6a0e-58a4-4a0f-9d7d-3f7a3f1c9a01")
