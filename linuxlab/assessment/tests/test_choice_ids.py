"""Phase 2 backlog E6, assessment half: a question type says which of its
choices may be put in another order, so the exam engine can give each
candidate a different order without reading question content itself.
"""

import pytest
from django.core.exceptions import ObjectDoesNotExist

from linuxlab.assessment.providers import SingleChoiceProvider
from linuxlab.assessment.registry import QuestionRegistry
from linuxlab.assessment.services import (
    create_question,
    create_question_version,
    publish_question_version,
    question_choice_ids,
)

CONTENT = {
    "prompt": "Which command lists files?",
    "options": [
        {"id": "a", "text": "ls"},
        {"id": "b", "text": "rm"},
        {"id": "c", "text": "cp"},
        {"id": "d", "text": "mv"},
    ],
}


@pytest.fixture
def registry():
    reg = QuestionRegistry()
    reg.register(SingleChoiceProvider())
    return reg


def test_single_choice_names_its_options_in_authored_order():
    assert SingleChoiceProvider().choice_ids(CONTENT) == ["a", "b", "c", "d"]


@pytest.mark.django_db
def test_choice_ids_of_a_published_question_version(registry):
    question = create_question(name="q")
    version = publish_question_version(
        create_question_version(
            question, "single_choice", CONTENT, {"correct_option_id": "a"}, {"max_score": 1}
        ),
        registry,
    )

    assert question_choice_ids(question.public_id, version.version, registry) == ["a", "b", "c", "d"]


@pytest.mark.django_db
def test_choice_ids_are_given_for_published_versions_only(registry):
    question = create_question(name="q")
    create_question_version(
        question, "single_choice", CONTENT, {"correct_option_id": "a"}, {"max_score": 1}
    )

    with pytest.raises(ObjectDoesNotExist):
        question_choice_ids(question.public_id, 1, registry)
