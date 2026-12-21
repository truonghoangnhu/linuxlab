"""Phase 2 backlog E13 (ADR-017 points 2 and 9; requirement R43): a
published question version as an archive record, and grading from such a
record with no database -- what lets a session dossier rebuild a paper
and compute a score again years later.
"""

import copy
import uuid

import pytest

from linuxlab.assessment.archive import (
    archive_question_version,
    archived_choice_ids,
    archived_learner_payload,
    check_archived_question,
    grade_archived_response,
)
from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.models import QuestionVersion
from linuxlab.assessment.services import (
    create_question,
    create_question_version,
    grade_question_response,
    publish_question_version,
)

OPTIONS = [{"id": letter, "text": f"phương án {letter}"} for letter in "abcd"]


@pytest.fixture
def registry():
    return build_default_question_registry()


@pytest.fixture
def published(db, registry):
    version = create_question_version(
        create_question(name="q"),
        "single_choice",
        {"prompt": "Lệnh nào liệt kê tệp?", "options": OPTIONS},
        {"correct_option_id": "b"},
        {"max_score": 1},
        classification={"subject": "Tin học", "grade": "10", "topic": "T", "level": "recognition"},
    )
    return publish_question_version(version, registry)


@pytest.fixture
def record(published):
    return archive_question_version(str(published.question.public_id), published.version)


def test_the_record_is_the_whole_published_version(published, record):
    assert record == {
        "question_public_id": str(published.question.public_id),
        "version": 1,
        "type_key": "single_choice",
        "content": {"prompt": "Lệnh nào liệt kê tệp?", "options": OPTIONS},
        "answer_key": {"correct_option_id": "b"},
        "scoring": {"max_score": 1},
        "classification": {
            "subject": "Tin học",
            "grade": "10",
            "topic": "T",
            "outcome": "",
            "level": "recognition",
        },
    }


def test_the_record_does_not_share_state_with_the_stored_version(published, record):
    record["content"]["options"].append({"id": "e", "text": "x"})

    again = archive_question_version(str(published.question.public_id), published.version)
    assert len(again["content"]["options"]) == 4


@pytest.mark.django_db
def test_only_a_published_version_is_archived(registry):
    draft = create_question_version(
        create_question(name="q"),
        "single_choice",
        {"prompt": "?", "options": OPTIONS},
        {"correct_option_id": "a"},
        {"max_score": 1},
    )

    with pytest.raises(QuestionVersion.DoesNotExist):
        archive_question_version(str(draft.question.public_id), draft.version)
    with pytest.raises(QuestionVersion.DoesNotExist):
        archive_question_version(str(uuid.uuid4()), 1)


def test_grading_from_the_record_needs_no_database_and_agrees_with_the_database(
    published, record, registry, django_db_blocker
):
    question = str(published.question.public_id)
    from_database = {
        option: grade_question_response(question, 1, {"selected_option_id": option}, registry)
        for option in "abcd"
    }

    with django_db_blocker.block():
        check_archived_question(record, registry)
        from_record = {
            option: grade_archived_response(record, {"selected_option_id": option}, registry)
            for option in "abcd"
        }
        assert archived_choice_ids(record, registry) == ["a", "b", "c", "d"]

    assert from_record == from_database
    assert from_record["b"]["correct"] is True
    assert from_record["a"]["correct"] is False


def test_the_learner_view_of_a_record_holds_no_answer_key(record, registry, django_db_blocker):
    with django_db_blocker.block():
        payload = archived_learner_payload(record, registry)

    assert payload == {
        "type": "single_choice",
        "prompt": "Lệnh nào liệt kê tệp?",
        "options": OPTIONS,
    }
    assert "correct" not in repr(payload)


def test_a_malformed_response_is_refused_not_graded(record, registry):
    for response in ({"selected_option_id": "z"}, {"selected": "a"}, "a", None):
        with pytest.raises(ValueError):
            grade_archived_response(record, response, registry)


def _without(record, key):
    changed = copy.deepcopy(record)
    del changed[key]
    return changed


def _with(record, **changes):
    changed = copy.deepcopy(record)
    changed.update(changes)
    return changed


@pytest.mark.parametrize(
    "change",
    [
        lambda record: "text",
        lambda record: _without(record, "answer_key"),
        lambda record: _without(record, "classification"),
        lambda record: _with(record, extra=1),
        lambda record: _with(record, question_public_id="not-a-uuid"),
        lambda record: _with(record, question_public_id=7),
        lambda record: _with(record, version=0),
        lambda record: _with(record, version=True),
        lambda record: _with(record, version="1"),
        lambda record: _with(record, type_key="essay"),
        lambda record: _with(record, type_key=3),
        lambda record: _with(record, answer_key={"correct_option_id": "z"}),
        lambda record: _with(record, content={"prompt": "?"}),
        lambda record: _with(record, classification={"subject": "Tin học"}),
        lambda record: _with(record, classification="Tin học"),
    ],
)
def test_a_record_that_is_not_a_question_version_is_refused(record, registry, change):
    with pytest.raises(ValueError):
        check_archived_question(change(record), registry)
