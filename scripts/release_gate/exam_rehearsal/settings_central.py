"""The Central profile for the exam acceptance run (Phase 2 backlog E14):
the real profile, on the run's clock and with the run's keys."""

from linuxlab.settings.central import *

INSTALLED_APPS = [
    "scripts.release_gate.exam_rehearsal.apps.ExamRehearsalConfig",
    *INSTALLED_APPS,
]
