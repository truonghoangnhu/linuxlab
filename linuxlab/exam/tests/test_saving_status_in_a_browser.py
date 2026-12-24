"""E16-F01: what the candidate's exam page says about saving, in a real
browser. "Mọi câu trả lời đã được lưu." must be true whenever it is on
the screen -- not while an answer is being typed, is waiting for the
Node, or was refused.

The page's script runs in Chromium, driven by browser/saving_status.js
through Playwright for Node.js. Where `node` cannot launch Chromium that
way, these tests are skipped: the rest of the suite needs neither.
"""

import datetime
import functools
import json
import pathlib
import secrets
import shutil
import subprocess

import pytest
from django.urls import reverse
from django.utils import timezone

from linuxlab.exam.attempts import get_attempt
from linuxlab.exam.clock import release_paper
from linuxlab.exam.models import ExamAttempt, ExamSubmission, ExamWorkstation
from linuxlab.exam.responses import current_answers
from linuxlab.exam.sessions import open_session
from linuxlab.exam.tests._dossier_world import World
from linuxlab.exam.tests.test_question_types import _mixed_paper
from linuxlab.exam.workstations import token_hash

pytestmark = pytest.mark.django_db(transaction=True)

DRIVER = pathlib.Path(__file__).parent / "browser" / "saving_status.js"
ALL_SAVED = "Mọi câu trả lời đã được lưu."
REFUSED = "Có 1 câu trả lời chưa lưu được."
SETTLED_NOTES = ("", "Đã lưu")


@functools.cache
def _chromium_problem():
    if shutil.which("node") is None:
        return "node is not installed"
    probe = "require('playwright').chromium.launch().then((browser) => browser.close())"
    try:
        tried = subprocess.run(
            ["node", "-e", probe], check=False, capture_output=True, text=True, timeout=120
        )
    except subprocess.TimeoutExpired:
        return "Chromium did not start"
    return None if tried.returncode == 0 else "node cannot launch Chromium through Playwright"


@pytest.fixture(autouse=True)
def a_browser_and_a_node(settings):
    problem = _chromium_problem()
    if problem:
        pytest.skip(problem)
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = True
    settings.LINUXLAB_SYNC_ENABLED = False
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    # The browser speaks plain HTTP to the test server and says, as the
    # Node's reverse proxy does, that the candidate's side is TLS.
    settings.SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")


@pytest.fixture
def world():
    world = World(paper=_mixed_paper())
    open_session(world.session, actor=world.invigilator)
    release_paper(world.session, actor=world.invigilator)
    return world


@pytest.fixture
def play(live_server, settings, world):
    """Play one scenario of the driver as candidate 001 and return what
    it saw. `at` maps the name of a pause to what the test does there."""
    settings.CSRF_TRUSTED_ORIGINS = [live_server.url]
    token = secrets.token_urlsafe(32)
    ExamWorkstation.objects.create(
        label="M01", token_hash=token_hash(token), registered_at=timezone.now()
    )
    plan = {
        "base": live_server.url,
        "check_in": reverse("exam-check-in", kwargs={"session_public_id": world.session.public_id}),
        "workstation_token": token,
        "candidate_number": "001",
        "access_code": world.codes["001"],
    }

    def play(scenario, at=None):
        driver = subprocess.Popen(
            ["node", str(DRIVER), json.dumps({**plan, "scenario": scenario})],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        seen = None
        try:
            for line in driver.stdout:
                message = json.loads(line)
                if "pause" in message:
                    (at or {}).get(message["pause"], lambda: None)()
                    driver.stdin.write("go\n")
                    driver.stdin.flush()
                else:
                    seen = message["done"]
            driver.wait(timeout=60)
        finally:
            driver.kill()
        assert seen is not None, driver.stderr.read()
        assert seen["errors"] == []
        _never_said_saved_when_it_was_not(seen["history"])
        return seen

    return play


def _never_said_saved_when_it_was_not(history):
    """Whenever the page said that every answer is saved, no question's
    own note said anything else."""
    assert history, "the page never showed a save status"
    for moment in history:
        if moment["status"] == ALL_SAVED:
            unsettled = {
                kind: note for kind, note in moment["notes"].items() if note not in SETTLED_NOTES
            }
            assert unsettled == {}, moment


def _answer(world, type_key):
    return current_answers(world.attempt("001")).get(world.key[type_key])


def test_a_refused_number_is_not_reported_as_saved(play, world):
    def nothing_was_stored():
        assert _answer(world, "numeric") is None

    seen = play("refused_then_put_right", at={"refused": nothing_was_stored})

    assert ALL_SAVED not in seen["refused"]
    assert REFUSED in seen["refused"]
    assert "Không lưu được" in seen["refused"]
    assert seen["put_right"] == ALL_SAVED
    assert _answer(world, "numeric") == {"answer_number": "7213,5"}


def test_a_refused_number_does_not_take_the_place_of_the_one_saved_before(play, world):
    def the_saved_number_stands():
        assert _answer(world, "numeric") == {"answer_number": "7213,5"}

    seen = play("refused_after_a_saved_answer", at={"refused": the_saved_number_stands})

    assert ALL_SAVED not in seen["refused"]
    assert REFUSED in seen["refused"]
    assert "đã lưu trước đó vẫn được giữ" in seen["refused_note"]
    assert seen["shown_after_reload"] == "7213,5"


def test_nothing_is_reported_as_saved_while_an_answer_is_being_typed(play, world):
    seen = play("typing")

    assert seen["typing"] == "Đang nhập câu trả lời…"
    assert seen["typing_note"] == "Đang viết…"
    assert seen["history"][-1]["status"] == ALL_SAVED
    assert _answer(world, "short_answer") == {"answer_text": "khoa"}


def test_an_answer_that_waits_for_the_node_is_sent_again_and_only_then_reported_saved(
    play, world
):
    def not_stored_yet():
        assert _answer(world, "single_choice") is None

    seen = play("offline_then_sent_again", at={"unreachable": not_stored_yet})

    assert ALL_SAVED not in seen["unreachable"]
    assert "1 câu trả lời đang chờ kết nối để lưu" in seen["unreachable"]
    assert seen["history"][-1]["status"] == ALL_SAVED
    assert _answer(world, "single_choice") == {"selected_option_id": "b"}


def test_several_answers_in_different_states_at_once(play, world):
    seen = play("several_at_once")

    for said in (seen["all_three"], seen["only_the_refused_is_left"]):
        assert ALL_SAVED not in said
        assert REFUSED in said
    assert "Chưa nối được tới máy chủ" in seen["all_three"]
    assert "Chưa nối được" not in seen["only_the_refused_is_left"]
    assert "Đang" not in seen["only_the_refused_is_left"]
    assert seen["history"][-1]["status"] == ALL_SAVED
    assert _answer(world, "numeric") == {"answer_number": "7"}
    assert _answer(world, "true_false") == {"selected_value": False}
    assert _answer(world, "short_answer") == {"answer_text": "khoa"}


def test_handing_in_waits_for_saves_warns_about_a_refused_answer_and_seals_the_last_one_taken(
    play, world
):
    seen = play("hand_in")

    assert "Còn 1 câu trả lời chưa lưu xong" in seen["held_back"]
    assert seen["dialogs_while_held_back"] == 0
    assert "Mọi câu trả lời" not in seen["held_back"]
    assert seen["still_at_work"] is True
    assert ALL_SAVED not in seen["before_handing_in"]
    assert REFUSED in seen["before_handing_in"]
    assert len(seen["dialogs"]) == 2
    assert all("Có 1 câu" in question for question in seen["dialogs"])
    assert "niêm phong" in seen["end"]
    attempt = get_attempt(world.attempt("001").candidate)
    assert attempt.state == ExamAttempt.State.ENDED
    assert ExamSubmission.objects.filter(attempt=attempt).exists()
    assert _answer(world, "numeric") == {"answer_number": "7213,5"}
    assert _answer(world, "single_choice") == {"selected_option_id": "b"}


def test_when_the_time_is_up_the_last_answer_taken_is_the_one_sealed(play, world, monkeypatch):
    real_now = timezone.now

    def end_the_time():
        # The Node's clock jumps past the deadline; the page learns of it
        # the next time it asks for its status.
        monkeypatch.setattr(timezone, "now", lambda: real_now() + datetime.timedelta(hours=2))

    seen = play("time_up", at={"refused": end_the_time})

    assert ALL_SAVED not in seen["refused"]
    assert "Đã hết giờ làm bài" in seen["end"]
    assert _answer(world, "numeric") == {"answer_number": "7213,5"}
    assert ExamSubmission.objects.filter(attempt=world.attempt("001")).exists()
