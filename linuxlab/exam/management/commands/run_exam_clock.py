"""The exam clock of a Node (Phase 2 backlog E7; ADR-017 point 6).

Usage:
    manage.py run_exam_clock --once   # one pass, for an operator or a test
    manage.py run_exam_clock          # continuous, for the service manager

Each pass releases the paper of every open session whose set time has
come and ends every attempt whose time is up -- also when no candidate's
browser is asking any more (requirement R27). It runs beside the web
process, in the manner of `sync_events`; nothing runs in a background
thread of the web process.
"""

import signal
import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from linuxlab.exam.clock import advance_open_sessions

_PASS_INTERVAL_SECONDS = 2


class Command(BaseCommand):
    help = "Release scheduled exam papers and end attempts whose time is up, once or continuously."

    _running = True

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Run a single pass and exit.")

    def _handle_stop_signal(self, signum, frame):
        del signum, frame
        self._running = False

    def _pass(self):
        released, ended = advance_open_sessions()
        return f"released={released} ended={ended}", bool(released or ended)

    def handle(self, *args, **options):
        del args
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            raise CommandError(
                "LINUXLAB_CAN_CONDUCT_EXAMS is not set: exam sessions are not conducted "
                "on this deployment profile"
            )
        if options.get("once"):
            line, _ = self._pass()
            self.stdout.write(line)
            return

        self._running = True
        signal.signal(signal.SIGTERM, self._handle_stop_signal)
        signal.signal(signal.SIGINT, self._handle_stop_signal)
        while self._running:
            line, changed = self._pass()
            # A pass with nothing due is not worth a line every two seconds.
            if changed:
                self.stdout.write(line)
            time.sleep(_PASS_INTERVAL_SECONDS)
