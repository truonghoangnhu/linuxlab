"""Controlled Node registration administration (T14-D23; Corrective B Task
5): issue, rotate, and revoke only -- there is no self-service Node
enrollment, and no grace window.

Usage:
    manage.py manage_sync_node issue --name "Lab A"
    manage.py manage_sync_node issue --name "Lab A" --node-id <uuid>
    manage.py manage_sync_node rotate <node_uuid>
    manage.py manage_sync_node revoke <node_uuid>
"""

import uuid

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

        # ADR-016: a privileged credential change may state why; the text is
        # kept in the operations trace, never the secret itself.
        for sub_parser in (issue_parser, rotate_parser, revoke_parser):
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
