from django.apps import AppConfig


class ExamConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "linuxlab.exam"
    verbose_name = "Exam engine"

    def ready(self):
        # The sync contract of sealed submissions, and what Central does
        # with the ones it receives (Phase 2 backlog E12).
        from linuxlab.exam import results

        results.register()
