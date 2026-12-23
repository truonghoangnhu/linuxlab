"""Node operator surface for kiosk credentials (Phase 2 backlog E19;
ADR-020 point 6; docs/operator/exam-mode-kiosk.md).

    manage.py manage_node_kiosk_credential check
        Whether this Node can issue and verify kiosk credentials.

    manage.py manage_node_kiosk_credential issue --csr M01.csr M02.csr
        Sign the certificate requests the workstations made and write
        each certificate beside its request. All of them or none.

    manage.py manage_node_kiosk_credential list
        Every credential, in force or not.

    manage.py manage_node_kiosk_credential revoke --workstation M02 --reason "..."
        End one at once.

The command never reads, asks for or prints a workstation's private key,
and never prints the token of the reverse proxy.
"""

import datetime
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from linuxlab.exam.kiosk import (
    DEFAULT_DAYS,
    KioskConfigurationError,
    KioskCredentialError,
    certificate_authority,
    issue_credential,
    revoke_credential,
    verification_problem,
)
from linuxlab.exam.models import ExamKioskCredential
from linuxlab.ops import trace
from linuxlab.ops.commands import traced_command

_ENDS_SOON = datetime.timedelta(days=14)


class Command(BaseCommand):
    help = "Node kiosk credential operator surface: check, issue, list, revoke."

    def add_arguments(self, parser):
        subparsers = parser.add_subparsers(dest="action", required=True)
        subparsers.add_parser("check")
        subparsers.add_parser("list")
        issue = subparsers.add_parser("issue")
        issue.add_argument("--csr", required=True, nargs="+", metavar="FILE")
        issue.add_argument("--days", type=int, default=DEFAULT_DAYS)
        issue.add_argument(
            "--replace-reason",
            default="",
            help="Replace a credential in force, and why; the earlier one is revoked.",
        )
        revoke = subparsers.add_parser("revoke")
        revoke.add_argument("--workstation", required=True)
        revoke.add_argument("--reason", required=True)

    @traced_command(component="exam")
    def handle(self, *args, **options):
        trace.annotate(object_type="kiosk_credential")
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            raise CommandError("kiosk credentials are not handled on this deployment profile")
        try:
            getattr(self, f"_handle_{options['action']}")(options)
        except (KioskConfigurationError, KioskCredentialError) as exc:
            raise CommandError(str(exc)) from exc

    def _handle_check(self, options):
        certificate = certificate_authority()
        problem = verification_problem()
        if problem:
            raise CommandError(problem)
        self.stdout.write(
            f"kiosk authority: {certificate.subject.rfc4514_string()}, "
            f"until {certificate.not_valid_after_utc.date().isoformat()}"
        )
        self.stdout.write("OK: this Node can issue and verify kiosk credentials")

    def _handle_issue(self, options):
        requests = []
        for name in options["csr"]:
            path = Path(name)
            target = path.with_suffix(".crt")
            if target.exists() or target.is_symlink():
                raise CommandError(f"{target} exists already and is not overwritten")
            try:
                requests.append((path, target, path.read_bytes()))
            except OSError as exc:
                raise CommandError(f"cannot read {path}: {exc.strerror}") from exc
        written = []
        try:
            with transaction.atomic():
                for path, target, content in requests:
                    try:
                        credential, certificate_pem = issue_credential(
                            content,
                            days=options["days"],
                            replace_reason=options["replace_reason"],
                        )
                    except KioskCredentialError as exc:
                        raise CommandError(f"{path}: {exc}") from exc
                    with target.open("xb") as handle:
                        written.append(target)
                        handle.write(certificate_pem)
                    self.stdout.write(
                        f"{credential.workstation_label}: {target}, "
                        f"until {credential.not_after.date().isoformat()}"
                    )
        except OSError as exc:
            self._take_back(written)
            raise CommandError(f"cannot write a certificate: {exc.strerror}") from exc
        except BaseException:
            self._take_back(written)
            raise

    @staticmethod
    def _take_back(written):
        # Nothing was stored, so no file is left that looks issued.
        for target in written:
            target.unlink(missing_ok=True)

    def _handle_list(self, options):
        now = timezone.now()
        for credential in ExamKioskCredential.objects.order_by("workstation_label", "issued_at"):
            if credential.revoked_at is not None:
                state = f"revoked {credential.revoked_at.date().isoformat()}: "
                state += credential.revoke_reason
            elif credential.not_after <= now:
                state = "expired"
            elif credential.not_after <= now + _ENDS_SOON:
                state = "in force, ENDS SOON"
            else:
                state = "in force"
            self.stdout.write(
                f"{credential.workstation_label}  until {credential.not_after.date().isoformat()}  "
                f"{credential.fingerprint[:16]}  {state}"
            )

    def _handle_revoke(self, options):
        trace.annotate(object_id=options["workstation"][:20])
        credential = revoke_credential(options["workstation"], reason=options["reason"])
        self.stdout.write(f"revoked: {credential.workstation_label}")
