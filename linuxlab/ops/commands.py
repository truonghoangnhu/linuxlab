"""Management-command boundary of the operations trace (ADR-016 s.3).

    @traced_command(component="sync")
    def handle(self, *args, **options): ...

The command behaves exactly as before for its caller: the same output,
the same CommandError, the same exit status. The decorator only adds one
boundary OperationRecord (operator, command, outcome, duration) and, for
an exception nobody expected, one Incident whose code is printed on
stderr before the exception continues on its way.
"""

import functools
import getpass

from django.core.management.base import CommandError

from . import trace
from .models import OperationRecord


def operator_name() -> str:
    try:
        return getpass.getuser()[:100]
    except Exception:  # noqa: BLE001 -- no passwd entry (containers): still traceable
        return "unknown-operator"


def traced_command(*, component, action=OperationRecord.Action.ADMIN):
    def decorator(handle):
        @functools.wraps(handle)
        def wrapper(self, *args, **options):
            name = type(self).__module__.rsplit(".", 1)[-1]
            sub_action = options.get("action") or ""
            entry_point = f"manage.py {name} {sub_action}".strip()
            with trace.operation(
                component=component,
                entry_point=entry_point,
                trigger="operator_command",
                actor_kind=OperationRecord.ActorKind.OPERATOR,
                actor_id=operator_name(),
                action=action,
            ) as context:
                try:
                    result = handle(self, *args, **options)
                except CommandError:
                    trace.record_step(
                        "command.completed",
                        outcome=OperationRecord.Outcome.FAILURE,
                        error_code=context.error_code or "COMMAND_FAILED",
                        duration_ms=context.elapsed_ms(),
                    )
                    raise
                except Exception as exc:
                    incident = trace.report_incident("UNEXPECTED_ERROR", exc=exc)
                    trace.record_step(
                        "command.completed",
                        outcome=OperationRecord.Outcome.FAILURE,
                        error_code="UNEXPECTED_ERROR",
                        duration_ms=context.elapsed_ms(),
                    )
                    if incident is not None:
                        self.stderr.write(f"incident {incident.code} (operation {context.code})")
                    raise
                trace.record_step("command.completed", duration_ms=context.elapsed_ms())
                return result

        return wrapper

    return decorator
