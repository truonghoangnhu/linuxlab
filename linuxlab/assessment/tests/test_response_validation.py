"""Phase 2 backlog E8, assessment half: a question type says whether a
response is well formed, so the exam engine can refuse a malformed save
without reading question content -- and without learning the answer.
"""

import pytest
from django.core.exceptions import ObjectDoesNotExist

from linuxlab.assessment.providers import SingleChoiceProvider
from linuxlab.assessment.registry import QuestionRegistry
from linuxlab.assessment.services import (
    create_question,
    create_question_version,
    publish_question_version,
    validate_question_response,
)

CONTENT = {
    "prompt": "Which command lists files?",
    "options": [{"id": "a", "text": "ls"}, {"id": "b", "text": "rm"}],
}


@pytest.fixture
def registry():
    reg = QuestionRegistry()
    reg.register(SingleChoiceProvider())
    return reg


def test_single_choice_accepts_one_of_its_options_right_or_wrong():
    provider = SingleChoiceProvider()

    provider.validate_response(CONTENT, {"selected_option_id": "a"})
    provider.validate_response(CONTENT, {"selected_option_id": "b"})


@pytest.mark.parametrize(
    "response",
    [
        None,
        "a",
        ["a"],
        {},
        {"selected_option_id": "z"},
        {"selected_option_id": 1},
        {"selected_option_id": None},
        {"selected_option_id": "a", "correct": True},
    ],
)
def test_single_choice_refuses_anything_else(response):
    with pytest.raises(ValueError, match="response"):
        SingleChoiceProvider().validate_response(CONTENT, response)


@pytest.mark.django_db
def test_a_response_is_checked_against_a_published_question_version(registry):
    question = create_question(name="q")
    version = publish_question_version(
        create_question_version(
            question, "single_choice", CONTENT, {"correct_option_id": "a"}, {"max_score": 1}
        ),
        registry,
    )

    validate_question_response(question.public_id, version.version, {"selected_option_id": "b"}, registry)
    with pytest.raises(ValueError, match="response"):
        validate_question_response(question.public_id, version.version, {"selected_option_id": "z"}, registry)


@pytest.mark.django_db
def test_a_response_to_an_unpublished_version_is_not_checked(registry):
    question = create_question(name="q")
    create_question_version(
        question, "single_choice", CONTENT, {"correct_option_id": "a"}, {"max_score": 1}
    )

    with pytest.raises(ObjectDoesNotExist):
        validate_question_response(question.public_id, 1, {"selected_option_id": "a"}, registry)
