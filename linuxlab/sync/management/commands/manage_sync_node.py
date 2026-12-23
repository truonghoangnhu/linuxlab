"""Controlled Node registration administration (T14-D23; Corrective B Task
5): issue, rotate, and revoke only -- there is no self-service Node
enrollment, and no grace window.

Usage:
    manage.py manage_sync_node issue --name "Lab A"
    manage.py manage_sync_node issue --name "Lab A" --node-id <uuid>
    manage.py manage_sync_node rotate <node_uuid>
    manage.py manage_sync_node revoke <node_uuid>
    manage.py manage_sync_node set-exam-key <node_uuid> --public-key-file <pem>
    manage.py manage_sync_node set-dossier-key <node_uuid> --public-key-file <pem>

`set-exam-key` (ADR-019 point 3) registers the PUBLIC half of a Node's
exam encryption key. The operator compares the fingerprint it prints with
the one `manage.py manage_node_exam_package key` prints on the Node.

`set-dossier-key` (ADR-019 point 3; ADR-017 point 9) registers the PUBLIC
half of the key a Node signs its session dossiers with. The fingerprint
to compare is the one `manage.py manage_node_exam_dossier key` prints on
the Node. A key it replaces stays known, so older dossiers still verify.
"""

import uuid
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from linuxlab.ops import trace
from linuxlab.ops.commands import traced_command
from linuxlab.sync.authentication import (
    NodeRegistrationError,
    issue_node_registration,
    revoke_node_registration,
    rotate_node_credential,
)
from linuxlab.sync.capabilities import can_receive_sync_events
from linuxlab.sync.dossier_keys import NodeSigningKeyError, register_node_signing_key
from linuxlab.sync.exam_keys import NodeKeyError, register_node_encryption_key

# Fixed, safe, state-free, CLI-owned CommandError text per action
# (Corrective B Task 5 fix round 2 / I3): never interpolate str(exc) --
# the service layer's exact wording is an internal implementation
# detail, not a CLI contract -- and never describe WHY, since the same
# text must stay accurate (and non-disclosing) across every underlying
# NodeRegistrationError cause for that action (unknown node, already
# active, an unusable ACTIVE registration, a disabled capability, etc).
_ISSUE_FAILED_MESSAGE = "node registration issue failed"
_ROTATE_FAILED_MESSAGE = "node credential rotation failed"
_REVOKE_FAILED_MESSAGE = "node registration revoke failed"


class Command(BaseCommand):
    help = "Issue, rotate, or revoke a Node sync credential."

    def add_arguments(self, parser):
        subparsers = parser.add_subparsers(dest="action", required=True)

        issue_parser = subparsers.add_parser("issue", help="Provision a new Node registration.")
        issue_parser.add_argument("--name", required=True, help="Human-readable Node label.")
        issue_parser.add_argument(
            "--node-id",
            type=uuid.UUID,
            default=None,
            help=(
                "Explicit logical node UUID to (re)provision; only valid when that "
                "node currently has zero ACTIVE registrations."
            ),
        )

        rotate_parser = subparsers.add_parser("rotate", help="Rotate an existing Node's secret.")
        rotate_parser.add_argument("node_id", type=uuid.UUID)

        revoke_parser = subparsers.add_parser("revoke", help="Immediately disable a Node.")
        revoke_parser.add_argument("node_id", type=uuid.UUID)

        exam_key_parser = subparsers.add_parser(
            "set-exam-key", help="Register the public half of a Node's exam encryption key."
        )
        exam_key_parser.add_argument("node_id", type=uuid.UUID)
        exam_key_parser.add_argument(
            "--public-key-file", required=True, help="X25519 public key of the Node, in PEM."
        )

        dossier_key_parser = subparsers.add_parser(
            "set-dossier-key",
            help="Register the public half of the key a Node signs its dossiers with.",
        )
        dossier_key_parser.add_argument("node_id", type=uuid.UUID)
        dossier_key_parser.add_argument(
            "--public-key-file", required=True, help="Ed25519 public key of the Node, in PEM."
        )

        # ADR-016: a privileged credential change may state why; the text is
        # kept in the operations trace, never the secret itself.
        for sub_parser in (
            issue_parser,
            rotate_parser,
            revoke_parser,
            exam_key_parser,
            dossier_key_parser,
        ):
            sub_parser.add_argument("--reason", default="", help="Why (kept in the operations trace).")

    def _print_secret_once(self, credential):
        self.stdout.write(f"node_id: {credential.node_id}")
        self.stdout.write(f"secret: {credential.secret}")
        self.stdout.write(
            self.style.WARNING("Store this secret now -- it will not be shown again.")
        )

    @traced_command(component="sync")
    def handle(self, *args, **options):
        trace.annotate(
            object_type="node_registration",
            object_id=str(options.get("node_id") or ""),
            reason=options.get("reason") or "",
        )
        if not can_receive_sync_events():
            raise CommandError(
                "Node credential provisioning is not enabled on this deployment profile"
            )

        action = options["action"]

        if action == "issue":
            try:
                credential = issue_node_registration(
                    options["name"], node_id=options["node_id"]
                )
            except NodeRegistrationError:
                raise CommandError(_ISSUE_FAILED_MESSAGE) from None
            trace.annotate(object_id=str(credential.node_id))
            self._print_secret_once(credential)
            return

        if action == "rotate":
            try:
                credential = rotate_node_credential(options["node_id"])
            except NodeRegistrationError:
                raise CommandError(_ROTATE_FAILED_MESSAGE) from None
            self._print_secret_once(credential)
            return

        if action == "revoke":
            try:
                revoke_node_registration(options["node_id"])
            except NodeRegistrationError:
                raise CommandError(_REVOKE_FAILED_MESSAGE) from None
            self.stdout.write(self.style.SUCCESS(f"revoked {options['node_id']}"))
            return

        if action == "set-exam-key":
            self._set_exam_key(options)
            return

        if action == "set-dossier-key":
            self._set_dossier_key(options)
            return

    @staticmethod
    def _read_public_key_file(options):
        key_path = Path(options["public_key_file"])
        try:
            return key_path.read_bytes()
        except OSError as exc:
            raise CommandError(f"cannot read {key_path}: {exc.strerror}") from exc

    def _set_dossier_key(self, options):
        public_key_pem = self._read_public_key_file(options)
        try:
            registered = register_node_signing_key(options["node_id"], public_key_pem)
        except NodeSigningKeyError as exc:
            # Nothing here is secret: the operator is told what was wrong.
            raise CommandError(f"dossier key not registered: {exc}") from exc
        self.stdout.write(f"node_id: {registered.node_id}")
        self.stdout.write(f"fingerprint: {registered.fingerprint}")
        if registered.unchanged:
            self.stdout.write("unchanged: this key was already the Node's dossier key")
        if registered.replaced_fingerprint:
            self.stdout.write(f"replaced: {registered.replaced_fingerprint}")
        self.stdout.write(
            self.style.WARNING(
                "Compare this fingerprint with the one shown on the Node before "
                "relying on a dossier it signs."
            )
        )

    def _set_exam_key(self, options):
        public_key_pem = self._read_public_key_file(options)
        try:
            registered = register_node_encryption_key(options["node_id"], public_key_pem)
        except NodeKeyError as exc:
            # Unlike the credential actions above, nothing here is secret:
            # the operator is told what was wrong with the key or the Node.
            raise CommandError(f"exam key not registered: {exc}") from exc
        self.stdout.write(f"node_id: {registered.node_id}")
        self.stdout.write(f"fingerprint: {registered.fingerprint}")
        if registered.unchanged:
            self.stdout.write("unchanged: this key was already the Node's exam key")
        if registered.replaced_fingerprint:
            self.stdout.write(f"replaced: {registered.replaced_fingerprint}")
        self.stdout.write(
            self.style.WARNING(
                "Compare this fingerprint with the one shown on the Node before building a package."
            )
        )
