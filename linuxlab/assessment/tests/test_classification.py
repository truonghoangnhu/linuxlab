"""Phase 2 backlog E1 (ADR-017 section 2, requirement R01): a question
version carries its classification -- subject, grade, topic, required
outcome, level -- and published versions can be found by it.

Classification is part of the immutable version: changing it means a new
version, and the old one stays exactly as it was.
"""

import itertools

import pytest

from linuxlab.assessment.models import QuestionVersion
from linuxlab.assessment.providers import SingleChoiceProvider
from linuxlab.assessment.registry import QuestionRegistry
from linuxlab.assessment.services import (
    QUESTION_LEVELS,
    create_question,
    create_question_version,
    find_question_versions,
    publish_question_version,
)

pytestmark = pytest.mark.django_db

CONTENT = {
    "prompt": "Which command lists files?",
    "options": [{"id": "a", "text": "ls"}, {"id": "b", "text": "rm"}],
}
ANSWER_KEY = {"correct_option_id": "a"}
SCORING = {"max_score": 1}
FULL = {
    "subject": "Tin học",
    "grade": "10",
    "topic": "Hệ điều hành",
    "outcome": "Sử dụng được lệnh liệt kê tệp",
    "level": "recognition",
}


@pytest.fixture
def registry():
    reg = QuestionRegistry()
    reg.register(SingleChoiceProvider())
    return reg


def _version(question=None, classification=None, name="q"):
    question = question or create_question(name=name)
    return create_question_version(
        question, "single_choice", CONTENT, ANSWER_KEY, SCORING, classification=classification
    )


def _published(registry, classification=None, question=None, name="q"):
    return publish_question_version(_version(question, classification, name), registry)


def _classification_of(version):
    row = QuestionVersion.objects.get(pk=version.pk)
    return {name: getattr(row, name) for name in ("subject", "grade", "topic", "outcome", "level")}


# --- storing ------------------------------------------------------------


def test_a_version_stores_its_classification():
    assert _classification_of(_version(classification=FULL)) == FULL


def test_a_version_without_classification_is_unclassified():
    assert _classification_of(_version()) == {
        "subject": "",
        "grade": "",
        "topic": "",
        "outcome": "",
        "level": "",
    }


def test_a_partial_classification_leaves_the_rest_empty():
    stored = _classification_of(_version(classification={"topic": "Mạng máy tính", "level": "application"}))
    assert stored == {"subject": "", "grade": "", "topic": "Mạng máy tính", "outcome": "", "level": "application"}


def test_surrounding_whitespace_is_not_part_of_a_value():
    stored = _classification_of(_version(classification={"topic": "  Hệ điều hành \n"}))
    assert stored["topic"] == "Hệ điều hành"


def test_the_levels_are_the_four_agreed_codes():
    assert QUESTION_LEVELS == ("recognition", "comprehension", "application", "high_application")


@pytest.mark.parametrize(
    "classification",
    [
        {"difficulty": "hard"},  # not a classification attribute
        {"topic": 7},  # not text
        {"level": "expert"},  # not one of the levels
        {"topic": "x" * 201},  # too long
        ["topic", "level"],  # not a mapping
    ],
)
def test_an_invalid_classification_creates_no_version(classification):
    question = create_question(name="q")
    with pytest.raises(ValueError):
        _version(question, classification)
    assert not QuestionVersion.objects.filter(question=question).exists()


# --- immutability -------------------------------------------------------


def test_the_classification_of_a_published_version_cannot_change(registry):
    published = _published(registry, FULL)
    published.topic = "Chủ đề khác"
    with pytest.raises(ValueError):
        published.save()
    assert _classification_of(published) == FULL


def test_reclassifying_creates_a_new_version_and_leaves_the_old_one_untouched(registry):
    question = create_question(name="q")
    first = _published(registry, FULL, question)
    second = _published(registry, {**FULL, "topic": "Mạng máy tính"}, question)

    assert (first.version, second.version) == (1, 2)
    assert _classification_of(first) == FULL
    assert _classification_of(second)["topic"] == "Mạng máy tính"


# --- finding ------------------------------------------------------------


def test_forty_questions_in_two_topics_and_four_levels_are_found_by_every_combination(registry):
    topics = ("Hệ điều hành", "Mạng máy tính")
    expected = {}
    for topic, level in itertools.product(topics, QUESTION_LEVELS):
        expected[topic, level] = {
            _published(registry, {"topic": topic, "level": level}, name=f"{topic}/{level}/{index}").pk
            for index in range(5)
        }
    assert sum(len(pks) for pks in expected.values()) == 40

    for (topic, level), pks in expected.items():
        assert {v.pk for v in find_question_versions(topic=topic, level=level)} == pks
    for topic in topics:
        assert len(find_question_versions(topic=topic)) == 20
    for level in QUESTION_LEVELS:
        assert len(find_question_versions(level=level)) == 10
    assert len(find_question_versions()) == 40


def test_every_attribute_narrows_the_search(registry):
    wanted = _published(registry, FULL)
    for attribute, other in (
        ("subject", "Toán"),
        ("grade", "11"),
        ("topic", "Mạng máy tính"),
        ("outcome", "Khác"),
        ("level", "application"),
    ):
        _published(registry, {**FULL, attribute: other})
    assert [v.pk for v in find_question_versions(**FULL)] == [wanted.pk]


def test_an_unpublished_version_is_not_found(registry):
    _version(classification=FULL)
    assert find_question_versions(topic=FULL["topic"]) == []


def test_a_question_is_found_under_its_latest_published_classification_only(registry):
    question = create_question(name="q")
    first = _published(registry, FULL, question)
    draft = _version(question, {**FULL, "topic": "Mạng máy tính"})

    # The reclassified version is still a draft: the published one stands.
    assert [v.pk for v in find_question_versions(topic="Hệ điều hành")] == [first.pk]
    assert find_question_versions(topic="Mạng máy tính") == []

    second = publish_question_version(draft, registry)
    assert find_question_versions(topic="Hệ điều hành") == []
    assert [v.pk for v in find_question_versions(topic="Mạng máy tính")] == [second.pk]


def test_results_come_in_a_stable_order(registry):
    created = [_published(registry, {"topic": "Hệ điều hành"}, name=f"q{index}") for index in range(4)]
    assert [v.pk for v in find_question_versions(topic="Hệ điều hành")] == [v.pk for v in created]


def test_an_unknown_search_attribute_or_level_is_refused():
    with pytest.raises(TypeError):
        find_question_versions(difficulty="hard")
    with pytest.raises(ValueError):
        find_question_versions(level="expert")
