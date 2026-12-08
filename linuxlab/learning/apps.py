from django.apps import AppConfig


class LearningConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "linuxlab.learning"

    def ready(self):
        # ADR-016: say what this module's route means in trace terms.
        from linuxlab.ops.routes import register_route

        register_route("claim-progress", component="learning", action="create", object_type="progress_claim")
