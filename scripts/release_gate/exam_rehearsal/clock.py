"""The clock on the wall of the acceptance run (Phase 2 backlog E14).

The acceptance case of docs/plans/Phase2-Exam-Requirements.md section 4
lasts more than an hour. The run does not wait for it: one small file
holds the time, every process of the run reads it instead of the
machine's clock, and only the driver moves it. Time stands still between
two moves, so "T+21:30" is exactly T+21:30 in every process.

Only the settings modules of this package put the clock in place. No
deployment profile knows it.
"""

import datetime
import os
from pathlib import Path

CLOCK_FILE_VARIABLE = "LINUXLAB_GATE_CLOCK_FILE"


class RehearsalClock:
    def __init__(self, path):
        self.path = Path(path)

    def set(self, moment):
        """Move the clock. The file is replaced in one step, so a process
        never reads half a time."""
        if moment.utcoffset() is None:
            raise ValueError("the time must carry its zone")
        fresh = self.path.with_name(self.path.name + ".new")
        fresh.write_text(moment.astimezone(datetime.UTC).isoformat())
        os.replace(fresh, self.path)

    def now(self):
        return datetime.datetime.fromisoformat(self.path.read_text())


def install_clock():
    """Make django.utils.timezone.now() read the file. Called before any
    model module is imported: a field default holds the function itself."""
    from django.utils import timezone

    timezone.now = RehearsalClock(os.environ[CLOCK_FILE_VARIABLE]).now
