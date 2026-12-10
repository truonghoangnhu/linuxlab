"""Phase 2 backlog E9, assessment half: grading one response to one
published question version. The exam engine grades sealed answers through
this function and never reads an answer key itself (ADR-017 point 2).
"""

import pytest
from django.core.exceptions import ObjectDoesNotExist

from linuxlab.assessment.providers import SingleChoiceProvider
from linuxlab.assessment.registry import QuestionRegistry
from linuxlab.assessment.services import (
    create_question,
    create_question_version,
    grade_question_response,
    publish_question_version,
)

pytestmark = pytest.mark.django_db

CONTENT = {
    "prompt": "Which command lists files?",
    "options": [{"id": "a", "text": "ls"}, {"id": "b", "text": "rm"}],
}


@pytest.fixture
def registry():
    reg = QuestionRegistry()
    reg.register(SingleChoiceProvider())
    return reg


def _published(question, correct, registry):
    return publish_question_version(
        create_question_version(
            question, "single_choice", CONTENT, {"correct_option_id": correct}, {"max_score": 1}
        ),
        registry,
    )


def test_a_response_is_graded_by_the_key_of_exactly_that_version(registry):
    question = create_question(name="q")
    first = _published(question, "a", registry)
    corrected = _published(question, "b", registry)
    response = {"selected_option_id": "a"}

    assert grade_question_response(question.public_id, first.version, response, registry) == {
        "correct": True,
        "score": 1,
        "max_score": 1,
    }
    assert grade_question_response(question.public_id, corrected.version, response, registry) == {
        "correct": False,
        "score": 0,
        "max_score": 1,
    }


def test_the_outcome_does_not_carry_the_key(registry):
    question = create_question(name="q")
    version = _published(question, "a", registry)

    outcome = grade_question_response(
        question.public_id, version.version, {"selected_option_id": "b"}, registry
    )

    assert set(outcome) == {"correct", "score", "max_score"}


def test_only_a_published_version_grades(registry):
    question = create_question(name="q")
    create_question_version(
        question, "single_choice", CONTENT, {"correct_option_id": "a"}, {"max_score": 1}
    )

    with pytest.raises(ObjectDoesNotExist):
        grade_question_response(question.public_id, 1, {"selected_option_id": "a"}, registry)
