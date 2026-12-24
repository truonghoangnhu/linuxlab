"""Phase 2 backlog E15: the operator surface of the question review."""

import json
import re
from io import StringIO

import pytest
from django.core.management import CommandError, call_command

from linuxlab.assessment.models import Question, QuestionReviewEvent, QuestionVersion
from linuxlab.identity.models import Account, RoleAssignment
from linuxlab.identity.services import assign_role
from linuxlab.ops.models import OperationRecord

pytestmark = pytest.mark.django_db

Role = RoleAssignment.Role
QUESTION = {
    "name": "Liệt kê tệp",
    "type_key": "single_choice",
    "content": {
        "prompt": "Lệnh nào liệt kê tệp?",
        "options": [{"id": "a", "text": "ls"}, {"id": "b", "text": "rm"}],
    },
    "answer_key": {"correct_option_id": "a"},
    "scoring": {"max_score": 1},
    "classification": {"subject": "Tin học", "grade": "10", "topic": "T", "level": "recognition"},
}


@pytest.fixture(autouse=True)
def central(settings):
    settings.LINUXLAB_CAN_AUTHOR = True


@pytest.fixture(autouse=True)
def people(db):
    for name, role in (
        ("soan", Role.CONTENT_EDITOR),
        ("duyet", Role.EXAM_SUPERVISOR),
        ("hoc-sinh", Role.LEARNER),
    ):
        assign_role(account=Account.objects.create_user(username=name), role=role, context=None)


def _run(*args):
    out = StringIO()
    call_command("manage_central_question_review", *args, stdout=out)
    return out.getvalue()


def _file(tmp_path, data):
    path = tmp_path / "q.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return str(path)


def _create(tmp_path, **changes):
    out = _run("create", "--file", _file(tmp_path, {**QUESTION, **changes}), "--actor", "soan")
    question = re.search(r"Question: (\S+)", out).group(1)
    return ["--question", question, "--version", re.search(r"Version: (\d+)", out).group(1)]


def test_the_whole_way_from_a_file_to_the_bank(tmp_path):
    which = _create(tmp_path)
    assert Question.objects.get().name == "Liệt kê tệp"
    assert which[1] in _run("list", "--state", "draft", "--actor", "soan")
    assert "State: in_review" in _run("submit", *which, "--actor", "soan")
    assert which[1] in _run("list", "--actor", "duyet")

    shown = _run("show", *which, "--actor", "duyet")
    for expected in ("Lệnh nào liệt kê tệp?", '"correct_option_id": "a"', "submitted", "soan"):
        assert expected in shown

    assert "State: approved" in _run("approve", *which, "--actor", "duyet")
    assert QuestionVersion.objects.get().is_published
    assert which[1] not in _run("list", "--actor", "duyet")


def test_the_author_does_not_approve(tmp_path):
    which = _create(tmp_path)
    _run("submit", *which, "--actor", "soan")
    with pytest.raises(CommandError, match="not allowed"):
        _run("approve", *which, "--actor", "soan")
    assert not QuestionVersion.objects.get().is_published


def test_returned_with_a_reason_then_corrected_as_the_next_version(tmp_path):
    which = _create(tmp_path)
    _run("submit", *which, "--actor", "soan")
    _run("return", *which, "--actor", "duyet", "--reason", "Đáp án sai")
    assert "Đáp án sai" in _run("show", *which, "--actor", "soan")

    correction = {key: value for key, value in QUESTION.items() if key != "name"}
    out = _run(
        "create", "--question", which[1], "--file", _file(tmp_path, correction), "--actor", "soan"
    )
    assert "Version: 2" in out
    assert Question.objects.count() == 1


@pytest.mark.parametrize("action", ["show", "list"])
def test_questions_and_answers_are_shown_only_to_those_who_write_or_review(tmp_path, action):
    which = _create(tmp_path) if action == "show" else []
    with pytest.raises(CommandError, match="not allowed"):
        _run(action, *which, "--actor", "hoc-sinh")


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ("{", "JSON"),
        ("[]", "object"),
        ({**QUESTION, "extra": 1}, "extra"),
        ({key: value for key, value in QUESTION.items() if key != "scoring"}, "scoring"),
        ({**QUESTION, "name": " "}, "name"),
        ({**QUESTION, "name": "x" * 256}, "name"),
        ({**QUESTION, "type_key": "essay"}, "essay"),
        ({**QUESTION, "type_key": []}, "type_key"),
        ({**QUESTION, "answer_key": {"correct_option_id": "z"}}, "correct_option_id"),
    ],
)
def test_a_bad_file_stores_nothing(tmp_path, data, message):
    with pytest.raises(CommandError, match=message):
        _run("create", "--file", _file(tmp_path, data), "--actor", "soan")
    assert not Question.objects.exists()


def test_a_file_that_cannot_be_read(tmp_path):
    with pytest.raises(CommandError, match="cannot read"):
        _run("create", "--file", str(tmp_path / "missing.json"), "--actor", "soan")


def test_unknown_things_are_named(tmp_path):
    which = _create(tmp_path)
    with pytest.raises(CommandError, match="account not found"):
        _run("submit", *which, "--actor", "khong-co")
    with pytest.raises(CommandError, match="not found"):
        _run("submit", which[0], which[1], "--version", "9", "--actor", "soan")
    with pytest.raises(CommandError, match="not found"):
        _run("submit", "--question", "abc", "--version", "1", "--actor", "soan")


def test_refused_on_a_deployment_that_does_not_author(tmp_path, settings):
    settings.LINUXLAB_CAN_AUTHOR = False
    with pytest.raises(CommandError, match="deployment profile"):
        _run("create", "--file", _file(tmp_path, QUESTION), "--actor", "soan")


def test_the_run_is_traced_without_the_question(tmp_path):
    which = _create(tmp_path)
    _run("submit", *which, "--actor", "soan")
    record = OperationRecord.objects.filter(entry_point__endswith="submit").latest("pk")
    assert record.object_id == which[1]
    # The review entry names the operation it was written in (ADR-016).
    assert QuestionReviewEvent.objects.get(action="submitted").operation_id == record.operation_id
    assert "Lệnh nào" not in str(OperationRecord.objects.values_list())
