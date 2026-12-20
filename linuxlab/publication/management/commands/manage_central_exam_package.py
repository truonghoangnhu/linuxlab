"""Central's operator builds the exam package of one session for one Node
(Phase 2 backlog E11; ADR-017 point 8; ADR-019 points 1, 3, 4 and 8).

    manage.py manage_central_exam_package build \\
        --session <session uuid> --node <node uuid> \\
        --opens-at 2027-03-12T08:00:00+07:00 \\
        --actor <sign-in name of the one who plans the session> \\
        --output /path/to/session.llpkg

The command only joins three public interfaces and holds no rule of its
own: linuxlab.exam decides what leaves Central for the session and
records the export, linuxlab.sync knows the public encryption key the
Node registered, linuxlab.publication encrypts for that key and signs
with Central's package-signing key.

The unlock code is printed once, on standard output, and kept nowhere:
not in the database, not in the operations trace, not in the file. A code
that is lost is replaced by building again.

The export, the build and the file belong together: when any of them is
refused the export is not recorded and no file is left.
"""

import datetime
import uuid
from pathlib import Path

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from linuxlab.exam.packaging import export_session_for_node
from linuxlab.exam.sessions import SessionStateError, get_exam_session
from linuxlab.identity.services import get_account_by_username
from linuxlab.ops import trace
from linuxlab.ops.commands import traced_command
from linuxlab.publication.exam_crypto import format_unlock_code, public_key_fingerprint
from linuxlab.publication.exam_package import ExamPackageBuildError, build_exam_package
from linuxlab.publication.management.commands.manage_central_package import (
    _write_new_file_atomically,
)
from linuxlab.publication.signing import (
    PackageSigningConfigurationError,
    load_package_signing_private_key,
)
from linuxlab.sync.exam_keys import NodeKeyError, get_node_encryption_key


def _require_central_capability():
    if not getattr(settings, "LINUXLAB_CAN_PLAN_EXAMS", False):
        raise CommandError("exam packages are not built on this deployment profile")


def _parse_uuid(raw, *, what):
    try:
        return uuid.UUID(raw)
    except (ValueError, AttributeError, TypeError) as exc:
        raise CommandError(f"{what} is not a valid UUID: {raw!r}") from exc


def _parse_opening_time(raw):
    problem = (
        f"--opens-at must be a date and time with its zone, "
        f"such as 2027-03-12T08:00:00+07:00: {raw!r}"
    )
    try:
        moment = datetime.datetime.fromisoformat(raw)
    except (ValueError, TypeError) as exc:
        raise CommandError(problem) from exc
    if moment.utcoffset() is None:
        raise CommandError(problem)
    return moment


class Command(BaseCommand):
    help = "Central exam package operator surface: build."

    def add_arguments(self, parser):
        subparsers = parser.add_subparsers(dest="action", required=True)

        # Every argument is a plain string and is parsed in handle(), after
        # the capability guard: argparse-level coercion would refuse a
        # malformed value before the guard had its say.
        build_parser = subparsers.add_parser("build")
        build_parser.add_argument("--session", required=True)
        build_parser.add_argument("--node", required=True)
        build_parser.add_argument("--opens-at", required=True)
        build_parser.add_argument("--actor", required=True)
        build_parser.add_argument("--output", required=True)

    @traced_command(component="publication")
    def handle(self, *args, **options):
        trace.annotate(
            object_type="exam_session",
            object_id=str(options.get("session") or "")[:100],
            scope={"node": str(options.get("node") or "")[:100]},
        )
        _require_central_capability()

        if options["action"] == "build":
            self._handle_build(options)
            return

    def _handle_build(self, options):
        session_id = _parse_uuid(options["session"], what="--session")
        node_id = _parse_uuid(options["node"], what="--node")
        planned_opening_at = _parse_opening_time(options["opens_at"])
        output = Path(options["output"])
        if not output.parent.is_dir():
            raise CommandError(f"output directory does not exist: {output.parent}")
        # Said early for the operator's sake; the write below is what
        # actually guarantees that nothing is ever overwritten.
        if output.exists():
            raise CommandError(f"output already exists: {output}")

        session = get_exam_session(session_id)
        if session is None:
            raise CommandError(f"exam session not found: {session_id}")
        actor = get_account_by_username(options["actor"])
        if actor is None:
            raise CommandError(f"account not found: {options['actor']!r}")

        try:
            signing_private_key = load_package_signing_private_key()
        except PackageSigningConfigurationError as exc:
            raise CommandError(f"signing configuration unavailable: {exc}") from exc
        try:
            node_public_key = get_node_encryption_key(node_id)
        except NodeKeyError as exc:
            raise CommandError(f"cannot encrypt for this Node: {exc}") from exc

        with transaction.atomic():
            try:
                content = export_session_for_node(
                    session,
                    actor=actor,
                    target_node_id=node_id,
                    planned_opening_at=planned_opening_at,
                )
            except PermissionDenied as exc:
                raise CommandError(f"export refused: {exc}") from exc
            except SessionStateError as exc:
                raise CommandError(f"the session is not ready for export: {exc}") from exc
            try:
                built = build_exam_package(
                    content.payload,
                    exam_session_public_id=content.exam_session_public_id,
                    target_node_id=content.target_node_id,
                    unlock_not_before=content.unlock_not_before,
                    node_public_key=node_public_key,
                    signing_private_key=signing_private_key,
                )
            except ExamPackageBuildError as exc:
                raise CommandError(f"package build failed: {exc}") from exc
            # Last, inside the transaction: a file that cannot be written
            # takes the record of the export back with it.
            _write_new_file_atomically(output, built.package_bytes)

        manifest = built.manifest
        self.stdout.write("Operation: build")
        self.stdout.write(f"Session: {manifest.exam_session_public_id}")
        self.stdout.write(f"Node: {manifest.target_node_id}")
        self.stdout.write(f"NodeKeyFingerprint: {public_key_fingerprint(node_public_key)}")
        self.stdout.write(f"UnlockNotBefore: {manifest.unlock_not_before.isoformat()}")
        self.stdout.write(f"PackageUUID: {manifest.package_uuid}")
        self.stdout.write(f"Output: {output}")
        self.stdout.write(f"UnlockCode: {format_unlock_code(built.unlock_code)}")
        self.stdout.write(
            "This code is shown only now and will not be shown again. Hand it to the "
            "invigilator of the session on a channel other than the one that carries the "
            "package. If it is lost, build the package again."
        )
