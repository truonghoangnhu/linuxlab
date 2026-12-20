"""Node operator surface for exam packages (Phase 2 backlog E11; ADR-019
points 1, 3 and 8).

    manage.py manage_node_exam_package key
        Print the fingerprint and the PUBLIC half of this Node's exam
        encryption key, for `manage_sync_node set-exam-key` on Central.

    manage.py manage_node_exam_package import --file <package.llpkg>
        Verify a package against Central's key and keep it on this Node,
        LOCKED. Nothing of its session is installed: that happens when
        the unlock code is typed on the page /exam/unlock/.

The command never asks for, prints or stores an unlock code.
"""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from linuxlab.exam.packages import (
    REFUSED_OTHER_NODE,
    REFUSED_OTHER_NODE_KEY,
    PackageRefused,
    store_exam_package,
)
from linuxlab.ops import trace
from linuxlab.ops.commands import traced_command
from linuxlab.publication.exam_package import verify_exam_package
from linuxlab.publication.package import PackageVerificationError
from linuxlab.sync.configuration import SyncConfigurationError, load_node_identity
from linuxlab.sync.exam_keys import (
    NodeKeyConfigurationError,
    node_encryption_key_fingerprint,
    node_encryption_public_key_pem,
)
from linuxlab.sync.trust import PackageTrustConfigurationError, load_package_trusted_public_key

_REFUSALS = {
    REFUSED_OTHER_NODE: "the package was built for another Node",
    REFUSED_OTHER_NODE_KEY: (
        "the package was built for another key than this Node holds; register this "
        "Node's current key on Central and build the package again"
    ),
}


def _key_fingerprint():
    try:
        return node_encryption_key_fingerprint()
    except NodeKeyConfigurationError as exc:
        raise CommandError(str(exc)) from exc


class Command(BaseCommand):
    help = "Node exam package operator surface: key, import."

    def add_arguments(self, parser):
        subparsers = parser.add_subparsers(dest="action", required=True)
        subparsers.add_parser("key")
        import_parser = subparsers.add_parser("import")
        import_parser.add_argument("--file", required=True)

    @traced_command(component="exam")
    def handle(self, *args, **options):
        trace.annotate(object_type="exam_package")
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            raise CommandError("exam packages are not handled on this deployment profile")
        if options["action"] == "key":
            self._handle_key()
            return
        if options["action"] == "import":
            self._handle_import(options)
            return

    def _handle_key(self):
        fingerprint = _key_fingerprint()
        self.stdout.write(f"fingerprint: {fingerprint}")
        self.stdout.write(node_encryption_public_key_pem().decode("ascii"))

    def _handle_import(self, options):
        path = Path(options["file"])
        try:
            package_bytes = path.read_bytes()
        except OSError as exc:
            raise CommandError(f"cannot read {path}: {exc.strerror}") from exc
        try:
            trusted_public_key = load_package_trusted_public_key()
        except PackageTrustConfigurationError as exc:
            raise CommandError(f"trust anchor unavailable: {exc}") from exc
        try:
            verified = verify_exam_package(package_bytes, trusted_public_key)
        except PackageVerificationError as exc:
            raise CommandError(f"package rejected: {exc}") from exc
        try:
            node_id = load_node_identity()
        except SyncConfigurationError as exc:
            raise CommandError(f"this Node's identity is not configured: {exc}") from exc
        try:
            package = store_exam_package(
                verified, node_id=node_id, node_key_fingerprint=_key_fingerprint()
            )
        except PackageRefused as refused:
            raise CommandError(
                f"package rejected: {_REFUSALS.get(refused.reason, str(refused))}"
            ) from refused

        trace.annotate(object_id=str(package.exam_session_public_id))
        self.stdout.write("Operation: import")
        self.stdout.write(f"Session: {package.exam_session_public_id}")
        self.stdout.write(f"PackageUUID: {package.package_uuid}")
        self.stdout.write(f"UnlockNotBefore: {package.unlock_not_before.isoformat()}")
        self.stdout.write(f"State: {package.state}")
