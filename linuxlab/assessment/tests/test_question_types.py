"""Phase 2 backlog E16 (requirement R02): the question types beside single
choice -- several correct options, true/false, true/false over four
statements, short answer, number. Each type says what valid content is,
which responses are well formed, and how one is graded; and none of them
puts anything of the key into what a learner receives.
"""

import json
from types import MappingProxyType

import pytest

from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.runtime.freeze import freeze_json_value

OPTIONS = [{"id": letter, "text": f"phương án {letter}"} for letter in "abcd"]
STATEMENTS = [{"id": letter, "text": f"phát biểu {letter}"} for letter in "abcd"]
ONE = {"max_score": 1}

# type_key -> (content, answer key, scoring) of one valid question.
VALID = {
    "multiple_choice": (
        {"prompt": "Lệnh nào hiện nội dung tệp?", "options": OPTIONS},
        {"correct_option_ids": ["a", "c"]},
        ONE,
    ),
    "true_false": ({"prompt": "Linux là mã nguồn mở."}, {"correct_value": True}, ONE),
    "true_false_four": (
        {"prompt": "Xét các phát biểu sau.", "statements": STATEMENTS},
        {"correct_values": {"a": True, "b": False, "c": True, "d": False}},
        {"max_score": 20, "score_by_right_statements": [0, 2, 5, 10, 20]},
    ),
    "short_answer": (
        {"prompt": "Lệnh liệt kê tệp là gì?"},
        {"accepted_answers": ["ls", "lệnh ls"]},
        {"max_score": 1, "case_sensitive": False},
    ),
    "numeric": ({"prompt": "Số pi?"}, {"value": "3.14", "tolerance": "0.01"}, ONE),
}
TYPES = sorted(VALID)


def _provider(type_key):
    return build_default_question_registry().get(type_key)


def _validate(type_key, content=None, answer_key=None, scoring=None):
    valid = VALID[type_key]
    _provider(type_key).validate(
        valid[0] if content is None else content,
        valid[1] if answer_key is None else answer_key,
        valid[2] if scoring is None else scoring,
    )


def _grade(type_key, response, answer_key=None, scoring=None):
    content, key, rules = VALID[type_key]
    outcome = _provider(type_key).evaluate(
        content, answer_key or key, scoring or rules, response
    )
    assert set(outcome) == {"correct", "score", "max_score"}
    assert outcome["max_score"] == (scoring or rules)["max_score"]
    return outcome["correct"], outcome["score"]


# --- every type: exact allow-lists -----------------------------------------------------------


@pytest.mark.parametrize("type_key", TYPES)
def test_a_valid_question_is_accepted(type_key):
    _validate(type_key)


@pytest.mark.parametrize("type_key", TYPES)
@pytest.mark.parametrize("part", [0, 1, 2])
def test_an_unknown_field_is_refused_in_content_key_and_scoring(type_key, part):
    parts = list(VALID[type_key])
    parts[part] = {**parts[part], "hint": "x"}

    with pytest.raises(ValueError, match="unexpected"):
        _provider(type_key).validate(*parts)


@pytest.mark.parametrize("type_key", TYPES)
@pytest.mark.parametrize("part", [0, 1, 2])
def test_a_missing_field_is_refused_in_content_key_and_scoring(type_key, part):
    for name in VALID[type_key][part]:
        parts = list(VALID[type_key])
        parts[part] = {key: value for key, value in parts[part].items() if key != name}

        with pytest.raises(ValueError, match="missing"):
            _provider(type_key).validate(*parts)


@pytest.mark.parametrize("type_key", TYPES)
@pytest.mark.parametrize("prompt", ["", "  ", None, 5])
def test_a_prompt_is_needed(type_key, prompt):
    with pytest.raises(ValueError, match="prompt"):
        _validate(type_key, content={**VALID[type_key][0], "prompt": prompt})


@pytest.mark.parametrize("type_key", TYPES)
@pytest.mark.parametrize("max_score", [0, -1, 1.5, True, "1", None])
def test_the_max_score_is_a_positive_integer(type_key, max_score):
    with pytest.raises(ValueError, match="max_score"):
        _validate(type_key, scoring={**VALID[type_key][2], "max_score": max_score})


# --- every type: nothing of the key reaches the learner --------------------------------------


@pytest.mark.parametrize("type_key", TYPES)
def test_the_learner_gets_the_type_and_the_authored_content_and_nothing_else(type_key):
    content = VALID[type_key][0]

    payload = _provider(type_key).learner_payload(content)

    assert payload == {"type": type_key, **content}


@pytest.mark.parametrize("type_key", TYPES)
def test_a_field_smuggled_past_validation_does_not_reach_the_learner(type_key):
    content = json.loads(json.dumps(VALID[type_key][0]))
    content["leak"] = "LEAK"
    for name in ("options", "statements"):
        for entry in content.get(name, []):
            entry["is_correct"] = "LEAK"

    assert "LEAK" not in json.dumps(_provider(type_key).learner_payload(content))


# --- every type: a response that is no answer -------------------------------------------------


@pytest.mark.parametrize("type_key", TYPES)
@pytest.mark.parametrize("response", [None, "a", ["a"], 1, {}, {"selected_option_id": "a"}])
def test_a_response_of_another_shape_is_refused_and_earns_nothing(type_key, response):
    provider = _provider(type_key)

    with pytest.raises(ValueError, match="response"):
        provider.validate_response(VALID[type_key][0], response)
    assert _grade(type_key, response) == (False, 0)


RIGHT = {
    "multiple_choice": {"selected_option_ids": ["c", "a"]},
    "true_false": {"selected_value": True},
    "true_false_four": {"selected_values": {"a": True, "b": False, "c": True, "d": False}},
    "short_answer": {"answer_text": "ls"},
    "numeric": {"answer_number": "3,14"},
}


@pytest.mark.parametrize("type_key", TYPES)
def test_the_right_answer_is_well_formed_and_earns_the_whole_score(type_key):
    _provider(type_key).validate_response(VALID[type_key][0], RIGHT[type_key])

    assert _grade(type_key, RIGHT[type_key]) == (True, VALID[type_key][2]["max_score"])


@pytest.mark.parametrize("type_key", TYPES)
def test_a_response_with_a_field_more_is_refused(type_key):
    with pytest.raises(ValueError, match="response"):
        _provider(type_key).validate_response(
            VALID[type_key][0], {**RIGHT[type_key], "correct": True}
        )


@pytest.mark.parametrize("type_key", TYPES)
def test_a_question_installed_on_a_node_grades_the_same(type_key):
    """A learning package's content and key reach the type frozen: read-only
    mappings and tuples; and a quiz response names its question as well."""
    content, answer_key, scoring = (freeze_json_value(part) for part in VALID[type_key])
    assert isinstance(content, MappingProxyType)
    provider = _provider(type_key)

    assert json.loads(json.dumps(provider.learner_payload(content))) == {
        "type": type_key,
        **VALID[type_key][0],
    }
    response = {**RIGHT[type_key], "question_public_id": "x", "question_version": 1}
    assert provider.evaluate(content, answer_key, scoring, response)["correct"] is True
    assert provider.evaluate(content, answer_key, scoring, {})["correct"] is False


@pytest.mark.parametrize(
    ("type_key", "expected"),
    [
        ("multiple_choice", ["a", "b", "c", "d"]),
        ("true_false", []),
        ("true_false_four", ["a", "b", "c", "d"]),
        ("short_answer", []),
        ("numeric", []),
    ],
)
def test_the_parts_an_exam_may_reorder_are_named_in_authored_order(type_key, expected):
    assert _provider(type_key).choice_ids(VALID[type_key][0]) == expected


# --- several correct options ------------------------------------------------------------------


@pytest.mark.parametrize(
    "options",
    [
        [],
        OPTIONS[:1],
        "ab",
        [*OPTIONS, OPTIONS[0]],
        [{"id": "a", "text": " "}, OPTIONS[1]],
        [{"id": "", "text": "x"}, OPTIONS[1]],
        [{"id": "a", "text": "x", "correct": True}, OPTIONS[1]],
    ],
)
def test_multiple_choice_options_follow_the_rules_of_single_choice(options):
    with pytest.raises(ValueError, match="option"):
        _validate(
            "multiple_choice",
            content={"prompt": "?", "options": options},
            answer_key={"correct_option_ids": ["a"]},
        )


@pytest.mark.parametrize("ids", [[], ["z"], ["a", "a"], "a", ["a", 1], [["a"]], None])
def test_the_key_of_multiple_choice_names_options_once_each(ids):
    with pytest.raises(ValueError, match="correct_option_ids"):
        _validate("multiple_choice", answer_key={"correct_option_ids": ids})


@pytest.mark.parametrize("ids", [["a"], ["a", "b", "c", "d"]])
def test_one_or_all_options_may_be_correct(ids):
    _validate("multiple_choice", answer_key={"correct_option_ids": ids})


@pytest.mark.parametrize("ids", [["a"], ["a", "b", "c"], ["b", "d"], [], ["a", "a", "c"], "ac", [["a"]]])
def test_multiple_choice_is_right_only_with_exactly_the_correct_options(ids):
    assert _grade("multiple_choice", {"selected_option_ids": ids}) == (False, 0)


def test_a_candidate_may_untick_every_option():
    _provider("multiple_choice").validate_response(
        VALID["multiple_choice"][0], {"selected_option_ids": []}
    )


@pytest.mark.parametrize("ids", [["z"], ["a", "a"], "a", [1], [["a"]], None])
def test_a_multiple_choice_response_names_options_once_each(ids):
    with pytest.raises(ValueError, match="response"):
        _provider("multiple_choice").validate_response(
            VALID["multiple_choice"][0], {"selected_option_ids": ids}
        )


# --- true/false -------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [1, 0, "true", None])
def test_true_false_takes_only_true_and_false(value):
    with pytest.raises(ValueError, match="correct_value"):
        _validate("true_false", answer_key={"correct_value": value})
    with pytest.raises(ValueError, match="response"):
        _provider("true_false").validate_response(
            VALID["true_false"][0], {"selected_value": value}
        )
    assert _grade("true_false", {"selected_value": value}) == (False, 0)


@pytest.mark.parametrize("correct", [True, False])
@pytest.mark.parametrize("selected", [True, False])
def test_true_false_is_right_when_the_values_are_the_same(correct, selected):
    key = {"correct_value": correct}
    _validate("true_false", answer_key=key)
    right = correct is selected

    _provider("true_false").validate_response(VALID["true_false"][0], {"selected_value": selected})
    assert _grade("true_false", {"selected_value": selected}, key) == (right, int(right))


def test_an_unanswered_false_statement_is_not_right():
    assert _grade("true_false", {}, {"correct_value": False}) == (False, 0)


# --- true/false over four statements ----------------------------------------------------------


@pytest.mark.parametrize(
    "statements",
    [
        [*STATEMENTS[:3], STATEMENTS[0]],
        [*STATEMENTS[:3], {"id": "d", "text": ""}],
        [*STATEMENTS[:3], {"id": "d", "text": "x", "correct": True}],
        None,
    ],
)
def test_a_statement_has_an_id_of_its_own_and_a_text_and_nothing_else(statements):
    with pytest.raises(ValueError, match="statement"):
        _validate("true_false_four", content={"prompt": "?", "statements": statements})


@pytest.mark.parametrize("statements", [STATEMENTS[:3], [*STATEMENTS, {"id": "e", "text": "x"}]])
def test_there_are_exactly_four_statements(statements):
    with pytest.raises(ValueError, match="exactly four"):
        _validate(
            "true_false_four",
            content={"prompt": "?", "statements": statements},
            answer_key={"correct_values": {entry["id"]: True for entry in statements}},
        )


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"a": True, "b": False, "c": True},
        {"a": True, "b": False, "c": True, "z": False},
        {"a": True, "b": False, "c": True, "d": 0},
        {"a": True, "b": False, "c": True, "d": False, "e": True},
        [True, False, True, False],
    ],
)
def test_the_key_says_true_or_false_for_each_of_the_four(values):
    with pytest.raises(ValueError, match="correct_values"):
        _validate("true_false_four", answer_key={"correct_values": values})


@pytest.mark.parametrize(
    "scale",
    [
        [0, 2, 5, 20],
        [0, 2, 5, 10, 10, 20],
        [0, 2, 5, 10, 19],
        [1, 2, 5, 10, 20],
        [0, 5, 2, 10, 20],
        [0, 2, 5, 10.0, 20],
        [False, 2, 5, 10, 20],
        [0, -1, 5, 10, 20],
        "0251",
        None,
    ],
)
def test_the_scale_runs_from_0_to_the_max_score_and_never_falls(scale):
    with pytest.raises(ValueError, match="score_by_right_statements"):
        _validate(
            "true_false_four", scoring={"max_score": 20, "score_by_right_statements": scale}
        )


def test_all_or_nothing_is_a_scale_too():
    scoring = {"max_score": 1, "score_by_right_statements": [0, 0, 0, 0, 1]}
    _validate("true_false_four", scoring=scoring)

    three = {"selected_values": {"a": True, "b": False, "c": True, "d": True}}
    assert _grade("true_false_four", three, scoring=scoring) == (False, 0)


@pytest.mark.parametrize(
    ("values", "score"),
    [
        ({"a": False, "b": True, "c": False, "d": True}, 0),
        ({"a": True, "b": True, "c": False, "d": True}, 2),
        ({"a": True, "b": False, "c": False, "d": True}, 5),
        ({"a": True, "b": False, "c": True, "d": True}, 10),
        ({"a": True, "b": False, "c": True}, 10),
        ({"b": False}, 2),
        ({"a": 1, "b": 0, "c": 1, "d": 0}, 0),
    ],
)
def test_each_number_of_right_statements_earns_its_step_of_the_scale(values, score):
    """The scale of the national graduation exam: 0.1, 0.25, 0.5 and 1
    point for 1, 2, 3 and 4 right statements."""
    assert _grade("true_false_four", {"selected_values": values}) == (False, score)


@pytest.mark.parametrize("values", [{}, {"z": True}, {"a": 1}, {"a": None}, [True], None])
def test_a_response_says_true_or_false_for_statements_of_the_question(values):
    with pytest.raises(ValueError, match="response"):
        _provider("true_false_four").validate_response(
            VALID["true_false_four"][0], {"selected_values": values}
        )


def test_a_response_may_leave_statements_open():
    _provider("true_false_four").validate_response(
        VALID["true_false_four"][0], {"selected_values": {"b": True}}
    )


# --- short answer -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "accepted",
    [[], [""], ["  "], "ls", [1], None, ["ls", " LS "], ["x" * 501], ["a\nb"], ["a\x00b"]],
)
def test_accepted_answers_are_distinct_texts_a_candidate_could_type(accepted):
    with pytest.raises(ValueError, match="accepted_answers"):
        _validate("short_answer", answer_key={"accepted_answers": accepted})


def test_answers_that_differ_in_case_are_distinct_where_case_counts():
    _validate(
        "short_answer",
        answer_key={"accepted_answers": ["ls", "LS"]},
        scoring={"max_score": 1, "case_sensitive": True},
    )


@pytest.mark.parametrize("value", [0, "yes", None])
def test_whether_case_counts_is_true_or_false(value):
    with pytest.raises(ValueError, match="case_sensitive"):
        _validate("short_answer", scoring={"max_score": 1, "case_sensitive": value})


@pytest.mark.parametrize(
    ("text", "right"),
    [
        ("ls", True),
        ("  LS ", True),
        ("lệnh   ls", True),
        ("le\u0323\u0302nh ls", True),  # the same letters, composed another way
        ("l s", False),
        ("lenh ls", False),
        ("", False),
        ("ls -l", False),
    ],
)
def test_spacing_case_and_unicode_form_do_not_decide(text, right):
    _provider("short_answer").validate_response(VALID["short_answer"][0], {"answer_text": text})
    assert _grade("short_answer", {"answer_text": text}) == (right, int(right))


def test_an_answer_may_be_as_long_as_the_limit():
    longest = "ộ" * 500
    _validate("short_answer", answer_key={"accepted_answers": [longest]})
    _provider("short_answer").validate_response(
        VALID["short_answer"][0], {"answer_text": longest}
    )


def test_case_decides_where_the_question_says_so():
    scoring = {"max_score": 1, "case_sensitive": True}

    assert _grade("short_answer", {"answer_text": "ls"}, scoring=scoring) == (True, 1)
    assert _grade("short_answer", {"answer_text": "LS"}, scoring=scoring) == (False, 0)


@pytest.mark.parametrize("text", [None, 5, ["ls"], "x" * 501, "a\x00", "a\x1b[2J", "a\nb", "\ud800"])
def test_a_text_that_cannot_be_typed_in_one_line_is_refused(text):
    """Among them what the database cannot hold, and terminal control
    characters, which would otherwise reach whoever prints the dossier."""
    with pytest.raises(ValueError, match="response"):
        _provider("short_answer").validate_response(
            VALID["short_answer"][0], {"answer_text": text}
        )


# --- number -----------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [3.14, "", "abc", "1e3", "NaN", "Infinity", "1 000", "1.2.3", None])
@pytest.mark.parametrize("name", ["value", "tolerance"])
def test_the_key_of_a_number_is_written_in_decimal(name, value):
    with pytest.raises(ValueError, match=name):
        _validate("numeric", answer_key={**VALID["numeric"][1], name: value})


def test_a_tolerance_is_not_negative():
    with pytest.raises(ValueError, match="tolerance"):
        _validate("numeric", answer_key={"value": "1", "tolerance": "-0.1"})


@pytest.mark.parametrize(
    ("text", "right"),
    [
        ("3.14", True),
        ("3,14", True),
        ("3,140", True),
        ("+3.15", True),
        ("3.13", True),
        ("3.1501", False),
        ("3.1299", False),
        ("-3.14", False),
        ("", False),
    ],
)
def test_a_number_is_right_within_the_tolerance_whatever_the_decimal_mark(text, right):
    _provider("numeric").validate_response(VALID["numeric"][0], {"answer_number": text})
    assert _grade("numeric", {"answer_number": text}) == (right, int(right))


def test_long_numbers_are_compared_exactly():
    key = {"value": "999999999999999.0000000001", "tolerance": "0"}
    _validate("numeric", answer_key=key)

    assert _grade("numeric", {"answer_number": "999999999999999.0000000001"}, key) == (True, 1)
    assert _grade("numeric", {"answer_number": "999999999999999.0000000002"}, key) == (False, 0)


@pytest.mark.parametrize(
    "text",
    [3.14, None, "abc", "3,", ",5", "1e3", " 3", "3\n", "1.000,5", "٣", "1" * 16, "1." + "1" * 11],
)
def test_a_response_that_is_no_decimal_number_is_refused(text):
    with pytest.raises(ValueError, match="response"):
        _provider("numeric").validate_response(VALID["numeric"][0], {"answer_number": text})
    assert _grade("numeric", {"answer_number": text}) == (False, 0)
