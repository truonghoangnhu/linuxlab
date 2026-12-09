from django.apps import AppConfig


class OpsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "linuxlab.ops"
    verbose_name = "Operations trace, incidents and bugs"

    def ready(self):
        # Register the one ops sync contract (Node incidents -> Central)
        # through sync's public contract registry, at startup, exactly as
        # sync registers activity.completed.
        from . import reports, sync_bridge  # noqa: F401
