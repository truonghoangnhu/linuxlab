"""Phase 2 backlog E6 (ADR-017 point 4; spec section 14.1; requirement
R12): each candidate gets one ExamAttempt with a variant of their own --
questions and choices in an order drawn from a recorded seed -- and
coming back, or moving to another machine, never draws a second one.
"""

import hashlib
import itertools
import json

import pytest

from linuxlab.assessment.blueprints import create_blueprint
from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.services import (
    QUESTION_LEVELS,
    create_question,
    create_question_version,
    publish_question_version,
    question_choice_ids,
)
from linuxlab.exam import attempts
from linuxlab.exam.access import SignInRefused, issue_access_codes, sign_in_candidate
from linuxlab.exam.attempts import VARIANT_ALGORITHM, build_variant, get_attempt
from linuxlab.exam.invigilation import allow_move
from linuxlab.exam.models import ExamAttempt, ExamEvent
from linuxlab.exam.services import create_exam, freeze_exam_version
from linuxlab.exam.sessions import (
    assign_session_staff,
    create_exam_session,
    get_candidate,
    import_roster,
    open_session,
)
from linuxlab.identity.models import Account, RoleAssignment
from linuxlab.identity.services import assign_role

pytestmark = pytest.mark.django_db

Role = RoleAssignment.Role
OPTIONS = [{"id": letter, "text": f"phương án {letter}"} for letter in "abcd"]


@pytest.fixture(autouse=True)
def fast_hasher(settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


def _exam_version(questions_per_level):
    """An exam version of 4 x questions_per_level single-choice questions,
    four options each."""
    registry = build_default_question_registry()
    for level in QUESTION_LEVELS:
        for number in range(questions_per_level):
            version = create_question_version(
                create_question(name="q"),
                "single_choice",
                {"prompt": f"Câu {level} {number}?", "options": OPTIONS},
                {"correct_option_id": "a"},
                {"max_score": 1},
                classification={"subject": "Tin học", "grade": "10", "topic": "T", "level": level},
            )
            publish_question_version(version, registry)
    blueprint = create_blueprint(
        name="m",
        subject="Tin học",
        grade="10",
        cells=[
            {"topic": "T", "level": level, "count": questions_per_level, "points_each": "0.5"}
            for level in QUESTION_LEVELS
        ],
    )
    return freeze_exam_version(
        create_exam(name="Kiểm tra giữa kỳ I"),
        blueprint_public_id=blueprint.public_id,
        duration_minutes=45,
        seed="de-01",
    )


def _open_session(exam_version, candidates):
    """An open session with `candidates` candidates; returns it and the
    plain access codes by exam number."""
    teacher = Account.objects.create_user(username="giao-vien")
    assign_role(account=teacher, role=Role.INSTRUCTOR, context=None)
    invigilator = Account.objects.create_user(username="giam-thi")
    session = create_exam_session(exam_version=exam_version, name="Ca sáng 10A1", actor=teacher)
    rows = [f"{number:03d},Học sinh {number}" for number in range(1, candidates + 1)]
    import_roster(session, "\n".join(["candidate_number,display_name", *rows]), actor=teacher)
    assign_session_staff(session, invigilator, Role.EXAM_INVIGILATOR, actor=teacher)
    issued = issue_access_codes(session, actor=teacher)
    open_session(session, actor=invigilator)
    return session, {candidate.candidate_number: code for candidate, code in issued}


@pytest.fixture
def exam_version():
    return _exam_version(questions_per_level=5)


@pytest.fixture
def opened(exam_version):
    return _open_session(exam_version, candidates=3)


def _frozen_items(exam_version):
    return [item for section in exam_version.payload["sections"] for item in section["items"]]


def _variant_items(attempt):
    return [item for section in attempt.variant["sections"] for item in section["items"]]


def _question_order(attempt):
    return [item["question_public_id"] for item in _variant_items(attempt)]


def _sign_in(session, codes, number):
    return sign_in_candidate(session, number, codes[number])


# --- one attempt per candidate, with its own variant ----------------------------------


def test_signing_in_gives_the_candidate_an_attempt_with_a_variant_of_the_frozen_paper(
    exam_version, opened
):
    session, codes = opened

    candidate = _sign_in(session, codes, "001")

    attempt = get_attempt(candidate)
    assert attempt.session_id == session.pk
    assert attempt.candidate_id == candidate.pk
    assert attempt.public_id is not None
    variant = attempt.variant
    assert set(variant) == {
        "format_version",
        "algorithm",
        "seed",
        "exam_public_id",
        "exam_version",
        "scoring_policy",
        "sections",
    }
    assert variant["format_version"] == 1
    assert variant["algorithm"] == VARIANT_ALGORITHM == "sha256-rank-v1"
    assert len(variant["seed"]) == 32
    assert variant["exam_public_id"] == exam_version.payload["exam_public_id"]
    assert variant["exam_version"] == exam_version.version
    assert variant["scoring_policy"] == exam_version.payload["scoring_policy"]
    # The same questions, versions and points as the frozen paper -- only
    # the order differs -- and every question has all of its choices.
    frozen = _frozen_items(exam_version)
    drawn = _variant_items(attempt)
    assert len(drawn) == len(frozen) == 20

    def key(item):
        return (item["question_public_id"], item["question_version"], item["points"])

    assert sorted(map(key, drawn)) == sorted(map(key, frozen))
    for item in drawn:
        assert set(item) == {"question_public_id", "question_version", "points", "choice_order"}
        assert sorted(item["choice_order"]) == ["a", "b", "c", "d"]


def test_creating_the_attempt_is_recorded(opened):
    session, codes = opened

    candidate = _sign_in(session, codes, "001")

    attempt = get_attempt(candidate)
    event = ExamEvent.objects.filter(session=session).order_by("-sequence").first()
    assert event.action == "attempt.created"
    assert (event.actor_kind, event.actor_public_id) == ("candidate", candidate.public_id)
    assert (event.target_kind, event.target_public_id) == ("attempt", attempt.public_id)
    assert event.details == {"variant_signature": attempt.variant_signature}


def test_the_variant_holds_no_question_text_and_no_answer_key(opened):
    session, codes = opened

    attempt = get_attempt(_sign_in(session, codes, "001"))

    text = json.dumps(attempt.variant, ensure_ascii=False)
    assert "phương án" not in text
    assert "Câu" not in text
    assert "correct_option_id" not in text
    assert "answer_key" not in text


def test_moving_to_another_machine_keeps_the_same_variant(opened):
    session, codes = opened
    first = get_attempt(_sign_in(session, codes, "001"))

    # One client at a time (E10): the invigilator allows the move.
    allow_move(
        get_candidate(session, "001"),
        actor=Account.objects.get(username="giam-thi"),
        reason="Máy M12 hỏng",
    )
    again = get_attempt(sign_in_candidate(session, "001", codes["001"], workstation="may-12"))

    assert again.pk == first.pk
    assert again.variant == first.variant
    assert ExamAttempt.objects.filter(session=session).count() == 1
    actions = list(ExamEvent.objects.filter(session=session).values_list("action", flat=True))
    assert actions.count("attempt.created") == 1
    assert actions.count("candidate.signed_in") == 2


def test_a_refused_sign_in_creates_no_attempt(opened):
    session, _ = opened

    with pytest.raises(SignInRefused):
        sign_in_candidate(session, "001", "AAAAAAAA")

    assert not ExamAttempt.objects.exists()
    with pytest.raises(ExamAttempt.DoesNotExist):
        get_attempt(get_candidate(session, "001"))


# --- R12: 45 candidates, no two papers in the same order -----------------------------------


def test_in_a_room_of_45_no_two_candidates_have_the_same_order(exam_version):
    session, codes = _open_session(exam_version, candidates=45)

    made = [get_attempt(_sign_in(session, codes, f"{number:03d}")) for number in range(1, 46)]

    assert len({tuple(_question_order(attempt)) for attempt in made}) == 45
    assert len({attempt.variant_signature for attempt in made}) == 45
    assert len({attempt.variant["seed"] for attempt in made}) == 45
    # Choices are mixed too: for one and the same question the candidates
    # do not all see the same order.
    question = _frozen_items(exam_version)[0]["question_public_id"]
    orders = {
        tuple(item["choice_order"])
        for attempt in made
        for item in _variant_items(attempt)
        if item["question_public_id"] == question
    }
    assert len(orders) > 1


def test_a_variant_that_repeats_another_candidates_is_drawn_again(opened, monkeypatch):
    session, codes = opened
    seeds = iter(["seed-one", "seed-one", "seed-one", "seed-two"])
    monkeypatch.setattr(attempts, "_new_seed", lambda: next(seeds))

    first = get_attempt(_sign_in(session, codes, "001"))
    second = get_attempt(_sign_in(session, codes, "002"))

    assert first.variant["seed"] == "seed-one"
    assert second.variant["seed"] == "seed-two"
    assert second.variant_signature != first.variant_signature


def test_when_the_paper_cannot_give_another_order_the_candidate_still_gets_an_attempt(
    opened, monkeypatch
):
    session, codes = opened
    monkeypatch.setattr(attempts, "_new_seed", lambda: "always-the-same")

    first = get_attempt(_sign_in(session, codes, "001"))
    second = get_attempt(_sign_in(session, codes, "002"))

    assert second.pk != first.pk
    assert second.variant_signature == first.variant_signature


# --- R12: the paper of any candidate can be rebuilt ----------------------------------------


def _choice_ids(exam_version):
    registry = build_default_question_registry()
    return {
        item["question_public_id"]: question_choice_ids(
            item["question_public_id"], item["question_version"], registry
        )
        for item in _frozen_items(exam_version)
    }


def test_the_stored_seed_rebuilds_exactly_the_stored_variant(exam_version, opened):
    session, codes = opened
    attempt = get_attempt(_sign_in(session, codes, "001"))

    rebuilt = build_variant(exam_version.payload, attempt.variant["seed"], _choice_ids(exam_version))

    assert rebuilt == attempt.variant
    assert attempts.variant_signature(rebuilt) == attempt.variant_signature


def test_the_order_follows_the_documented_rule(exam_version, opened):
    """Question order and choice order are functions of the seed and of
    public ids only; this computes both independently."""
    session, codes = opened
    attempt = get_attempt(_sign_in(session, codes, "001"))
    seed = attempt.variant["seed"]

    def rank(*parts):
        return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()

    frozen_ids = [item["question_public_id"] for item in _frozen_items(exam_version)]
    expected_questions = sorted(frozen_ids, key=lambda qid: rank(seed, "question", qid))
    assert _question_order(attempt) == expected_questions
    for item in _variant_items(attempt):
        expected_choices = sorted(
            "abcd", key=lambda cid: rank(seed, "choice", item["question_public_id"], cid)
        )
        assert item["choice_order"] == expected_choices


def test_the_signature_is_the_hash_of_the_order_and_not_of_the_seed(exam_version):
    choice_ids = _choice_ids(exam_version)
    one = build_variant(exam_version.payload, "seed-one", choice_ids)
    two = build_variant(exam_version.payload, "seed-two", choice_ids)

    assert attempts.variant_signature(one) != attempts.variant_signature(two)
    relabelled = {**one, "seed": "another-label"}
    assert attempts.variant_signature(relabelled) == attempts.variant_signature(one)
    assert len(attempts.variant_signature(one)) == 64


def test_sections_keep_their_order_and_questions_stay_in_their_section(exam_version):
    items = _frozen_items(exam_version)
    payload = {
        **exam_version.payload,
        "sections": [{"items": items[:12]}, {"items": items[12:]}],
    }

    variant = build_variant(payload, "seed-one", _choice_ids(exam_version))

    assert [len(section["items"]) for section in variant["sections"]] == [12, 8]
    for frozen, drawn in zip(payload["sections"], variant["sections"], strict=True):
        assert {item["question_public_id"] for item in drawn["items"]} == {
            item["question_public_id"] for item in frozen["items"]
        }


# --- the variant is fixed at creation --------------------------------------------------------


def test_an_attempt_cannot_be_changed_or_deleted(opened):
    session, codes = opened
    attempt = get_attempt(_sign_in(session, codes, "001"))
    before = json.dumps(attempt.variant, sort_keys=True)

    attempt.variant = {"sections": []}
    with pytest.raises(ValueError, match="fixed"):
        attempt.save()
    with pytest.raises(ValueError, match="fixed"):
        attempt.delete()
    with pytest.raises(ValueError, match="fixed"):
        ExamAttempt.objects.filter(pk=attempt.pk).update(variant={})
    with pytest.raises(ValueError, match="fixed"):
        ExamAttempt.objects.bulk_update([attempt], ["variant"])
    with pytest.raises(ValueError, match="fixed"):
        ExamAttempt.objects.filter(pk=attempt.pk).delete()
    with pytest.raises(ValueError, match="fixed"):
        ExamAttempt._base_manager.filter(pk=attempt.pk).update(variant={})

    assert json.dumps(ExamAttempt.objects.get(pk=attempt.pk).variant, sort_keys=True) == before


def test_an_attempt_is_created_only_by_signing_in(opened):
    session, _ = opened
    candidate = get_candidate(session, "001")
    fields = {"session": session, "candidate": candidate, "variant": {}, "variant_signature": "0" * 64}

    with pytest.raises(ValueError, match="sign"):
        ExamAttempt(**fields).save()
    with pytest.raises(ValueError, match="sign"):
        ExamAttempt.objects.create(**fields)
    with pytest.raises(ValueError, match="sign"):
        ExamAttempt.objects.bulk_create([ExamAttempt(**fields)])

    assert not ExamAttempt.objects.exists()


def test_every_pair_of_the_three_candidates_differs(opened):
    session, codes = opened

    made = [get_attempt(_sign_in(session, codes, number)) for number in ("001", "002", "003")]

    for one, two in itertools.combinations(made, 2):
        assert one.variant_signature != two.variant_signature
        assert one.public_id != two.public_id
