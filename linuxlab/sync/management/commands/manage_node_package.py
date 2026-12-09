import uuid
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from linuxlab.activities.default_registry import build_default_activity_registry
from linuxlab.ops import trace
from linuxlab.ops.commands import traced_command
from linuxlab.publication.package import PackageVerificationError, verify_package
from linuxlab.sync.services import PackageImportError, import_package
from linuxlab.sync.trust import PackageTrustConfigurationError, load_package_trusted_public_key


def _require_node_capability():
    if not getattr(settings, "LINUXLAB_CAN_IMPORT_PACKAGES", False):
        raise CommandError(
            "package verify/import is not permitted on this deployment profile"
        )


def _parse_uuid(raw, *, what):
    try:
        return uuid.UUID(raw)
    except (ValueError, AttributeError, TypeError) as exc:
        raise CommandError(f"{what} is not a valid UUID: {raw!r}") from exc


def _parse_version(raw, *, what):
    try:
        version = int(raw)
    except (ValueError, TypeError) as exc:
        raise CommandError(f"{what} is not a valid version number: {raw!r}") from exc
    if version < 1:
        raise CommandError(f"{what} is not a valid version number: {raw!r}")
    return version


def _load_trust_anchor():
    try:
        return load_package_trusted_public_key()
    except PackageTrustConfigurationError as exc:
        raise CommandError(f"trust anchor unavailable: {exc}") from exc


class Command(BaseCommand):
    help = "Node package operator surface: verify, import, status."

    def add_arguments(self, parser):
        subparsers = parser.add_subparsers(dest="action", required=True)

        verify_parser = subparsers.add_parser("verify")
        verify_parser.add_argument("--file", required=True)

        import_parser = subparsers.add_parser("import")
        import_parser.add_argument("--file", required=True)

        status_parser = subparsers.add_parser("status")
        status_parser.add_argument("--package-type")
        status_parser.add_argument("--source-public-id")
        status_parser.add_argument("--package-version")

        activate_parser = subparsers.add_parser("activate")
        activate_parser.add_argument("--package-type", required=True)
        activate_parser.add_argument("--source-public-id", required=True)
        activate_parser.add_argument("--package-version", required=True)

        rollback_parser = subparsers.add_parser("rollback")
        rollback_parser.add_argument("--package-type", required=True)
        rollback_parser.add_argument("--source-public-id", required=True)

    @traced_command(component="sync")
    def handle(self, *args, **options):
        trace.annotate(
            object_type="installed_package",
            object_id=str(options.get("source_public_id") or "")[:100],
            scope={
                "package_type": str(options.get("package_type") or ""),
                "package_version": str(options.get("package_version") or ""),
            },
        )
        _require_node_capability()

        if options["action"] == "verify":
            self._handle_verify(options)
            return

        if options["action"] == "import":
            self._handle_import(options)
            return

        if options["action"] == "status":
            self._handle_status(options)
            return

        if options["action"] == "activate":
            self._handle_activate(options)
            return

        if options["action"] == "rollback":
            self._handle_rollback(options)
            return

    def _handle_verify(self, options):
        trusted_public_key = _load_trust_anchor()

        try:
            package_bytes = Path(options["file"]).read_bytes()
        except OSError as exc:
            raise CommandError(
                f"failed to read package file at {options['file']}: {exc.strerror}"
            ) from exc

        registry = build_default_activity_registry()

        try:
            verified = verify_package(package_bytes, registry, trusted_public_key)
        except PackageVerificationError as exc:
            raise CommandError(f"package verification failed: {exc}") from exc

        self.stdout.write("Operation: verify")
        self.stdout.write(f"PackageType: {verified.manifest.package_type}")
        self.stdout.write(f"Source: {verified.manifest.package_uuid}")
        self.stdout.write(f"Version: {verified.manifest.package_version}")

    def _handle_import(self, options):
        trusted_public_key = _load_trust_anchor()

        try:
            package_bytes = Path(options["file"]).read_bytes()
        except OSError as exc:
            raise CommandError(
                f"failed to read package file at {options['file']}: {exc.strerror}"
            ) from exc

        registry = build_default_activity_registry()

        try:
            installed = import_package(package_bytes, registry, trusted_public_key)
        except PackageImportError as exc:
            raise CommandError(f"package import failed: {exc}") from exc

        self.stdout.write("Operation: import")
        self.stdout.write(f"PackageType: {installed.package_type}")
        self.stdout.write(f"Source: {installed.source_public_id}")
        self.stdout.write(f"Version: {installed.package_version}")
        self.stdout.write(f"State: {installed.state}")

    def _handle_status(self, options):
        from linuxlab.sync.models import InstalledPackage

        package_type = options["package_type"]
        source_public_id_raw = options["source_public_id"]
        package_version_raw = options["package_version"]

        if package_version_raw is not None and source_public_id_raw is None:
            raise CommandError("--package-version requires --source-public-id")

        queryset = InstalledPackage.objects.all()

        if source_public_id_raw is not None:
            source_public_id = _parse_uuid(source_public_id_raw, what="--source-public-id")
            queryset = queryset.filter(source_public_id=source_public_id)

        if package_type is not None:
            queryset = queryset.filter(package_type=package_type)

        if package_version_raw is not None:
            package_version = _parse_version(package_version_raw, what="--package-version")
            queryset = queryset.filter(package_version=package_version)

        rows = queryset.order_by("package_type", "source_public_id", "package_version")

        for row in rows:
            self.stdout.write("Operation: status")
            self.stdout.write(f"PackageType: {row.package_type}")
            self.stdout.write(f"Source: {row.source_public_id}")
            self.stdout.write(f"Version: {row.package_version}")
            self.stdout.write(f"State: {row.state}")

    def _handle_activate(self, options):
        from linuxlab.sync.models import InstalledPackage
        from linuxlab.sync.services import PackageActivationError, activate_package

        source_public_id = _parse_uuid(options["source_public_id"], what="--source-public-id")
        package_version = _parse_version(options["package_version"], what="--package-version")

        try:
            package = InstalledPackage.objects.get(
                package_type=options["package_type"],
                source_public_id=source_public_id,
                package_version=package_version,
            )
        except InstalledPackage.DoesNotExist as exc:
            raise CommandError(
                f"no installed artifact for {options['package_type']!r} / "
                f"{source_public_id} / version {package_version}"
            ) from exc

        try:
            activated = activate_package(package)
        except PackageActivationError as exc:
            # Never forward str(exc) verbatim: at least one real
            # activate_package() rejection embeds the local
            # InstalledPackage database primary key
            # ("InstalledPackage {pk} has no staged publication
            # artifact..."), which must never cross the operator
            # boundary. Build a new operator-safe message from only the
            # canonical identity this command already trusts (the
            # selectors the operator supplied), not from the package row
            # or the internal exception text.
            raise CommandError(
                f"activation failed for PackageType={options['package_type']!r} "
                f"Source={source_public_id} Version={package_version}: "
                "package is not eligible for activation"
            ) from exc

        self.stdout.write("Operation: activate")
        self.stdout.write(f"PackageType: {activated.package_type}")
        self.stdout.write(f"Source: {activated.source_public_id}")
        self.stdout.write(f"Version: {activated.package_version}")
        self.stdout.write(f"State: {activated.state}")

    def _handle_rollback(self, options):
        from linuxlab.sync.services import PackageRollbackError, rollback_package

        source_public_id = _parse_uuid(options["source_public_id"], what="--source-public-id")

        try:
            rolled_back = rollback_package(options["package_type"], source_public_id)
        except PackageRollbackError as exc:
            raise CommandError(f"rollback failed: {exc}") from exc

        self.stdout.write("Operation: rollback")
        self.stdout.write(f"PackageType: {rolled_back.package_type}")
        self.stdout.write(f"Source: {rolled_back.source_public_id}")
        self.stdout.write(f"Version: {rolled_back.package_version}")
        self.stdout.write(f"State: {rolled_back.state}")
