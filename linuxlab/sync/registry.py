"""Task 14 fail-closed syncable-event registry (T14-D20, T14-D21, T14-D22).

Absence from this registry means LOCAL-ONLY on Node / unsupported on
Central -- there is no default-syncable DomainEvent type, and Central
never guesses/best-effort-parses an unregistered (event_type,
schema_version) pair. This module is intentionally empty of any specific
contract; linuxlab.sync.enqueue registers the one real Task 14 vertical
slice (`activity.completed`) at import time.
"""

import logging

logger = logging.getLogger(__name__)

_REGISTRY = {}
# Phase 2 backlog E12 (ADR-017 point 8): what Central does once events have
# arrived, registered by the module that owns the event type.
_RECEIVED_EVENTS_HANDLERS = []


def register_sync_event_contract(contract):
    """Register one SyncEventContract, keyed by its exact
    (event_type, schema_version). Rejects re-registering the same key --
    a contract is fixed for its schema_version; a changed contract must
    use a new schema_version, never overwrite the registered one."""
    key = (contract.event_type, contract.schema_version)
    if key in _REGISTRY:
        raise ValueError(f"a contract for {key!r} is already registered")
    _REGISTRY[key] = contract


def get_sync_event_contract(event_type, schema_version):
    """Return the registered SyncEventContract for this exact
    (event_type, schema_version), or None if it is not registered (i.e.
    LOCAL-ONLY / unsupported). Never falls back to a different version."""
    return _REGISTRY.get((event_type, schema_version))


def get_current_sync_event_contract(event_type):
    """Return the contract for the highest registered schema_version of
    this event_type, or None if the event_type has no registered contract
    at all (LOCAL-ONLY, T14-D20). Used by enqueue_sync_event(), which
    knows only a DomainEvent's event_type (DomainEvent itself carries no
    schema_version field) and needs to resolve which registered contract
    currently applies. Task 14 registers exactly one schema_version for
    its one real event type, so this is unambiguous today; it resolves
    deterministically if that ever changes."""
    candidates = [contract for (t, _v), contract in _REGISTRY.items() if t == event_type]
    if not candidates:
        return None
    return max(candidates, key=lambda contract: contract.schema_version)


def register_received_events_handler(handler):
    """Register a callable Central runs, without arguments, after a batch
    in which at least one event was accepted -- the place for a module to
    turn its own accepted Inbox messages into its own rows, through
    linuxlab.sync.processing.process_received_events(). Registering the
    same callable again changes nothing.

    A handler must be safe to call any number of times and must find its
    own work: it is not told which events arrived."""
    if not callable(handler):
        raise TypeError("a received-events handler must be callable")
    if handler not in _RECEIVED_EVENTS_HANDLERS:
        _RECEIVED_EVENTS_HANDLERS.append(handler)


def run_received_events_handlers():
    """Run every registered handler, each on its own: one that fails is
    logged by name and never keeps the others from running, nor reaches
    the caller -- the events are already durably accepted, and the Node's
    acknowledgement must not depend on what Central does with them next."""
    for handler in tuple(_RECEIVED_EVENTS_HANDLERS):
        try:
            handler()
        except Exception as exc:  # noqa: BLE001 -- isolate every module's handler
            logger.error(
                "SYNC_RECEIVED_EVENTS_HANDLER_FAILED handler=%s error=%s",
                getattr(handler, "__qualname__", type(handler).__name__),
                type(exc).__name__,
            )
