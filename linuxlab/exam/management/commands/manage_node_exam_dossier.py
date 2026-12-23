"""Node operator surface for the session dossier (Phase 2 backlog E13;
ADR-017 point 9; ADR-019 point 3; requirement R43).

    manage.py manage_node_exam_dossier key
        Print the fingerprint and the PUBLIC half of this Node's dossier
        signing key, for `manage_sync_node set-dossier-key` on Central.

    manage.py manage_node_exam_dossier export --session <SESSION_UUID> \\
        --actor <ACCOUNT_UUID> --output-dir <DIRECTORY>
        Export the dossier of a closed session into a new file in the
        directory. `--actor` is the account, by its public id, of the
        invigilator or the school leader of the session on whose behalf
        the operator exports; the export is recorded in the session log
        under that account.

The file holds the paper, the ANSWER KEYS and the names of the
candidates. It is created readable by its owner only; encrypt it before
it leaves the Node.
"""

import hashlib
import os
import uuid
from pathlib import Path

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.management.base import BaseCommand, CommandError

from linuxlab.exam.dossier import DossierExportError, export_session_dossier
from linuxlab.exam.dossier_reader import read_dossier
from linuxlab.exam.sessions import SessionStateError, get_exam_session
from linuxlab.identity.services import get_account
from linuxlab.ops import trace
from linuxlab.ops.commands import traced_command
from linuxlab.sync.dossier_keys import (
    NodeSigningKeyConfigurationError,
    node_signing_key_fingerprint,
    node_signing_public_key_pem,
)


class Command(BaseCommand):
    help = "Node session dossier operator surface: key, export."

    def add_arguments(self, parser):
        subparsers = parser.add_subparsers(dest="action", required=True)
        subparsers.add_parser("key")
        export = subparsers.add_parser("export")
        export.add_argument("--session", required=True, help="The exam session's public id.")
        export.add_argument(
            "--actor", required=True, help="Public id of the account that exports."
        )
        export.add_argument("--output-dir", required=True, help="An existing directory.")

    @traced_command(component="exam")
    def handle(self, *args, **options):
        del args
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            raise CommandError(
                "this instance does not conduct exams (LINUXLAB_CAN_CONDUCT_EXAMS is off)"
            )
        try:
            if options["action"] == "key":
                self._handle_key()
            else:
                self._handle_export(options)
        except NodeSigningKeyConfigurationError as exc:
            raise CommandError(str(exc)) from None

    def _handle_key(self):
        self.stdout.write(f"fingerprint: {node_signing_key_fingerprint()}")
        self.stdout.write(node_signing_public_key_pem().decode("ascii"))

    def _handle_export(self, options):
        session = get_exam_session(options["session"])
        if session is None:
            raise CommandError("no exam session with this public id on this Node")
        trace.annotate(object_type="exam_session", object_id=str(session.public_id))
        actor = get_account(options["actor"])
        if actor is None:
            raise CommandError("no account with this public id on this Node")
        directory = Path(options["output_dir"])
        if not directory.is_dir():
            raise CommandError(f"{directory} is not a directory")
        # Only the Node's identity is needed, not its link to Central: a
        # Node exports with no Internet and with sync switched off.
        try:
            node_id = uuid.UUID(str(getattr(settings, "LINUXLAB_NODE_ID", None)))
        except ValueError:
            raise CommandError(
                "this Node's identity is not configured: set LINUXLAB_NODE_ID"
            ) from None
        try:
            exported = export_session_dossier(session, actor=actor, node_id=node_id)
        except PermissionDenied:
            raise CommandError(
                "exporting the dossier is not allowed for this account on this session"
            ) from None
        except (SessionStateError, DossierExportError) as exc:
            raise CommandError(str(exc)) from None

        path = directory / exported.file_name
        try:
            # O_EXCL: an existing file is never overwritten. 0600: the
            # file holds answer keys and names.
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(exported.archive)
        except OSError as exc:
            raise CommandError(
                f"the dossier was exported and recorded (manifest {exported.manifest_sha256}) "
                f"but could not be written to {path}: {exc.strerror}; export again"
            ) from None
        counts = read_dossier(exported.archive).manifest["counts"]
        self.stdout.write(f"dossier: {path}")
        self.stdout.write(f"sha256: {hashlib.sha256(exported.archive).hexdigest()}")
        self.stdout.write(f"manifest sha256: {exported.manifest_sha256}")
        self.stdout.write(f"signed by: {exported.key_fingerprint}")
        self.stdout.write(
            f"candidates: {counts['candidates']}, submissions: {counts['submissions']}, "
            f"gradings: {counts['gradings']}, events: {counts['events']}"
        )
        self.stdout.write(
            self.style.WARNING(
                "The file holds the paper, the answer keys and the candidates' names: "
                "keep it as a confidential record and encrypt it before it leaves the Node."
            )
        )
