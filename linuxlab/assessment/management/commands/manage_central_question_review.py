"""Central operator surface for writing and reviewing questions (Phase 2
backlog E15; requirement R05).

    manage.py manage_central_question_review create --file q.json --actor <name>
        [--question <uuid>]
    manage.py manage_central_question_review submit  --question <uuid> --version <n> --actor <name>
    manage.py manage_central_question_review return  --question <uuid> --version <n> --actor <name>
        --reason <text>
    manage.py manage_central_question_review approve --question <uuid> --version <n> --actor <name>
    manage.py manage_central_question_review show    --question <uuid> --version <n> --actor <name>
    manage.py manage_central_question_review list    [--state in_review] --actor <name>

`--actor` is the sign-in name the step is recorded under; its roles decide
what it may do. The rules are those of linuxlab.assessment.review; the
command holds none of its own. `show` prints the ANSWER KEY, so it is
refused to anyone who neither writes nor reviews questions.
"""

import json
import uuid
from pathlib import Path

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.models import Question, QuestionVersion
from linuxlab.assessment.review import (
    approve_question_version,
    author_question_version,
    question_review_history,
    question_review_state,
    question_versions_in_state,
    return_question_version,
    submit_question_version,
)
from linuxlab.assessment.services import create_question
from linuxlab.core.review import IN_REVIEW, STATES
from linuxlab.identity.policies import can
from linuxlab.identity.services import get_account, get_account_by_username
from linuxlab.ops import trace
from linuxlab.ops.commands import traced_command

_REQUIRED = {"type_key", "content", "answer_key", "scoring"}
_OPTIONAL = {"classification"}
_NAME_LIMIT = 255


def _uuid(raw, what):
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise CommandError(f"{what} not found: {raw!r}") from None


def _read_question_file(path, *, with_name):
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CommandError(f"cannot read {path}: {exc}") from None
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise CommandError(f"{path} is not JSON: {exc}") from None
    if not isinstance(data, dict):
        raise CommandError(f"{path} must hold one JSON object")
    required = _REQUIRED | ({"name"} if with_name else set())
    unexpected = sorted(set(data) - required - _OPTIONAL)
    missing = sorted(required - set(data))
    if unexpected or missing:
        raise CommandError(f"{path}: unexpected fields {unexpected}, missing fields {missing}")
    if with_name:
        name = data["name"]
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > _NAME_LIMIT:
            raise CommandError(f"{path}: name must be text of 1 to {_NAME_LIMIT} characters")
        data["name"] = name.strip()
    return data


class Command(BaseCommand):
    help = "Central question review operator surface: create, submit, return, approve, show, list."

    def add_arguments(self, parser):
        subparsers = parser.add_subparsers(dest="action", required=True)
        create = subparsers.add_parser("create")
        create.add_argument("--file", required=True, help="One question as a JSON file.")
        create.add_argument("--question", help="Write the next version of this question.")
        for name in ("submit", "return", "approve", "show"):
            step = subparsers.add_parser(name)
            step.add_argument("--question", required=True)
            step.add_argument("--version", required=True, type=int, dest="question_version")
            if name == "return":
                step.add_argument("--reason", required=True)
        listing = subparsers.add_parser("list")
        listing.add_argument("--state", choices=STATES, default=IN_REVIEW)
        for subparser in subparsers.choices.values():
            subparser.add_argument("--actor", required=True)

    @traced_command(component="assessment")
    def handle(self, *args, **options):
        del args
        trace.annotate(object_type="question", object_id=str(options.get("question") or "")[:100])
        if not getattr(settings, "LINUXLAB_CAN_AUTHOR", False):
            raise CommandError("questions are not written on this deployment profile")
        actor = get_account_by_username(options["actor"])
        if actor is None:
            raise CommandError(f"account not found: {options['actor']!r}")
        try:
            getattr(self, f"_{options['action']}")(actor, options)
        except (PermissionDenied, ValueError, LookupError) as exc:
            raise CommandError(str(exc)) from exc

    def _version(self, options):
        question_id = _uuid(options["question"], "question")
        version = (
            QuestionVersion.objects.select_related("question")
            .filter(question__public_id=question_id, version=options["question_version"])
            .first()
        )
        if version is None:
            raise CommandError(
                f"question version not found: {question_id} v{options['question_version']}"
            )
        return version

    def _write_state(self, version):
        self.stdout.write(f"Question: {version.question.public_id}")
        self.stdout.write(f"Version: {version.version}")
        self.stdout.write(f"State: {question_review_state(version)}")

    def _create(self, actor, options):
        data = _read_question_file(options["file"], with_name=not options["question"])
        with transaction.atomic():
            if options["question"]:
                question_id = _uuid(options["question"], "question")
                question = Question.objects.filter(public_id=question_id).first()
                if question is None:
                    raise CommandError(f"question not found: {question_id}")
            else:
                question = create_question(name=data.pop("name"))
            version = author_question_version(
                question, actor=actor, registry=build_default_question_registry(), **data
            )
        self._write_state(version)

    def _submit(self, actor, options):
        version = self._version(options)
        submit_question_version(version, actor=actor)
        self._write_state(version)

    def _return(self, actor, options):
        version = self._version(options)
        return_question_version(version, actor=actor, reason=options["reason"])
        self._write_state(version)

    def _approve(self, actor, options):
        version = self._version(options)
        approve_question_version(version, actor=actor, registry=build_default_question_registry())
        self._write_state(version)

    def _check_reader(self, actor):
        if not can(actor, "assessment.author") and not can(actor, "assessment.approve"):
            raise PermissionDenied("reading the question bank is not allowed for this account")

    def _show(self, actor, options):
        self._check_reader(actor)
        version = self._version(options)
        self._write_state(version)
        for name in ("type_key", "subject", "grade", "topic", "outcome", "level"):
            self.stdout.write(f"{name}: {getattr(version, name)}")
        for name in ("content", "answer_key", "scoring"):
            text = json.dumps(getattr(version, name), ensure_ascii=False, indent=2, sort_keys=True)
            self.stdout.write(f"{name}: {text}")
        for step in question_review_history(version):
            account = get_account(step["actor_public_id"])
            who = account.username if account else step["actor_public_id"]
            reason = f": {step['reason']}" if step["reason"] else ""
            self.stdout.write(
                f"{step['occurred_at'].isoformat()} {step['action']} by {who} "
                f"({step['role']}){reason}"
            )

    def _list(self, actor, options):
        self._check_reader(actor)
        versions = question_versions_in_state(options["state"])
        for version in versions:
            self.stdout.write(
                f"question {version.question.public_id} version {version.version} "
                f"{version.subject} / {version.grade} / {version.topic} / {version.level}: "
                f"{version.question.name}"
            )
        self.stdout.write(f"{len(versions)} question versions {options['state']}")
