"""A published question version as an archive record, and grading from
such a record with no database (Phase 2 backlog E13; ADR-017 points 2 and
9; requirement R43).

A session dossier must let a reader rebuild a candidate's paper and
compute the score again from the dossier alone. The questions and their
keys therefore go into it -- through this module, so that reading a
stored version and interpreting an answer key both stay in `assessment`:
the exam engine passes records along and never looks inside one.

A record:

    question_public_id, version   the identity of the version
    type_key                      which question type interprets it
    content, answer_key, scoring  exactly as published
    classification                subject, grade, topic, outcome, level

It holds the ANSWER KEY. It is for an archive kept by the school and for
nothing else -- never a browser, a log or an event.
"""

import uuid

from linuxlab.assessment.services import _clean_classification, get_question_version

_FIELDS = frozenset(
    {
        "question_public_id",
        "version",
        "type_key",
        "content",
        "answer_key",
        "scoring",
        "classification",
    }
)
_CLASSIFICATION = frozenset({"subject", "grade", "topic", "outcome", "level"})


def archive_question_version(question_public_id, version):
    """The archive record of exactly this published question version.
    QuestionVersion.DoesNotExist when there is none."""
    stored = get_question_version(question_public_id, version)
    return {
        "question_public_id": str(stored.question.public_id),
        "version": stored.version,
        "type_key": stored.type_key,
        "content": stored.content,
        "answer_key": stored.answer_key,
        "scoring": stored.scoring,
        "classification": {
            "subject": stored.subject,
            "grade": stored.grade,
            "topic": stored.topic,
            "outcome": stored.outcome,
            "level": stored.level,
        },
    }


def _provider(record, registry):
    try:
        return registry.get(record["type_key"])
    except LookupError as exc:
        raise ValueError(str(exc)) from None


def check_archived_question(record, registry):
    """Raise ValueError unless `record` is a well-formed archive record
    whose content, key and scoring its question type accepts, as at
    publishing. Reads no database."""
    if not isinstance(record, dict) or set(record) != _FIELDS:
        raise ValueError("a question record must hold exactly the fields of the archive format")
    try:
        uuid.UUID(record["question_public_id"])
    except (ValueError, TypeError, AttributeError):
        raise ValueError("question_public_id is not a UUID") from None
    if type(record["version"]) is not int or record["version"] < 1:
        raise ValueError("version must be a whole number from 1")
    if not isinstance(record["type_key"], str):
        raise ValueError("type_key must be text")  # noqa: TRY004
    classification = record["classification"]
    if not isinstance(classification, dict) or set(classification) != _CLASSIFICATION:
        raise ValueError("classification must hold exactly subject, grade, topic, outcome, level")
    _clean_classification(classification)
    _provider(record, registry).validate(record["content"], record["answer_key"], record["scoring"])


def archived_choice_ids(record, registry):
    """The choice ids of the recorded version, in authored order."""
    return list(_provider(record, registry).choice_ids(record["content"]))


def archived_learner_payload(record, registry):
    """What a candidate was shown of the recorded version: no answer key."""
    return _provider(record, registry).learner_payload(record["content"])


def grade_archived_response(record, response, registry):
    """Grade one response by the key in the record, through its question
    type: {"correct", "score", "max_score"}, as
    services.grade_question_response() returns for the stored version.
    ValueError for a response the question type does not accept."""
    provider = _provider(record, registry)
    provider.validate_response(record["content"], response)
    return provider.evaluate(record["content"], record["answer_key"], record["scoring"], response)
