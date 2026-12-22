"""The app the settings modules of this package install first (Phase 2
backlog E14): it puts the run's clock in place of the machine's, and
points the four key files at the run's own directory -- /etc/linuxlab/keys
belongs to a real Node or Central and is never touched."""

import os
from pathlib import Path

from django.apps import AppConfig

from scripts.release_gate.exam_rehearsal.clock import install_clock

KEYS_DIRECTORY_VARIABLE = "LINUXLAB_GATE_KEYS_DIR"

# Importing this module is the first step of loading the apps: no model of
# LinuxLab has been imported yet.
install_clock()


class ExamRehearsalConfig(AppConfig):
    name = "scripts.release_gate.exam_rehearsal"
    label = "exam_rehearsal"

    def ready(self):
        from linuxlab.publication import signing
        from linuxlab.sync import dossier_keys, exam_keys, trust

        directory = Path(os.environ[KEYS_DIRECTORY_VARIABLE])
        for module, name in (
            (signing, "_SIGNING_KEY_PATH"),
            (trust, "_TRUST_ANCHOR_PATH"),
            (exam_keys, "_PRIVATE_KEY_PATH"),
            (dossier_keys, "_PRIVATE_KEY_PATH"),
        ):
            setattr(module, name, directory / getattr(module, name).name)
