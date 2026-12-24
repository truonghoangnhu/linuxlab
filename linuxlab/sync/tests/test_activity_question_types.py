"""Phase 2 backlog E16 (requirement R02): a learning quiz with every
question type, on the Node -- the shared question types reach it too, so
its pages show an input for each and grade what is sent. No key is on a
page."""

import re

import pytest
from django.test import Client, override_settings

from linuxlab.learning.models import Result
from linuxlab.sync.services import activate_package

from .conftest import build_quiz_world
from .test_activity_views import (
    _NODE_SETTINGS,
    _attempt_submit_url,
    _attempt_url,
    _landing_url,
    _stage,
    _start_attempt,
)

pytestmark = pytest.mark.django_db(transaction=True)

OPTIONS = [{"id": letter, "text": f"option {letter}"} for letter in "abc"]
STATEMENTS = [{"id": letter, "text": f"statement {letter}"} for letter in "abcd"]
# type -> (content, answer key, scoring, inputs on the page, a right answer)
QUESTIONS = {
    "multiple_choice": (
        {"prompt": "Pick all", "options": OPTIONS},
        {"correct_option_ids": ["a", "b"]},
        {"max_score": 1},
        ["checkbox"] * 3,
        {"selected_option_ids": ["b", "a"]},
    ),
    "true_false": (
        {"prompt": "Is it so"},
        {"correct_value": False},
        {"max_score": 1},
        ["radio"] * 2,
        {"selected_value": False},
    ),
    "true_false_four": (
        {"prompt": "Judge", "statements": STATEMENTS},
        {"correct_values": {"a": True, "b": True, "c": False, "d": False}},
        {"max_score": 4, "score_by_right_statements": [0, 1, 2, 3, 4]},
        ["radio"] * 8,
        {"selected_values": {"a": True, "b": True, "c": False, "d": False}},
    ),
    "short_answer": (
        {"prompt": "Name it"},
        {"accepted_answers": ["SECRETWORD"]},
        {"max_score": 1, "case_sensitive": False},
        ["text"],
        {"answer_text": "secretword"},
    ),
    "numeric": (
        {"prompt": "How many"},
        {"value": "7213.5", "tolerance": "0"},
        {"max_score": 1},
        ["text"],
        {"answer_number": "7213,5"},
    ),
}


@pytest.mark.parametrize("type_key", sorted(QUESTIONS))
@override_settings(**_NODE_SETTINGS)
def test_a_quiz_shows_and_grades_every_question_type(type_key, keypair):
    content, answer_key, scoring, inputs, right = QUESTIONS[type_key]
    world = build_quiz_world(type_key, content, answer_key, scoring)
    activate_package(_stage(world, *keypair))
    client = Client()
    attempt = _start_attempt(client, world)

    landing = client.get(_landing_url(world)).content.decode()
    page = client.get(_attempt_url(attempt)).content.decode()

    form = re.search(r"<fieldset.*</fieldset>", page, re.DOTALL).group(0)
    assert f'data-question-type="{type_key}"' in form
    assert re.findall(r'\stype="(\w+)"', form) == inputs
    for text in (landing, page):
        assert content["prompt"] in text
        for part in (*content.get("options", []), *content.get("statements", [])):
            assert part["text"] in text
        for forbidden in ("correct_", "accepted_answers", "SECRETWORD", "7213", "max_score"):
            assert forbidden not in text

    response = client.post(
        _attempt_submit_url(attempt),
        {
            "responses": [
                {
                    "question_public_id": str(world["question"].public_id),
                    "question_version": world["question_version"].version,
                    **right,
                }
            ]
        },
        content_type="application/json",
    )

    assert response.status_code == 200, response.content
    assert Result.objects.get().score == scoring["max_score"]


# E16-F02: the same words on the quiz page and on the exam page
# (linuxlab/exam/tests/test_question_types.py holds the same sentences).
GUIDANCE = {
    "multiple_choice": [
        "Em chọn tất cả các phương án đúng.",
        "Câu này chỉ được điểm khi em chọn đủ các phương án đúng và không chọn phương án nào khác.",
    ],
    "numeric": [
        "Dùng dấu phẩy hoặc dấu chấm để viết phần thập phân.",
        "Không dùng dấu phân cách hàng nghìn.",
        "Ví dụ: một nghìn viết 1000, một phẩy năm viết 1,5 hoặc 1.5; viết 1.000 sẽ được hiểu là 1.",
    ],
}


def _quiz_page(type_key, keypair):
    content, answer_key, scoring, _inputs, _right = QUESTIONS[type_key]
    world = build_quiz_world(type_key, content, answer_key, scoring)
    activate_package(_stage(world, *keypair))
    client = Client()
    attempt = _start_attempt(client, world)
    page = " ".join(client.get(_attempt_url(attempt)).content.decode().split())
    return world, client, attempt, page


@pytest.mark.parametrize("type_key", sorted(QUESTIONS))
@override_settings(**_NODE_SETTINGS)
def test_the_quiz_page_says_how_a_question_is_answered_and_graded(type_key, keypair):
    _world, _client, _attempt, page = _quiz_page(type_key, keypair)

    for sentence in GUIDANCE.get(type_key, []):
        assert sentence in page
    assert page.count("data-guidance=") == (1 if type_key in GUIDANCE else 0)
    assert (f'data-guidance="{type_key}"' in page) == (type_key in GUIDANCE)


@pytest.mark.parametrize("written", ["bảy", "1.000,50", "1,000.50", "1 000"])
@override_settings(**_NODE_SETTINGS)
def test_what_is_not_a_number_earns_nothing_in_a_quiz_and_its_page_says_so(written, keypair):
    world, client, attempt, page = _quiz_page("numeric", keypair)
    assert "Nội dung không phải là một số được tính là trả lời sai." in page

    response = client.post(
        _attempt_submit_url(attempt),
        {
            "responses": [
                {
                    "question_public_id": str(world["question"].public_id),
                    "question_version": world["question_version"].version,
                    "answer_number": written,
                }
            ]
        },
        content_type="application/json",
    )

    assert response.status_code == 200, response.content
    assert Result.objects.get().score == 0
