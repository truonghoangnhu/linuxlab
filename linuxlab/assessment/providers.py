import re
import unicodedata
from decimal import Decimal

_CONTENT_KEYS = {"prompt", "options"}
_OPTION_KEYS = {"id", "text"}
_ANSWER_KEY_KEYS = {"correct_option_id"}
_SCORING_KEYS = {"max_score"}


def _require_exact_keys(value, allowed_keys, label):
    if not isinstance(value, dict):
        # ValueError, not TypeError: untrusted content/answer_key/scoring shape
        # validation, part of the same domain-error contract as every other
        # check in this module.
        raise ValueError(f"{label} must be an object")  # noqa: TRY004

    actual_keys = set(value.keys())
    extra = actual_keys - allowed_keys
    if extra:
        raise ValueError(f"{label} contains unexpected fields: {sorted(extra)}")
    missing = allowed_keys - actual_keys
    if missing:
        raise ValueError(f"{label} is missing fields: {sorted(missing)}")


def _require_prompt(content):
    prompt = content["prompt"]
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("prompt must be a non-empty string")


def _require_labelled_texts(entries, label):
    """Check a list of {"id", "text"} entries and return their ids."""
    seen_ids = set()
    for entry in entries:
        _require_exact_keys(entry, _OPTION_KEYS, label)

        entry_id = entry["id"]
        text = entry["text"]
        if not isinstance(entry_id, str) or not entry_id.strip():
            raise ValueError(f"each {label} must have a non-empty id")
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"each {label} must have non-empty text")
        if entry_id in seen_ids:
            raise ValueError(f"duplicate {label} id '{entry_id}'")
        seen_ids.add(entry_id)
    return seen_ids


def _require_options(content):
    options = content["options"]
    if not isinstance(options, list) or len(options) < 2:
        raise ValueError("options must be a list with at least two entries")
    return _require_labelled_texts(options, "option")


def _require_max_score(scoring):
    max_score = scoring["max_score"]
    if type(max_score) is not int or max_score < 1:
        raise ValueError("scoring.max_score must be a positive integer")


def _labelled_texts(entries):
    return [{"id": entry["id"], "text": entry["text"]} for entry in entries]


def _answer(response, name):
    """The one field a type reads from a response; None when it is not
    there. A quiz passes {} for a question left open."""
    return response.get(name) if isinstance(response, dict) else None


def _require_response(response, name):
    if not isinstance(response, dict) or set(response) != {name}:
        raise ValueError(f"response must be an object with exactly {name}")
    return response[name]


def _outcome(scoring, correct, score=None):
    max_score = scoring["max_score"]
    if score is None:
        score = max_score if correct else 0
    return {"correct": correct, "score": score, "max_score": max_score}


class SingleChoiceProvider:
    """Question-type provider for single-correct-answer multiple choice.

    content = {"prompt": str, "options": [{"id": str, "text": str}, ...]}
    answer_key = {"correct_option_id": str}
    scoring = {"max_score": positive int}
    response = {"selected_option_id": str}

    Every schema is an exact allow-list: unknown fields are rejected outright
    so grading data (answer_key, is_correct, ...) can never be smuggled into
    learner-visible content, and content can never be smuggled into
    answer_key/scoring (Task 06 correction).
    """

    type_key = "single_choice"

    def validate(self, content, answer_key, scoring):
        _require_exact_keys(content, _CONTENT_KEYS, "content")

        _require_prompt(content)
        seen_ids = _require_options(content)

        _require_exact_keys(answer_key, _ANSWER_KEY_KEYS, "answer_key")

        correct_option_id = answer_key["correct_option_id"]
        if not isinstance(correct_option_id, str) or not correct_option_id.strip():
            raise ValueError("answer_key must contain a non-empty correct_option_id")
        if correct_option_id not in seen_ids:
            raise ValueError("correct_option_id must reference an existing option")

        _require_exact_keys(scoring, _SCORING_KEYS, "scoring")

        _require_max_score(scoring)

    def learner_payload(self, content):
        return {
            "type": self.type_key,
            "prompt": content["prompt"],
            "options": _labelled_texts(content["options"]),
        }

    def choice_ids(self, content):
        return [option["id"] for option in content["options"]]

    def validate_response(self, content, response):
        selected = _require_response(response, "selected_option_id")
        if not isinstance(selected, str) or selected not in self.choice_ids(content):
            raise ValueError("response must select one of the question's options")

    def evaluate(self, content, answer_key, scoring, response):
        return _outcome(
            scoring, _answer(response, "selected_option_id") == answer_key["correct_option_id"]
        )


class MultipleChoiceProvider:
    """Several correct options (Phase 2 backlog E16).

    content = {"prompt": str, "options": [{"id": str, "text": str}, ...]}
    answer_key = {"correct_option_ids": [str, ...]}  -- one or more, once each
    scoring = {"max_score": positive int}
    response = {"selected_option_ids": [str, ...]}  -- once each, in any order

    Right only with exactly the correct options; anything else earns 0.
    An empty selection is well formed: a candidate may untick everything.
    """

    type_key = "multiple_choice"

    def validate(self, content, answer_key, scoring):
        _require_exact_keys(content, _CONTENT_KEYS, "content")
        _require_prompt(content)
        option_ids = _require_options(content)

        _require_exact_keys(answer_key, {"correct_option_ids"}, "answer_key")
        correct = answer_key["correct_option_ids"]
        if not correct or not self._names_once_each(correct, option_ids):
            raise ValueError("correct_option_ids must list one or more of the options, once each")

        _require_exact_keys(scoring, _SCORING_KEYS, "scoring")
        _require_max_score(scoring)

    @staticmethod
    def _names_once_each(value, option_ids):
        return (
            isinstance(value, list)
            and all(isinstance(entry, str) and entry in option_ids for entry in value)
            and len(set(value)) == len(value)
        )

    def learner_payload(self, content):
        return {
            "type": self.type_key,
            "prompt": content["prompt"],
            "options": _labelled_texts(content["options"]),
        }

    def choice_ids(self, content):
        return [option["id"] for option in content["options"]]

    def validate_response(self, content, response):
        selected = _require_response(response, "selected_option_ids")
        if not self._names_once_each(selected, self.choice_ids(content)):
            raise ValueError("response must list options of the question, once each")

    def evaluate(self, content, answer_key, scoring, response):
        selected = _answer(response, "selected_option_ids")
        correct = (
            self._names_once_each(selected, self.choice_ids(content))
            and set(selected) == set(answer_key["correct_option_ids"])
        )
        return _outcome(scoring, correct)


class TrueFalseProvider:
    """One statement, true or false (Phase 2 backlog E16).

    content = {"prompt": str}  -- the statement
    answer_key = {"correct_value": bool}
    scoring = {"max_score": positive int}
    response = {"selected_value": bool}
    """

    type_key = "true_false"

    def validate(self, content, answer_key, scoring):
        _require_exact_keys(content, {"prompt"}, "content")
        _require_prompt(content)

        _require_exact_keys(answer_key, {"correct_value"}, "answer_key")
        if type(answer_key["correct_value"]) is not bool:
            raise ValueError("correct_value must be true or false")

        _require_exact_keys(scoring, _SCORING_KEYS, "scoring")
        _require_max_score(scoring)

    def learner_payload(self, content):
        return {"type": self.type_key, "prompt": content["prompt"]}

    def choice_ids(self, content):
        return []

    def validate_response(self, content, response):
        if type(_require_response(response, "selected_value")) is not bool:
            raise ValueError("response must be true or false")

    def evaluate(self, content, answer_key, scoring, response):
        # `is`, not ==: in Python 1 == True, and 1 is no answer here.
        return _outcome(
            scoring, _answer(response, "selected_value") is answer_key["correct_value"]
        )


class TrueFalseFourProvider:
    """Four statements about one prompt, each true or false (Phase 2
    backlog E16) -- "đúng/sai 4 ý" of the national graduation exam.

    content = {"prompt": str, "statements": [{"id": str, "text": str} x 4]}
    answer_key = {"correct_values": {statement id: bool, for all four}}
    scoring = {"max_score": positive int,
               "score_by_right_statements": [int x 5]}
    response = {"selected_values": {statement id: bool, for one or more}}

    The score depends on HOW MANY statements are right, by a scale the
    question itself carries: the entry for 0, 1, 2, 3 and 4. It starts at
    0, never falls and ends at max_score. The scale of the graduation exam
    -- 0.1, 0.25, 0.5 and 1 point -- is [0, 2, 5, 10, 20] out of 20; all
    or nothing is [0, 0, 0, 0, 1] out of 1. A statement left open is not
    right. "correct" means all four are right.
    """

    type_key = "true_false_four"

    def validate(self, content, answer_key, scoring):
        _require_exact_keys(content, {"prompt", "statements"}, "content")
        _require_prompt(content)
        statements = content["statements"]
        if not isinstance(statements, list) or len(statements) != 4:
            raise ValueError("statements must be a list of exactly four entries")
        statement_ids = _require_labelled_texts(statements, "statement")

        _require_exact_keys(answer_key, {"correct_values"}, "answer_key")
        values = answer_key["correct_values"]
        if (
            not isinstance(values, dict)
            or set(values) != statement_ids
            or any(type(value) is not bool for value in values.values())
        ):
            raise ValueError("correct_values must say true or false for each statement")

        _require_exact_keys(scoring, {"max_score", "score_by_right_statements"}, "scoring")
        _require_max_score(scoring)
        scale = scoring["score_by_right_statements"]
        if (
            not isinstance(scale, list)
            or len(scale) != 5
            or any(type(step) is not int for step in scale)
            or scale != sorted(scale)
            or scale[0] != 0
            or scale[-1] != scoring["max_score"]
        ):
            raise ValueError(
                "score_by_right_statements must be five integers from 0 to max_score "
                "that never fall"
            )

    def learner_payload(self, content):
        return {
            "type": self.type_key,
            "prompt": content["prompt"],
            "statements": _labelled_texts(content["statements"]),
        }

    def choice_ids(self, content):
        return [statement["id"] for statement in content["statements"]]

    def validate_response(self, content, response):
        values = _require_response(response, "selected_values")
        if (
            not isinstance(values, dict)
            or not values
            or not set(values) <= set(self.choice_ids(content))
            or any(type(value) is not bool for value in values.values())
        ):
            raise ValueError("response must say true or false for statements of the question")

    def evaluate(self, content, answer_key, scoring, response):
        values = _answer(response, "selected_values")
        if not isinstance(values, dict):
            values = {}
        right = sum(
            values.get(statement_id) is value
            for statement_id, value in answer_key["correct_values"].items()
        )
        return _outcome(scoring, right == 4, scoring["score_by_right_statements"][right])


# The longest text a short answer may hold, accepted or given.
SHORT_ANSWER_LIMIT = 500


def _is_one_line(text):
    """Text of one line that every part of the system can hold and show:
    no control characters (a line break, NUL, a terminal escape) and no
    lone surrogates."""
    return (
        isinstance(text, str)
        and len(text) <= SHORT_ANSWER_LIMIT
        and not any(unicodedata.category(char) in ("Cc", "Cs") for char in text)
    )


def _comparable(text, case_sensitive):
    """What two short answers are compared by: the same letters however
    they are composed, runs of spaces as one, none at the ends -- and
    without regard to case unless the question says case counts."""
    text = " ".join(unicodedata.normalize("NFC", text).split())
    return text if case_sensitive else text.casefold()


class ShortAnswerProvider:
    """A text typed by the candidate (Phase 2 backlog E16).

    content = {"prompt": str}
    answer_key = {"accepted_answers": [str, ...]}
    scoring = {"max_score": positive int, "case_sensitive": bool}
    response = {"answer_text": str}  -- "" once the candidate clears it

    Right when it equals one of the accepted answers, compared as
    _comparable() says. Whether case counts is the author's to say: it
    does for a Linux command, seldom for a word.
    """

    type_key = "short_answer"

    def validate(self, content, answer_key, scoring):
        _require_exact_keys(content, {"prompt"}, "content")
        _require_prompt(content)

        _require_exact_keys(scoring, {"max_score", "case_sensitive"}, "scoring")
        _require_max_score(scoring)
        case_sensitive = scoring["case_sensitive"]
        if type(case_sensitive) is not bool:
            raise ValueError("scoring.case_sensitive must be true or false")

        _require_exact_keys(answer_key, {"accepted_answers"}, "answer_key")
        accepted = answer_key["accepted_answers"]
        if (
            not isinstance(accepted, list)
            or not accepted
            or any(not _is_one_line(text) or not text.strip() for text in accepted)
        ):
            raise ValueError("accepted_answers must list one or more non-blank lines of text")
        if len({_comparable(text, case_sensitive) for text in accepted}) != len(accepted):
            raise ValueError("accepted_answers must not hold the same answer twice")

    def learner_payload(self, content):
        return {"type": self.type_key, "prompt": content["prompt"]}

    def choice_ids(self, content):
        return []

    def validate_response(self, content, response):
        if not _is_one_line(_require_response(response, "answer_text")):
            raise ValueError(
                f"response must be one line of text of at most {SHORT_ANSWER_LIMIT} characters"
            )

    def evaluate(self, content, answer_key, scoring, response):
        text = _answer(response, "answer_text")
        case_sensitive = scoring["case_sensitive"]
        correct = isinstance(text, str) and _comparable(text, case_sensitive) in {
            _comparable(accepted, case_sensitive) for accepted in answer_key["accepted_answers"]
        }
        return _outcome(scoring, correct)


# A decimal number as people write it, with a comma or a point as the
# decimal mark and no thousands separator. The digits are limited so that
# Decimal's 28 digits subtract any two of them exactly.
_NUMBER = re.compile(r"[+-]?[0-9]{1,15}(?:[.,][0-9]{1,10})?")


def _number(text):
    """The Decimal a text writes, or None."""
    if not isinstance(text, str) or not _NUMBER.fullmatch(text):
        return None
    return Decimal(text.replace(",", "."))


class NumericProvider:
    """A number typed by the candidate (Phase 2 backlog E16).

    content = {"prompt": str}
    answer_key = {"value": decimal text, "tolerance": decimal text >= 0}
    scoring = {"max_score": positive int}
    response = {"answer_number": decimal text}  -- "" once cleared

    Numbers are text all the way, never floats, so they are compared
    exactly. Right when the answer is within the tolerance of the value,
    both ends included.
    """

    type_key = "numeric"

    def validate(self, content, answer_key, scoring):
        _require_exact_keys(content, {"prompt"}, "content")
        _require_prompt(content)

        _require_exact_keys(answer_key, {"value", "tolerance"}, "answer_key")
        if _number(answer_key["value"]) is None:
            raise ValueError("value must be a decimal number in text")
        tolerance = _number(answer_key["tolerance"])
        if tolerance is None or tolerance < 0:
            raise ValueError("tolerance must be a decimal number in text, 0 or more")

        _require_exact_keys(scoring, _SCORING_KEYS, "scoring")
        _require_max_score(scoring)

    def learner_payload(self, content):
        return {"type": self.type_key, "prompt": content["prompt"]}

    def choice_ids(self, content):
        return []

    def validate_response(self, content, response):
        text = _require_response(response, "answer_number")
        if text != "" and _number(text) is None:
            raise ValueError("response must be a decimal number in text")

    def evaluate(self, content, answer_key, scoring, response):
        number = _number(_answer(response, "answer_number"))
        correct = number is not None and (
            abs(number - _number(answer_key["value"])) <= _number(answer_key["tolerance"])
        )
        return _outcome(scoring, correct)
