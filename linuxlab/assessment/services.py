import uuid

from django.db import IntegrityError, transaction
from django.db.models import OuterRef, Subquery
from django.utils import timezone

from linuxlab.assessment.models import Question, QuestionVersion


def create_question(*, name: str) -> Question:
    return Question.objects.create(name=name)


# Levels of a question (Phase 2 backlog E1), as stable codes: nhận biết,
# thông hiểu, vận dụng, vận dụng cao. The four levels follow the
# requirement's acceptance criterion (docs/plans/Phase2-Exam-Requirements.md,
# R01); they are checked here and not by a database constraint, so the
# vocabulary can follow the regulations without rewriting published rows.
QUESTION_LEVELS = ("recognition", "comprehension", "application", "high_application")

# Classification attribute -> longest accepted value (the column width).
_CLASSIFICATION_LIMITS = {"subject": 100, "grade": 20, "topic": 200, "outcome": 300, "level": 32}


def _clean_classification(classification):
    """Validated column values for a classification mapping. Attributes
    left out are empty (not classified)."""
    if classification is None:
        classification = {}
    if not isinstance(classification, dict):
        raise ValueError("classification must be a mapping")  # noqa: TRY004
    unknown = set(classification) - set(_CLASSIFICATION_LIMITS)
    if unknown:
        raise ValueError(f"unknown classification attributes: {sorted(unknown)}")
    cleaned = {}
    for name, limit in _CLASSIFICATION_LIMITS.items():
        value = classification.get(name, "")
        if not isinstance(value, str):
            raise ValueError(f"classification {name} must be text")  # noqa: TRY004
        value = value.strip()
        if len(value) > limit:
            raise ValueError(f"classification {name} is longer than {limit} characters")
        cleaned[name] = value
    if cleaned["level"] and cleaned["level"] not in QUESTION_LEVELS:
        raise ValueError(f"classification level must be one of {list(QUESTION_LEVELS)}")
    return cleaned


def create_question_version(question, type_key, content, answer_key, scoring, classification=None):
    """`classification` is an optional mapping with any of subject, grade,
    topic, outcome, level. It belongs to the version: to reclassify a
    question, create (and publish) a new version."""
    classified = _clean_classification(classification)
    with transaction.atomic():
        locked_question = Question.objects.select_for_update().get(pk=question.pk)
        current_max = (
            QuestionVersion.objects.filter(question=locked_question)
            .order_by("-version")
            .values_list("version", flat=True)
            .first()
        )
        next_version = (current_max or 0) + 1
        return QuestionVersion.objects.create(
            question=locked_question,
            version=next_version,
            type_key=type_key,
            content=content,
            answer_key=answer_key,
            scoring=scoring,
            **classified,
        )


def publish_question_version(question_version, registry):
    # Row lock must be acquired before the published-state check, otherwise
    # two concurrent publishers can both observe "unpublished" (Task 05
    # lesson). The locked, persisted row is what gets validated and published.
    with transaction.atomic():
        locked_version = (
            QuestionVersion.objects.select_for_update()
            .select_related("question")
            .get(pk=question_version.pk)
        )
        if locked_version.review_events.exists():
            raise ValueError(
                "this version was written in the review workflow: only its approval "
                "(linuxlab.assessment.review) publishes it"
            )
        return publish_locked_version(locked_version, registry)


def publish_locked_version(locked_version, registry):
    """Validate and publish a version whose row the caller has locked in
    its transaction. For this app only: publish_question_version() and
    linuxlab.assessment.review decide whether it may be published."""
    if locked_version.is_published:
        raise ValueError("published QuestionVersion is immutable")

    # Provider is resolved from the exact version's own type_key, never
    # from the (mutable) Question, so a published version's grading
    # interpretation can never drift (Task 06 correction).
    provider = registry.get(locked_version.type_key)
    provider.validate(locked_version.content, locked_version.answer_key, locked_version.scoring)

    locked_version.published_at = timezone.now()
    locked_version.save()
    return locked_version


# The name of a question that reached this instance inside a package. A
# question's name is authoring metadata and does not travel.
_INSTALLED_QUESTION_NAME = "Installed from a package"


def install_question_version(
    *, question_public_id, version, type_key, content, answer_key, scoring, classification, registry
):
    """Make exactly this published question version exist on this
    instance, under the identity and the number it has where it was
    authored, and return it. For a Node opening an exam package (Phase 2
    backlog E11; ADR-019 point 4): the caller hands over what it took
    from a VERIFIED package, never anything a person typed.

    The version is checked by its type's provider as at publishing. When
    it exists already, published and with the same content, nothing
    changes. When it exists with any difference -- or as an unpublished
    draft -- ValueError: a published version is never overwritten.
    """
    try:
        question_public_id = uuid.UUID(str(question_public_id))
    except ValueError:
        raise ValueError("question_public_id is not a UUID") from None
    if type(version) is not int or version < 1:
        raise ValueError("version must be a whole number from 1")
    classified = _clean_classification(classification)
    registry.get(type_key).validate(content, answer_key, scoring)
    fields = {
        "type_key": type_key,
        "content": content,
        "answer_key": answer_key,
        "scoring": scoring,
        **classified,
    }

    with transaction.atomic():
        try:
            with transaction.atomic():
                question, _ = Question.objects.get_or_create(
                    public_id=question_public_id, defaults={"name": _INSTALLED_QUESTION_NAME}
                )
        except IntegrityError:
            # Another transaction installed the question first.
            question = Question.objects.get(public_id=question_public_id)
        # The question row is the mutex for its versions, as in
        # create_question_version().
        locked_question = Question.objects.select_for_update().get(pk=question.pk)
        existing = QuestionVersion.objects.filter(question=locked_question, version=version).first()
        if existing is None:
            return QuestionVersion.objects.create(
                question=locked_question, version=version, published_at=timezone.now(), **fields
            )
        if not existing.is_published:
            raise ValueError(
                f"question {question_public_id} v{version} exists here and is not published"
            )
        if any(getattr(existing, name) != value for name, value in fields.items()):
            raise ValueError(
                f"question {question_public_id} v{version} already exists with different content"
            )
        return existing


def get_question_version(question_public_id, version):
    return QuestionVersion.objects.get(
        question__public_id=question_public_id,
        version=version,
        published_at__isnull=False,
    )


def find_question_versions(*, subject=None, grade=None, topic=None, outcome=None, level=None):
    """Published question versions by classification, as a list in a stable
    order (oldest question first). A question appears at most once, as its
    LATEST published version: after a question is reclassified it is found
    under the new classification only. An attribute left out is not
    filtered on; values match exactly, and an empty string finds the
    versions that have no value for that attribute."""
    given = {
        name: value
        for name, value in (
            ("subject", subject),
            ("grade", grade),
            ("topic", topic),
            ("outcome", outcome),
            ("level", level),
        )
        if value is not None
    }
    wanted = {name: value for name, value in _clean_classification(given).items() if name in given}
    latest_published = (
        QuestionVersion.objects.filter(question=OuterRef("question"), published_at__isnull=False)
        .order_by("-version")
        .values("version")[:1]
    )
    return list(
        QuestionVersion.objects.filter(published_at__isnull=False, version=Subquery(latest_published), **wanted)
        .select_related("question")
        .order_by("question_id")
    )


def question_choice_ids(question_public_id, version, registry):
    """The choice ids of a published question version, in authored order
    (see QuestionProvider.choice_ids). Ids only: no text and no answer."""
    question_version = get_question_version(question_public_id, version)
    provider = registry.get(question_version.type_key)
    return list(provider.choice_ids(question_version.content))


def validate_question_response(question_public_id, version, response, registry):
    """Raise ValueError unless `response` is a well-formed response to a
    published question version (see QuestionProvider.validate_response).
    Says nothing about whether the response is right."""
    question_version = get_question_version(question_public_id, version)
    provider = registry.get(question_version.type_key)
    provider.validate_response(question_version.content, response)


def grade_question_response(question_public_id, version, response, registry):
    """Grade one response by the key of exactly this published question
    version, through its type's provider. Returns the provider's outcome,
    {"correct", "score", "max_score"} -- never the key itself. Grading the
    same response by a later version of the question is how a corrected
    key is applied (Phase 2 backlog E9)."""
    question_version = get_question_version(question_public_id, version)
    provider = registry.get(question_version.type_key)
    return provider.evaluate(
        question_version.content, question_version.answer_key, question_version.scoring, response
    )


def serialize_question_for_learner(question_version, registry):
    if not question_version.is_published:
        raise ValueError("QuestionVersion is not published")

    provider = registry.get(question_version.type_key)
    payload = provider.learner_payload(question_version.content)

    if "question_public_id" in payload or "question_version" in payload:
        raise ValueError(
            "provider learner_payload must not define question_public_id/question_version"
        )

    # Wrapper identity fields are added last so they can never be overridden
    # by provider payload content, even if the guard above were bypassed.
    return {
        **payload,
        "question_public_id": str(question_version.question.public_id),
        "question_version": question_version.version,
    }
