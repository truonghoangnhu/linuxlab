"""Phase 2 backlog E15: the operator surface of the paper review."""

import re
from io import StringIO

import pytest
from django.core.management import CommandError, call_command

from linuxlab.exam.services import create_exam
from linuxlab.exam.tests.test_paper_review import (  # noqa: F401 -- fixtures
    approver,
    reviewed_bank,
    teacher,
    unreviewed_bank,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def central(settings):
    settings.LINUXLAB_CAN_PLAN_EXAMS = True


def _run(*args):
    out = StringIO()
    call_command("manage_central_exam_review", *args, stdout=out)
    return out.getvalue()


def _draw(bank, actor="giao-vien"):
    exam = create_exam(name="Giữa kỳ")
    out = _run(
        "draw", "--exam", str(exam.public_id), "--blueprint", str(bank.public_id),
        "--duration-minutes", "45", "--seed", "de-01", "--actor", actor,
    )  # fmt: skip
    assert "Seed: de-01" in out
    return ["--exam", str(exam.public_id), "--version", re.search(r"Version: (\d+)", out).group(1)]


def test_the_whole_way_of_a_paper(teacher, approver, reviewed_bank):  # noqa: F811
    which = _draw(reviewed_bank)
    assert "State: in_review" in _run("submit", *which, "--actor", "giao-vien")
    assert which[1] in _run("list", "--actor", "lanh-dao")
    shown = _run("show", *which, "--actor", "lanh-dao")
    assert "2 questions, 0 not approved" in shown
    assert "submitted" in shown
    assert "giao-vien" in shown
    assert "State: approved" in _run("approve", *which, "--actor", "lanh-dao")
    assert which[1] not in _run("list", "--actor", "lanh-dao")


def test_refusals_are_told_and_change_nothing(teacher, approver, unreviewed_bank):  # noqa: F811
    which = _draw(unreviewed_bank)
    _run("submit", *which, "--actor", "giao-vien")
    with pytest.raises(CommandError, match="not allowed"):
        _run("approve", *which, "--actor", "giao-vien")
    with pytest.raises(CommandError, match="2 questions"):
        _run("approve", *which, "--actor", "lanh-dao")
    assert "2 questions, 2 not approved" in _run("show", *which, "--actor", "lanh-dao")
    assert "State: returned" in _run(
        "return", *which, "--actor", "lanh-dao", "--reason", "Câu hỏi chưa duyệt"
    )
    assert "Câu hỏi chưa duyệt" in _run("show", *which, "--actor", "giao-vien")


def test_unknown_things_are_named(teacher, reviewed_bank, django_user_model):  # noqa: F811
    which = _draw(reviewed_bank)
    django_user_model.objects.create_user(username="nguoi-la")
    with pytest.raises(CommandError, match="not allowed"):
        _run("show", *which, "--actor", "nguoi-la")
    with pytest.raises(CommandError, match="not allowed"):
        _run("list", "--actor", "nguoi-la")
    with pytest.raises(CommandError, match="account not found"):
        _run("submit", *which, "--actor", "khong-co")
    with pytest.raises(CommandError, match="not found"):
        _run("submit", "--exam", "abc", "--version", "1", "--actor", "giao-vien")
    with pytest.raises(CommandError, match="not found"):
        _run("draw", "--exam", which[1], "--blueprint", which[1],
             "--duration-minutes", "45", "--actor", "giao-vien")  # fmt: skip


def test_refused_on_a_deployment_that_does_not_plan_exams(settings):
    settings.LINUXLAB_CAN_PLAN_EXAMS = False
    with pytest.raises(CommandError, match="deployment profile"):
        _run("list", "--actor", "x")
