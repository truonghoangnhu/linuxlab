"""Task 14 Node outbox sync worker (T14-D01, T14-D02, T14-D16, T14-D17),
plus Corrective B Task 9's explicit `requeue` operator adapter (approved
spec §15).

Usage:
    manage.py sync_events --once   # single flush cycle, for admin/testing
    manage.py sync_events          # continuous loop, for service-manager use
    manage.py sync_events requeue --event-id <EVENT_UUID>
                                    # explicit reset of one dead_letter row
    manage.py sync_events requeue --all [--event-type-prefix exam.]
                                  [--cause outage|authentication]
                                    # explicit reset of the dead_letter rows an
                                    # outage left (or a refused credential), all
                                    # or one family of events (Phase 2 E12);
                                    # never the events Central rejected

No background thread runs inside the Django web process (T14-D02);
this is a separate, explicitly supervised process. `requeue` is mutually
exclusive with worker execution -- it dispatches to
linuxlab.sync.outbox.requeue_outbox_message() and returns immediately,
before any worker loop, signal-handler, or transport setup; it never
sends the event itself.
"""

import signal
import time
import uuid

from django.core.management.base import BaseCommand, CommandError

from linuxlab.ops import reports as ops_reports
from linuxlab.ops import trace
from linuxlab.ops.commands import traced_command
from linuxlab.sync.configuration import SyncConfigurationError, load_sync_configuration
from linuxlab.sync.dead_letters import (
    BULK_REQUEUE_CATEGORIES,
    CAUSE_OUTAGE,
    dead_letter_guidance,
    dead_letter_summary,
)
from linuxlab.sync.outbox import (
    OutboxRequeueError,
    flush_outbox,
    requeue_dead_letters,
    requeue_outbox_message,
)
from linuxlab.sync.transports import HttpSyncTransport

_IDLE_SLEEP_SECONDS = 5
_AUTH_FAULT_SLEEP_SECONDS = 60
_REQUEUE_ACTION = "requeue"
_INVALID_EVENT_ID_MESSAGE = "invalid event identifier"


def flush_cycle(transport, configuration, *, now=None):
    """One worker cycle. Returns the FlushSummary of the BUSINESS events --
    exactly what a cycle returned before ADR-016 -- from exactly one call
    of flush_outbox(), as before. The summary line an operator (and the
    release gate) reads therefore still counts learner results only.

    The operations module's own status reports (`ops.*`) use the same
    Outbox and the same transport, but are prepared and sent by ops, around
    that one call:

      1. ops prepares its reports (and re-arms its own dead-lettered ones);
      2. flush_outbox() sends the business events -- everything not `ops.*`;
      3. ops sends its own events, unless step 2 just showed that Central
         cannot be reached or refuses the credential (no point spending
         their retry budget on a channel known to be down).

    Nothing in steps 1 and 3 can stop or alter step 2."""
    limits = {
        "max_events": configuration.batch_max_events,
        "max_bytes": configuration.batch_max_bytes,
        "lease_seconds": configuration.lease_seconds,
    }
    try:
        ops_reports.prepare_cycle()
    except Exception as exc:  # noqa: BLE001 -- reporting must never block delivery
        trace.fallback_logger.error("OPS_REPORT_PREPARE_FAILED error=%s", type(exc).__name__)
    if now is not None:
        limits["now"] = now
    summary = flush_outbox(transport, exclude_event_type_prefix=ops_reports.OPS_EVENT_PREFIX, **limits)
    channel_down = summary.auth_fault or summary.protocol_fault or summary.released_transient
    if not channel_down:
        try:
            ops_reports.flush_reports(transport, **limits)
        except Exception as exc:  # noqa: BLE001 -- see above
            trace.fallback_logger.error("OPS_REPORT_FLUSH_FAILED error=%s", type(exc).__name__)
    return summary


class Command(BaseCommand):
    help = "Flush this Node's sync Outbox to Central, once or continuously."

    _running = True

    def add_arguments(self, parser):
        parser.add_argument(
            "action",
            nargs="?",
            choices=[_REQUEUE_ACTION],
            default=None,
            help="Optional explicit operator action. 'requeue' resets one "
            "dead_letter Outbox row to pending; omit for ordinary worker use.",
        )
        parser.add_argument(
            "--once", action="store_true", help="Run a single flush cycle and exit."
        )
        parser.add_argument(
            "--event-id",
            default=None,
            help="Outbox event_id (UUID) to reset. Only with the 'requeue' action, "
            "which needs either this or --all.",
        )
        parser.add_argument(
            "--all",
            action="store_true",
            dest="all_dead_letters",
            help="With 'requeue': reset the dead_letter Outbox rows of one cause "
            "(see --cause) instead of one row.",
        )
        parser.add_argument(
            "--cause",
            default=None,
            choices=sorted(BULK_REQUEUE_CATEGORIES),
            help="With 'requeue --all': which dead letters to reset -- 'outage' "
            "(the default: retries ran out while Central was unreachable) or "
            "'authentication' (the Node credential was refused and is now fixed). "
            "Events Central permanently rejected are never reset in bulk.",
        )
        parser.add_argument(
            "--event-type-prefix",
            default=None,
            help="With 'requeue --all': reset only the dead_letter rows whose event "
            "type begins with this text, for example 'exam.'.",
        )

    def _load_configuration(self):
        try:
            return load_sync_configuration(purpose="worker")
        except SyncConfigurationError as exc:
            raise CommandError(str(exc)) from None

    def _build_transport(self, configuration=None):
        configuration = configuration if configuration is not None else self._load_configuration()
        credentials = configuration.credentials
        return HttpSyncTransport(
            credentials.central_url,
            credentials.node_id,
            credentials.secret,
            allow_insecure_http=credentials.allow_insecure_http,
        )

    def _handle_stop_signal(self, signum, frame):
        del signum, frame
        self._running = False

    def _report(self, summary):
        self.stdout.write(
            f"claimed={summary.claimed} delivered={summary.delivered} "
            f"dead_lettered={summary.dead_lettered} "
            f"released_transient={summary.released_transient} "
            f"released_auth_failure={summary.released_auth_failure} "
            f"auth_fault={summary.auth_fault} protocol_fault={summary.protocol_fault}"
        )
        if summary.dead_lettered:
            # Phase 2 backlog E12 (requirement R29; review finding F06): an
            # event that stopped being retried needs the operator, so say
            # it where the operator reads -- per cause, because what to do
            # differs: after an outage a requeue, after a rejection an
            # investigation and no blind resend.
            self._warn_dead_letters("stopped being retried (dead_letter)")
        if summary.protocol_fault:
            # Corrective B Task 8: a deterministic 400 (PERMANENT_REJECTION)
            # means Central rejected the request itself as malformed --
            # every claimed event in that batch dead-letters immediately
            # and will not resolve on its own, so surface it distinctly
            # rather than letting it blend into ordinary transient-failure
            # log noise.
            self.stderr.write(
                self.style.WARNING(
                    "sync_events: Central rejected a request as malformed (HTTP 400); "
                    "the claimed event(s) in that batch were dead-lettered and this "
                    "will not resolve on its own -- investigate the Node/Central "
                    "protocol version mismatch or a local batching defect"
                )
            )

    def _warn_dead_letters(self, what, *, skip=()):
        """One stderr line per cause of the business dead letters this
        Node holds (the ops module re-arms its own): how many, and the
        first response of linuxlab.sync.dead_letters for that cause."""
        waiting = dead_letter_summary(exclude_event_type_prefix=ops_reports.OPS_EVENT_PREFIX)
        for cause, count in waiting.items():
            if cause in skip:
                continue
            self.stderr.write(
                self.style.WARNING(
                    f"sync_events: {count} event(s) {what}, cause: {cause}. "
                    f"{dead_letter_guidance(cause)}"
                )
            )

    def _trace_cycle(self, summary):
        """ADR-016: one OperationRecord per flush cycle that had something
        to send -- idle polls are not recorded. Per-event delivery state
        (attempts, last failure) stays where it already lives, on the
        Outbox row; an event that stops being retried files its own
        incident in linuxlab.sync.outbox."""
        if summary.claimed == 0 and not (summary.auth_fault or summary.protocol_fault):
            return
        if summary.auth_fault:
            outcome, code = "failure", "AUTHENTICATION_FAILED"
        elif summary.protocol_fault:
            outcome, code = "failure", "REQUEST_INVALID"
        elif summary.released_transient or summary.dead_lettered:
            outcome, code = "failure", "SYNC_DELIVERY_DEFERRED"
        else:
            outcome, code = "success", ""
        trace.record_step(
            "sync.cycle",
            outcome=outcome,
            error_code=code,
            object_type="sync_batch",
            object_count=summary.claimed,
            scope={
                "delivered": summary.delivered,
                "dead_lettered": summary.dead_lettered,
                "released_transient": summary.released_transient,
                "released_auth_failure": summary.released_auth_failure,
            },
        )

    @traced_command(component="sync")
    def _requeue_traced(self, **options):
        trace.annotate(object_type="sync_event", object_id=str(options.get("event_id") or ""))
        self._handle_requeue(options)

    def _handle_requeue(self, options):
        if options.get("once"):
            raise CommandError("requeue is mutually exclusive with --once")
        raw_event_id = options.get("event_id")
        prefix = options.get("event_type_prefix")
        if options.get("all_dead_letters"):
            if raw_event_id is not None:
                raise CommandError("--all and --event-id are mutually exclusive")
            cause = options.get("cause") or CAUSE_OUTAGE
            try:
                requeued = requeue_dead_letters(event_type_prefix=prefix, cause=cause)
            except OutboxRequeueError as exc:
                raise CommandError(str(exc)) from None
            self.stdout.write(f"requeued {requeued} dead-lettered events")
            # What a bulk requeue does not take is said, with what to do.
            self._warn_dead_letters("not requeued, still dead_letter", skip=(cause,))
            return
        if prefix is not None:
            raise CommandError("--event-type-prefix requires --all")
        if options.get("cause") is not None:
            raise CommandError("--cause requires --all")
        # Semantic presence check: an omitted --event-id is None; a
        # SUPPLIED but empty "--event-id \"\"" is "" -- distinct cases
        # (Fix Round 1 I1). Only the former is "requeue requires
        # --event-id"; the latter is a supplied-but-invalid selector and
        # falls through to the same "invalid event identifier" outcome
        # as any other malformed UUID text.
        if raw_event_id is None:
            raise CommandError("requeue requires --event-id")
        try:
            event_id = uuid.UUID(raw_event_id)
        except (ValueError, AttributeError, TypeError):
            raise CommandError(_INVALID_EVENT_ID_MESSAGE) from None
        try:
            requeue_outbox_message(event_id)
        except OutboxRequeueError as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(f"requeued {event_id}")

    def handle(self, *args, **options):
        del args
        if options.get("action") == _REQUEUE_ACTION:
            self._requeue_traced(**options)
            return
        # Semantic presence check (Fix Round 1 I1): options.get("event_id")
        # is None only when --event-id was never given at all -- a
        # SUPPLIED but empty "--event-id \"\"" is "", which is falsy but
        # NOT absent, and must still be rejected here rather than
        # silently falling through into ordinary worker execution.
        if options.get("event_id") is not None:
            raise CommandError("--event-id requires the requeue action")
        if options.get("all_dead_letters"):
            raise CommandError("--all requires the requeue action")
        if options.get("event_type_prefix") is not None:
            raise CommandError("--event-type-prefix requires the requeue action")
        if options.get("cause") is not None:
            raise CommandError("--cause requires the requeue action")

        configuration = self._load_configuration()
        transport = self._build_transport(configuration)
        self._running = True
        signal.signal(signal.SIGTERM, self._handle_stop_signal)
        signal.signal(signal.SIGINT, self._handle_stop_signal)

        while self._running:
            with trace.operation(
                component="sync",
                entry_point="manage.py sync_events",
                trigger="worker_cycle",
                actor_kind="service",
                actor_id=str(configuration.credentials.node_id),
                actor_role="sync-worker",
                action="sync",
            ):
                summary = flush_cycle(transport, configuration)
                self._trace_cycle(summary)
            self._report(summary)

            if options.get("once"):
                return

            if summary.auth_fault or summary.protocol_fault:
                time.sleep(_AUTH_FAULT_SLEEP_SECONDS)
            elif summary.claimed == 0:
                time.sleep(_IDLE_SLEEP_SECONDS)
