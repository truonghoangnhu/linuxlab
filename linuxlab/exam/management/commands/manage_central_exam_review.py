"""Central operator surface for drawing and approving papers (Phase 2
backlog E15; requirement R05).

    manage.py manage_central_exam_review draw --exam <uuid> --blueprint <uuid>
        --duration-minutes 45 [--seed <text>] --actor <name>
    manage.py manage_central_exam_review submit  --exam <uuid> --version <n> --actor <name>
    manage.py manage_central_exam_review return  --exam <uuid> --version <n> --actor <name>
        --reason <text>
    manage.py manage_central_exam_review approve --exam <uuid> --version <n> --actor <name>
    manage.py manage_central_exam_review show    --exam <uuid> --version <n> --actor <name>
    manage.py manage_central_exam_review list    [--state in_review] --actor <name>

`--actor` is the sign-in name the step is recorded under; its roles decide
what it may do. The rules are those of linuxlab.exam.review; the command
holds none of its own. `show` names the questions of the paper; their
content is read with `manage_central_question_review show`.
"""

import uuid

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.core.management.base import BaseCommand, CommandError

from linuxlab.core.review import IN_REVIEW, STATES
from linuxlab.exam.models import Exam, ExamVersion
from linuxlab.exam.review import (
    approve_exam_version,
    author_exam_version,
    exam_version_review_history,
    exam_version_review_state,
    exam_versions_in_state,
    paper_questions,
    return_exam_version,
    submit_exam_version,
    unapproved_paper_questions,
)
from linuxlab.identity.policies import can
from linuxlab.identity.services import get_account, get_account_by_username
from linuxlab.ops import trace
from linuxlab.ops.commands import traced_command


def _uuid(raw, what):
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise CommandError(f"{what} not found: {raw!r}") from None


class Command(BaseCommand):
    help = "Central paper review operator surface: draw, submit, return, approve, show, list."

    def add_arguments(self, parser):
        subparsers = parser.add_subparsers(dest="action", required=True)
        draw = subparsers.add_parser("draw")
        draw.add_argument("--exam", required=True)
        draw.add_argument("--blueprint", required=True)
        draw.add_argument("--duration-minutes", required=True, type=int)
        draw.add_argument("--seed")
        for name in ("submit", "return", "approve", "show"):
            step = subparsers.add_parser(name)
            step.add_argument("--exam", required=True)
            step.add_argument("--version", required=True, type=int, dest="exam_version")
            if name == "return":
                step.add_argument("--reason", required=True)
        listing = subparsers.add_parser("list")
        listing.add_argument("--state", choices=STATES, default=IN_REVIEW)
        for subparser in subparsers.choices.values():
            subparser.add_argument("--actor", required=True)

    @traced_command(component="exam")
    def handle(self, *args, **options):
        del args
        trace.annotate(object_type="exam", object_id=str(options.get("exam") or "")[:100])
        if not getattr(settings, "LINUXLAB_CAN_PLAN_EXAMS", False):
            raise CommandError("exams are not planned on this deployment profile")
        actor = get_account_by_username(options["actor"])
        if actor is None:
            raise CommandError(f"account not found: {options['actor']!r}")
        try:
            getattr(self, f"_{options['action']}")(actor, options)
        except (PermissionDenied, ValueError) as exc:
            raise CommandError(str(exc)) from exc

    def _paper(self, options):
        exam_id = _uuid(options["exam"], "exam")
        paper = (
            ExamVersion.objects.select_related("exam")
            .filter(exam__public_id=exam_id, version=options["exam_version"])
            .first()
        )
        if paper is None:
            raise CommandError(f"exam version not found: {exam_id} v{options['exam_version']}")
        return paper

    def _write_state(self, paper):
        self.stdout.write(f"Exam: {paper.exam.public_id}")
        self.stdout.write(f"Version: {paper.version}")
        self.stdout.write(f"State: {exam_version_review_state(paper)}")

    def _draw(self, actor, options):
        exam_id = _uuid(options["exam"], "exam")
        exam = Exam.objects.filter(public_id=exam_id).first()
        if exam is None:
            raise CommandError(f"exam not found: {exam_id}")
        blueprint_id = _uuid(options["blueprint"], "blueprint")
        try:
            paper = author_exam_version(
                exam,
                blueprint_public_id=blueprint_id,
                duration_minutes=options["duration_minutes"],
                seed=options["seed"],
                actor=actor,
            )
        except ObjectDoesNotExist:
            raise CommandError(f"blueprint not found: {blueprint_id}") from None
        self._write_state(paper)
        self.stdout.write(f"Seed: {paper.payload['draw']['seed']}")

    def _submit(self, actor, options):
        paper = self._paper(options)
        submit_exam_version(paper, actor=actor)
        self._write_state(paper)

    def _return(self, actor, options):
        paper = self._paper(options)
        return_exam_version(paper, actor=actor, reason=options["reason"])
        self._write_state(paper)

    def _approve(self, actor, options):
        paper = self._paper(options)
        approve_exam_version(paper, actor=actor)
        self._write_state(paper)

    def _check_reader(self, actor):
        if not can(actor, "exam.plan") and not can(actor, "exam.approve"):
            raise PermissionDenied("reading exam papers is not allowed for this account")

    def _show(self, actor, options):
        self._check_reader(actor)
        paper = self._paper(options)
        self._write_state(paper)
        self.stdout.write(f"Name: {paper.payload['name']}")
        self.stdout.write(f"DurationMinutes: {paper.payload['duration_minutes']}")
        questions = paper_questions(paper)
        missing = unapproved_paper_questions(paper)
        self.stdout.write(f"{len(questions)} questions, {len(missing)} not approved")
        for reference in questions:
            public_id, version = reference
            mark = " NOT APPROVED" if reference in missing else ""
            self.stdout.write(f"question {public_id} version {version}{mark}")
        for step in exam_version_review_history(paper):
            account = get_account(step["actor_public_id"])
            who = account.username if account else step["actor_public_id"]
            reason = f": {step['reason']}" if step["reason"] else ""
            self.stdout.write(
                f"{step['occurred_at'].isoformat()} {step['action']} by {who} "
                f"({step['role']}){reason}"
            )

    def _list(self, actor, options):
        self._check_reader(actor)
        papers = exam_versions_in_state(options["state"])
        for paper in papers:
            self.stdout.write(
                f"exam {paper.exam.public_id} version {paper.version}: {paper.payload['name']}"
            )
        self.stdout.write(f"{len(papers)} papers {options['state']}")
