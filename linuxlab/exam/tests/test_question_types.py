"""Phase 2 backlog E16 (requirement R02): an exam paper with every
question type, from the candidate's page to the sealed score, to Central
and to the dossier. All data is synthetic.
"""

import copy
import io
import json
import re
import uuid

import pytest
from django.core.management import call_command
from django.urls import reverse

from linuxlab.assessment.blueprints import create_blueprint
from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.services import (
    create_question,
    create_question_version,
    publish_question_version,
    validate_question_response,
)
from linuxlab.exam import results
from linuxlab.exam.attempts import hand_in_attempt
from linuxlab.exam.clock import candidate_paper, choices_in_order, release_paper
from linuxlab.exam.dossier import export_session_dossier
from linuxlab.exam.dossier_reader import read_dossier, rebuild_candidate, verify_dossier
from linuxlab.exam.grading import current_grading
from linuxlab.exam.models import ExamReceivedSubmission
from linuxlab.exam.responses import SaveRefused, current_answers, save_response
from linuxlab.exam.services import create_exam, freeze_exam_version
from linuxlab.exam.sessions import open_session
from linuxlab.exam.tests._dossier_world import (
    NODE_ID,
    World,
    make_paper,
    new_signing_key,
    private_pem,
    raw_public,
)
from linuxlab.ops.tests._world import HttpBridgeTransport
from linuxlab.sync.authentication import issue_node_registration
from linuxlab.sync.models import InboxMessage, OutboxMessage
from linuxlab.sync.outbox import flush_outbox
from linuxlab.sync.registry import get_sync_event_contract

pytestmark = pytest.mark.django_db(transaction=True)

EVENT_TYPE = "exam.submission.sealed"
OPTIONS = [{"id": letter, "text": f"phương án {letter}"} for letter in "abcd"]
STATEMENTS = [{"id": f"s{n}", "text": f"phát biểu {n}"} for n in range(1, 5)]
ONE = {"max_score": 1}

# type -> (content, answer key, scoring)
QUESTIONS = {
    "single_choice": (
        {"prompt": "Câu một lựa chọn?", "options": OPTIONS},
        {"correct_option_id": "b"},
        ONE,
    ),
    "multiple_choice": (
        {"prompt": "Câu nhiều lựa chọn?", "options": OPTIONS},
        {"correct_option_ids": ["a", "c"]},
        ONE,
    ),
    "true_false": ({"prompt": "Câu đúng sai."}, {"correct_value": False}, ONE),
    "true_false_four": (
        {"prompt": "Câu bốn ý.", "statements": STATEMENTS},
        {"correct_values": {"s1": True, "s2": False, "s3": True, "s4": False}},
        {"max_score": 20, "score_by_right_statements": [0, 2, 5, 10, 20]},
    ),
    "short_answer": (
        {"prompt": "Câu trả lời ngắn?"},
        {"accepted_answers": ["KHOA-BI-MAT"]},
        {"max_score": 1, "case_sensitive": False},
    ),
    "numeric": (
        {"prompt": "Câu số?"},
        {"value": "7213.5", "tolerance": "0.25"},
        ONE,
    ),
}
# Every question is worth 1 point; these earn 1, 1, 1, 0.5, 0 and 1.
ANSWERS = {
    "single_choice": {"selected_option_id": "b"},
    "multiple_choice": {"selected_option_ids": ["c", "a"]},
    "true_false": {"selected_value": False},
    "true_false_four": {"selected_values": {"s1": True, "s2": False, "s3": True, "s4": True}},
    "short_answer": {"answer_text": 'rm "x" <b>'},
    "numeric": {"answer_number": "7213,5"},
}


@pytest.fixture(autouse=True)
def node_and_central(settings):
    settings.LINUXLAB_PROFILE = "node"
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = True
    settings.LINUXLAB_CAN_RUN_SYNC_WORKER = True
    settings.LINUXLAB_SYNC_ENABLED = True
    settings.LINUXLAB_NODE_ID = str(NODE_ID)
    settings.LINUXLAB_SYNC_SECRET = "synthetic-test-secret"
    settings.LINUXLAB_CENTRAL_URL = "https://central.example.org"
    settings.LINUXLAB_CAN_RECEIVE_SYNC_EVENTS = True
    settings.LINUXLAB_CAN_PLAN_EXAMS = True
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


def _mixed_paper():
    """A frozen paper with one question of every type, 1 point each, and
    question type -> question public_id (text)."""
    registry = build_default_question_registry()
    by_type = {}
    for type_key, (content, answer_key, scoring) in QUESTIONS.items():
        question = create_question(name=type_key)
        publish_question_version(
            create_question_version(
                question,
                type_key,
                content,
                answer_key,
                scoring,
                classification={
                    "subject": "Tin học",
                    "grade": "10",
                    "topic": type_key,
                    "level": "recognition",
                },
            ),
            registry,
        )
        by_type[type_key] = str(question.public_id)
    blueprint = create_blueprint(
        name="m",
        subject="Tin học",
        grade="10",
        cells=[
            {"topic": type_key, "level": "recognition", "count": 1, "points_each": "1"}
            for type_key in QUESTIONS
        ],
    )
    exam_version = freeze_exam_version(
        create_exam(name="Đề đủ loại câu"),
        blueprint_public_id=blueprint.public_id,
        duration_minutes=45,
        seed="de-01",
    )
    return exam_version, by_type


@pytest.fixture
def world():
    return World(paper=_mixed_paper())


def _save(world, type_key, value, number="001"):
    return save_response(
        world.attempt(number), world.key[type_key], value, save_id=uuid.uuid4()
    )


def _hand_in(world, answers=ANSWERS, number="001"):
    for type_key, value in answers.items():
        _save(world, type_key, value, number)
    return hand_in_attempt(world.attempt(number))


# --- the candidate's page --------------------------------------------------------------------


@pytest.fixture
def at_work(client, world):
    """A browser signed in as 001, with the paper released."""
    open_session(world.session, actor=world.invigilator)
    client.post(
        reverse("exam-check-in", kwargs={"session_public_id": world.session.public_id}),
        {"candidate_number": "001", "access_code": world.codes["001"]},
    )
    release_paper(world.session, actor=world.invigilator)
    return client


def _page(client, world):
    url = reverse("exam-session", kwargs={"session_public_id": world.session.public_id})
    response = client.get(url)
    assert response.status_code == 200
    return response.content.decode()


def _article(page, question):
    """The question's part of the page, whitespace squeezed."""
    (found,) = [part for part in re.findall(r"<article.*?</article>", page, re.DOTALL) if question in part]
    return " ".join(found.split())


def _inputs(article):
    return re.findall(r"<input [^>]*>", article)


def _ticked(article):
    return [
        re.search(r'(?:data-choice|value)="([^"]*)"', tag).group(1)
        for tag in _inputs(article)
        if " checked" in tag
    ]


def test_each_type_gets_the_inputs_it_needs(at_work, world):
    page = _page(at_work, world)
    kinds = {}
    for type_key, question in world.key.items():
        article = _article(page, question)
        assert f'data-question-type="{type_key}"' in article
        assert QUESTIONS[type_key][0]["prompt"] in article
        kinds[type_key] = [
            re.search(r'type="(\w+)"', tag).group(1) for tag in _inputs(article)
        ]

    assert kinds == {
        "single_choice": ["radio"] * 4,
        "multiple_choice": ["checkbox"] * 4,
        "true_false": ["radio"] * 2,
        "true_false_four": ["radio"] * 8,
        "short_answer": ["text"],
        "numeric": ["text"],
    }
    four = _article(page, world.key["true_false_four"])
    for statement in STATEMENTS:
        assert statement["text"] in four
        assert four.count(f'data-statement="{statement["id"]}"') == 2


# E16-F02: the same words on the exam page and on the quiz page
# (linuxlab/sync/tests/test_activity_question_types.py holds the same sentences).
GUIDANCE = {
    "multiple_choice": [
        "Em chọn tất cả các phương án đúng.",
        "Câu này chỉ được điểm khi em chọn đủ các phương án đúng và không chọn phương án nào khác.",
    ],
    "numeric": [
        "Dùng dấu phẩy hoặc dấu chấm để viết phần thập phân.",
        "Không dùng dấu phân cách hàng nghìn.",
        "Ví dụ: một nghìn viết 1000, một phẩy năm viết 1,5 hoặc 1.5; viết 1.000 sẽ được hiểu là 1.",
        "Nội dung không phải là một số thì không được lưu và không thay thế câu trả lời đã lưu trước đó.",
    ],
}


def test_the_page_says_how_a_question_is_answered_and_graded(at_work, world):
    page = _page(at_work, world)

    for type_key, question in world.key.items():
        article = _article(page, question)
        for sentence in GUIDANCE.get(type_key, []):
            assert sentence in article
        assert (f'data-guidance="{type_key}"' in article) == (type_key in GUIDANCE)
        assert article.count("data-guidance=") == (1 if type_key in GUIDANCE else 0)


@pytest.mark.parametrize(
    ("written", "taken"),
    [
        ("1", True),
        ("1.0", True),
        ("1.000", True),
        ("1,000", True),
        ("1000", True),
        ("1234.56", True),
        ("1234,56", True),
        ("1.000,50", False),
        ("1,000.50", False),
    ],
)
def test_a_number_is_taken_or_refused_as_the_page_says(world, written, taken):
    """The examples of the guidance: a mark for decimals, never one for
    thousands."""
    world.start()
    if taken:
        _save(world, "numeric", {"answer_number": written})
        assert current_answers(world.attempt("001"))[world.key["numeric"]] == {
            "answer_number": written
        }
    else:
        _save(world, "numeric", {"answer_number": "7"})
        with pytest.raises(SaveRefused):
            _save(world, "numeric", {"answer_number": written})
        # The last number taken stays the answer.
        assert current_answers(world.attempt("001"))[world.key["numeric"]] == {
            "answer_number": "7"
        }


def test_no_key_and_no_scoring_rule_is_anywhere_on_the_page_or_in_the_paper(at_work, world):
    page = _page(at_work, world)
    paper = json.dumps(candidate_paper(world.attempt("001")), ensure_ascii=False)

    for text in (page, paper):
        for forbidden in (
            "correct_",
            "answer_key",
            "accepted_answers",
            "KHOA-BI-MAT",
            "7213",
            "tolerance",
            "max_score",
            "score_by_right_statements",
            "case_sensitive",
        ):
            assert forbidden not in text
    assert " checked" not in page


def test_the_browser_saves_every_type_and_finds_it_again_after_a_reload(at_work, world):
    url = reverse(
        "exam-session-responses", kwargs={"session_public_id": world.session.public_id}
    )
    for type_key, value in ANSWERS.items():
        response = at_work.post(
            url,
            json.dumps(
                {
                    "question_public_id": world.key[type_key],
                    "value": value,
                    "save_id": str(uuid.uuid4()),
                }
            ),
            content_type="application/json",
        )
        assert response.status_code == 200, type_key

    page = _page(at_work, world)
    article = {type_key: _article(page, question) for type_key, question in world.key.items()}

    assert _ticked(article["single_choice"]) == ["b"]
    assert sorted(_ticked(article["multiple_choice"])) == ["a", "c"]
    assert _ticked(article["true_false"]) == ["false"]
    ticked = {
        re.search(r'data-statement="(\w+)"', tag).group(1): re.search(
            r'value="(\w+)"', tag
        ).group(1)
        for tag in _inputs(article["true_false_four"])
        if " checked" in tag
    }
    assert ticked == {"s1": "true", "s2": "false", "s3": "true", "s4": "true"}
    assert 'value="rm &quot;x&quot; &lt;b&gt;"' in article["short_answer"]
    assert 'value="7213,5"' in article["numeric"]
    assert all("Đã lưu" in part for part in article.values())


def test_a_statement_left_open_stays_open_on_the_page(at_work, world):
    _save(world, "true_false_four", {"selected_values": {"s2": False}})

    tags = [
        tag
        for tag in _inputs(_article(_page(at_work, world), world.key["true_false_four"]))
        if " checked" in tag
    ]

    assert len(tags) == 1
    assert 'data-statement="s2"' in tags[0]
    assert 'value="false"' in tags[0]


def test_statements_and_options_come_in_the_order_of_the_candidates_variant(world):
    world.start()
    for number in ("001", "002"):
        attempt = world.attempt(number)
        stored = {
            item["question_public_id"]: item["choice_order"]
            for section in attempt.variant["sections"]
            for item in section["items"]
        }
        for section in candidate_paper(attempt)["sections"]:
            for question in section["questions"]:
                shown = [choice["id"] for choice in question["choices"]]
                assert shown == stored[question["question_public_id"]]
        assert sorted(stored[world.key["true_false_four"]]) == ["s1", "s2", "s3", "s4"]


@pytest.mark.parametrize("order", [["a", "b", "c"], ["a", "b", "c", "d", "e"], []])
def test_a_question_is_not_shown_by_a_variant_that_names_other_choices(order):
    with pytest.raises(ValueError, match="variant"):
        choices_in_order({"options": OPTIONS}, order)


@pytest.mark.parametrize(
    ("type_key", "value"),
    [
        ("multiple_choice", {"selected_option_ids": ["z"]}),
        ("multiple_choice", {"selected_option_id": "a"}),
        ("true_false", {"selected_value": "false"}),
        ("true_false_four", {"selected_values": {"s9": True}}),
        ("short_answer", {"answer_text": "a\x00b"}),
        ("numeric", {"answer_number": "bảy"}),
    ],
)
def test_a_malformed_answer_is_not_stored(world, type_key, value):
    world.start()

    with pytest.raises(SaveRefused, match="invalid"):
        _save(world, type_key, value)
    assert current_answers(world.attempt("001")) == {}


# --- the score -------------------------------------------------------------------------------


def test_the_paper_is_graded_by_the_type_of_each_question(world):
    world.start()

    submission = _hand_in(world)

    outcome = current_grading(submission).outcome
    by_question = {item["question_public_id"]: item for item in outcome["items"]}
    earned = {
        type_key: (by_question[question]["correct"], by_question[question]["earned"])
        for type_key, question in world.key.items()
    }
    assert earned == {
        "single_choice": (True, "1"),
        "multiple_choice": (True, "1"),
        "true_false": (True, "1"),
        "true_false_four": (False, "0.5"),
        "short_answer": (False, "0"),
        "numeric": (True, "1"),
    }
    assert (outcome["score"], outcome["max_score"]) == ("4.5", "6")


# --- to Central ------------------------------------------------------------------------------


def _outbox():
    return list(OutboxMessage.objects.filter(event_type=EVENT_TYPE).order_by("id"))


def _flush():
    credential = issue_node_registration("Synthetic lab", node_id=NODE_ID)
    return flush_outbox(
        HttpBridgeTransport(NODE_ID, credential.secret),
        max_events=100,
        max_bytes=1_000_000,
        lease_seconds=300,
    )


def test_a_paper_with_the_new_answers_travels_as_version_2_and_is_kept_by_central(world):
    world.start()
    submission = _hand_in(world)

    (row,) = _outbox()
    assert row.schema_version == 2
    _flush()

    held = ExamReceivedSubmission.objects.get()
    assert held.submission_public_id == submission.public_id
    assert held.sealed == submission.payload
    assert str(held.score) == "4.5000"
    assert InboxMessage.objects.get(event_type=EVENT_TYPE).processing_state == "processed"


def test_a_single_choice_paper_still_travels_as_version_1():
    """So a Node that is upgraded first keeps talking to a Central that
    knows version 1 only."""
    world = World(paper=make_paper()).start()
    world.hand_in("001")

    (row,) = _outbox()
    assert row.schema_version == 1


def test_a_paper_left_blank_travels_as_version_1(world):
    world.start()
    hand_in_attempt(world.attempt("001"))

    (row,) = _outbox()
    assert row.schema_version == 1
    _flush()
    assert ExamReceivedSubmission.objects.count() == 1


@pytest.fixture
def wire(world):
    world.start()
    _hand_in(world)
    (row,) = _outbox()
    return world, copy.deepcopy(row.payload)


def _validate(version, payload):
    get_sync_event_contract(EVENT_TYPE, version).validate_payload(payload)


def test_version_1_still_refuses_an_answer_of_a_new_type(wire):
    _, payload = wire

    _validate(2, payload)
    with pytest.raises(ValueError, match="answer"):
        _validate(1, payload)


def test_version_2_also_holds_single_choice_answers(wire):
    world, payload = wire
    single = world.key["single_choice"]
    sealed = payload["sealed"]
    sealed["answers"] = {single: sealed["answers"][single]}
    outcome = payload["grading"]["outcome"]
    for item in outcome["items"]:
        if item["question_public_id"] != single:
            item.update(answered=False, correct=False, earned="0")
    outcome["score"] = "1"

    _validate(1, payload)
    _validate(2, payload)


@pytest.mark.parametrize(
    ("type_key", "value"),
    [
        ("single_choice", {"selected_option_id": "z"}),
        ("single_choice", {"selected_option_id": ["b"]}),
        ("single_choice", {}),
        ("single_choice", None),
        ("single_choice", {"selected_option_id": "b", "note": "x"}),
        ("single_choice", {"selected_option_id": "b", "answer_text": "x"}),
        ("single_choice", {"answer_text": "b"}),
        ("single_choice", {"answer_number": "1"}),
        ("single_choice", {"selected_value": True}),
        ("multiple_choice", {"selected_option_ids": ["z"]}),
        ("multiple_choice", {"selected_option_ids": ["a", "a"]}),
        ("multiple_choice", {"selected_option_ids": "ac"}),
        ("multiple_choice", {"selected_option_ids": [["a"]]}),
        ("multiple_choice", {"selected_option_ids": [{"a": 1}]}),
        ("true_false", {"selected_value": 1}),
        ("true_false", {"selected_value": None}),
        ("true_false", {"selected_value": {"name": "x"}}),
        ("true_false_four", {"selected_values": {}}),
        ("true_false_four", {"selected_values": {"s9": True}}),
        ("true_false_four", {"selected_values": {"s1": "Nguyễn Văn Thử"}}),
        ("true_false_four", {"selected_values": ["s1"]}),
        ("short_answer", {"answer_text": None}),
        ("short_answer", {"answer_text": {"text": "x"}}),
        ("short_answer", {"answer_text": "x" * 501}),
        ("short_answer", {"answer_text": "a\x1b[2J"}),
        ("short_answer", {"correct_option_id": "x"}),
        ("numeric", {"answer_number": 5}),
        ("numeric", {"answer_number": "5e3"}),
        ("numeric", {"answer_number": "5\n"}),
    ],
)
def test_version_2_is_a_fixed_allow_list_down_to_each_answer(wire, type_key, value):
    world, payload = wire
    payload["sealed"]["answers"][world.key[type_key]] = value

    with pytest.raises(ValueError, match="answer"):
        _validate(2, payload)


@pytest.mark.parametrize(
    ("type_key", "value"),
    [
        ("multiple_choice", {"selected_option_ids": []}),
        ("multiple_choice", {"selected_option_ids": ["a", "b", "c", "d"]}),
        ("true_false", {"selected_value": True}),
        ("true_false_four", {"selected_values": {"s3": False}}),
        ("short_answer", {"answer_text": ""}),
        ("short_answer", {"answer_text": "ộ" * 500}),
        ("numeric", {"answer_number": ""}),
        ("numeric", {"answer_number": "-" + "9" * 15 + "," + "9" * 10}),
    ],
)
def test_whatever_a_question_type_accepts_the_contract_carries(wire, type_key, value):
    """A sealed submission must never be turned away at Central because
    the contract is narrower than the page was."""
    world, payload = wire
    question = world.key[type_key]
    validate_question_response(question, 1, value, build_default_question_registry())
    payload["sealed"]["answers"][question] = value

    _validate(2, payload)


def test_each_event_is_checked_by_the_version_it_says(wire):
    """Central checks again when it stores: by the contract of the event."""
    _flush()
    message = InboxMessage.objects.get(event_type=EVENT_TYPE)
    ExamReceivedSubmission.objects.all()._raw_delete("default")
    message.schema_version = 1

    with pytest.raises(ValueError, match="answer"):
        results._ResultProcessor().process(message)


# --- the dossier -----------------------------------------------------------------------------


@pytest.fixture
def dossier(world, tmp_path, monkeypatch):
    key = new_signing_key()
    path = tmp_path / "dossier-signing.key"
    path.write_bytes(private_pem(key))
    monkeypatch.setattr("linuxlab.sync.dossier_keys._PRIVATE_KEY_PATH", path)
    world.start()
    _hand_in(world)
    _hand_in(
        world,
        {
            "multiple_choice": {"selected_option_ids": []},
            "short_answer": {"answer_text": ""},
            "true_false_four": {"selected_values": {"s1": True}},
        },
        "002",
    )
    world.close()
    export = export_session_dossier(world.session, actor=world.invigilator, node_id=NODE_ID)
    return export.archive, raw_public(key)


def test_the_dossier_rebuilds_and_grades_every_type_again(dossier, world):
    archive, public_key = dossier

    assert verify_dossier(read_dossier(archive), trusted_public_key=public_key).problems == ()
    rebuilt = rebuild_candidate(read_dossier(archive), "001")

    assert (rebuilt["score"], rebuilt["max_score"]) == ("4.5", "6")
    questions = {
        question["type"]: question
        for section in rebuilt["paper"]
        for question in section["questions"]
    }
    assert {name: question["answer"] for name, question in questions.items()} == ANSWERS
    assert sorted(choice["text"] for choice in questions["true_false_four"]["choices"]) == [
        statement["text"] for statement in STATEMENTS
    ]


def _show(dossier, tmp_path, number):
    path = tmp_path / "dossier.zip"
    path.write_bytes(dossier[0])
    out = io.StringIO()
    call_command("manage_exam_dossier", "show", str(path), "--candidate", number, stdout=out)
    lines = out.getvalue().split("\nevents:")[0].splitlines()
    blocks = {}
    for line in lines:
        match = re.match(r"\d+\. (.*) \(1 points\)$", line)
        if match:
            blocks[match.group(1)] = current = []
        elif blocks and line:
            current.append(line.strip())
    return blocks


def test_the_operator_reads_every_type_of_answer_from_the_dossier(dossier, tmp_path):
    blocks = _show(dossier, tmp_path, "001")

    assert sorted(blocks["Câu một lựa chọn?"]) == [
        "[ ] phương án a",
        "[ ] phương án c",
        "[ ] phương án d",
        "[x] phương án b",
        "right, 1 points",
    ]
    assert sorted(blocks["Câu nhiều lựa chọn?"]) == [
        "[ ] phương án b",
        "[ ] phương án d",
        "[x] phương án a",
        "[x] phương án c",
        "right, 1 points",
    ]
    assert blocks["Câu đúng sai."] == ["answer: false", "right, 1 points"]
    assert sorted(blocks["Câu bốn ý."]) == [
        "[false] phát biểu 2",
        "[true] phát biểu 1",
        "[true] phát biểu 3",
        "[true] phát biểu 4",
        "partly right, 0.5 points",
    ]
    assert blocks["Câu trả lời ngắn?"] == ['answer: "rm \\"x\\" <b>"', "wrong, 0 points"]
    assert blocks["Câu số?"] == ['answer: "7213,5"', "right, 1 points"]


def test_the_operator_sees_what_was_left_open_or_cleared(dossier, tmp_path):
    blocks = _show(dossier, tmp_path, "002")

    assert "not answered" in blocks["Câu một lựa chọn?"]
    assert blocks["Câu đúng sai."] == ["not answered"]
    assert not any(line.startswith("[x]") for line in blocks["Câu nhiều lựa chọn?"])
    assert blocks["Câu trả lời ngắn?"] == ['answer: ""', "wrong, 0 points"]
    assert sorted(blocks["Câu bốn ý."])[:4] == [
        "[-] phát biểu 2",
        "[-] phát biểu 3",
        "[-] phát biểu 4",
        "[true] phát biểu 1",
    ]
