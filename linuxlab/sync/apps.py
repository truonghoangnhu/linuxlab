from django.apps import AppConfig


class SyncConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "linuxlab.sync"

    def ready(self):
        # Task 14: importing enqueue.py registers the one real
        # activity.completed syncable-event contract (T14-D20, T14-D21)
        # at Django startup, rather than relying on some code path
        # happening to import it first.
        #
        # Corrective B Task 10: register sync's diagnostic provider FACTORY
        # (the class). No settings snapshot, DB query, key read or network
        # call happens at startup -- only when a diagnosis constructs one.
        from linuxlab.core.diagnostics import register_diagnostic_provider

        from . import enqueue  # noqa: F401
        from .diagnostics import SyncDiagnosticProvider

        register_diagnostic_provider("sync", SyncDiagnosticProvider)

        # ADR-016: say what this module's routes mean in trace terms. The
        # probe route is deliberately absent -- it writes nothing at all
        # (Corrective B spec section 7), a trace record included.
        from linuxlab.ops.routes import register_route

        register_route(
            "learn", component="learning", action="read",
            object_type="learning_path", object_kwarg="source_public_id",
        )  # fmt: skip
        register_route(
            "learn-activity", component="learning", action="read",
            object_type="activity", object_kwarg="activity_public_id",
        )  # fmt: skip
        register_route(
            "learn-activity-start", component="learning", action="create",
            object_type="activity", object_kwarg="activity_public_id",
        )  # fmt: skip
        register_route(
            "learn-attempt", component="learning", action="read",
            object_type="attempt", object_kwarg="attempt_public_id",
        )  # fmt: skip
        register_route(
            "learn-attempt-submit", component="learning", action="submit",
            object_type="attempt", object_kwarg="attempt_public_id",
        )  # fmt: skip
        register_route("sync-events", component="sync", action="sync", object_type="sync_batch")
