"""Why an Outbox event stopped being retried, and what the operator does
about it (Phase 2 backlog E12, review finding F06; approved spec §15).

Read-only, like linuxlab.sync.status: it groups this instance's
`dead_letter` rows by the failure evidence the Outbox already keeps
(category, HTTP status, bounded rejection code) and gives each group its
first response. It changes no row and no delivery rule.

The groups are not equal. After an outage the events are sound and only
the channel was down: restore it and requeue. After a rejected credential
the events are sound too, once the credential is fixed. An event Central
permanently rejected is another matter: sending the same bytes again gets
the same answer, so it is investigated and, if ever, requeued one by one.
linuxlab.sync.outbox.requeue_dead_letters() follows the same line -- it
takes the outage or the credential group and never a permanent rejection.
"""

from django.db.models import Count

from .models import (
    OUTBOX_DEAD_LETTER,
    OUTBOX_FAILURE_AUTH_OR_REGISTRATION_FAILURE,
    OUTBOX_FAILURE_PERMANENT_REJECTION,
    OUTBOX_FAILURE_RATE_LIMITED,
    OUTBOX_FAILURE_TRANSIENT_FAILURE,
    OutboxMessage,
)

CAUSE_OUTAGE = "outage"
CAUSE_AUTHENTICATION = "authentication"
CAUSE_PROTOCOL = "protocol"
CAUSE_INVALID_PAYLOAD = "invalid_payload"
CAUSE_REJECTED = "rejected"

# The order guidance is given in.
CAUSES = (
    CAUSE_OUTAGE,
    CAUSE_AUTHENTICATION,
    CAUSE_PROTOCOL,
    CAUSE_INVALID_PAYLOAD,
    CAUSE_REJECTED,
)

# The failure categories behind the two groups a bulk requeue may take.
BULK_REQUEUE_CATEGORIES = {
    CAUSE_OUTAGE: (OUTBOX_FAILURE_TRANSIENT_FAILURE, OUTBOX_FAILURE_RATE_LIMITED),
    CAUSE_AUTHENTICATION: (OUTBOX_FAILURE_AUTH_OR_REGISTRATION_FAILURE,),
}

_HTTP_BAD_REQUEST = 400
_INVALID_PAYLOAD = "INVALID_PAYLOAD"

_GUIDANCE = {
    CAUSE_OUTAGE: (
        "Central could not be reached until the retry budget was used up; the events "
        "are intact on this Node. First restore the connection to Central, then run "
        "'sync_events requeue --all'."
    ),
    CAUSE_AUTHENTICATION: (
        "Central refused this Node's credential (HTTP 401/403). Check the credential "
        "and its configuration first -- LINUXLAB_NODE_ID and LINUXLAB_SYNC_SECRET in "
        "node.env, and this Node's registration on Central; once the remote "
        "diagnostics pass, run 'sync_events requeue --all --cause authentication'."
    ),
    CAUSE_PROTOCOL: (
        "Central refused the request itself as malformed (HTTP 400). Check the sync "
        "protocol on both sides: the version of LinuxLab on this Node and on Central. "
        "Do not requeue while that is not fixed -- the same request is refused again; "
        "afterwards requeue each event with 'sync_events requeue --event-id <id>'."
    ),
    CAUSE_INVALID_PAYLOAD: (
        "Central rejected the event's data as INVALID_PAYLOAD: it does not fit the "
        "contract Central holds for that event type. Investigate the data and the "
        "contract (the versions of LinuxLab on this Node and on Central). Do not "
        "requeue: the same data is rejected again. Only once the cause is fixed, "
        "requeue each event with 'sync_events requeue --event-id <id>'."
    ),
    CAUSE_REJECTED: (
        "Central permanently rejected the event; its rejection code is on the Outbox "
        "row and in the incident. Fix the cause first. Do not requeue before that; "
        "afterwards requeue each event with 'sync_events requeue --event-id <id>'."
    ),
}


def classify_dead_letter(last_failure_category, last_http_status, rejection_code) -> str:
    """The group a dead letter belongs to, from the failure evidence on
    its Outbox row. Anything that is not plainly an outage or a refused
    credential is treated as a rejection: never as something to resend."""
    if last_failure_category in BULK_REQUEUE_CATEGORIES[CAUSE_OUTAGE]:
        return CAUSE_OUTAGE
    if last_failure_category == OUTBOX_FAILURE_AUTH_OR_REGISTRATION_FAILURE:
        return CAUSE_AUTHENTICATION
    if last_failure_category == OUTBOX_FAILURE_PERMANENT_REJECTION:
        if rejection_code == _INVALID_PAYLOAD:
            return CAUSE_INVALID_PAYLOAD
        if last_http_status == _HTTP_BAD_REQUEST:
            return CAUSE_PROTOCOL
    return CAUSE_REJECTED


def dead_letter_summary(*, event_type_prefix=None, exclude_event_type_prefix=None) -> dict:
    """How many dead letters this instance holds per cause, in the order
    of CAUSES; causes without any are left out."""
    rows = OutboxMessage.objects.filter(state=OUTBOX_DEAD_LETTER)
    if event_type_prefix is not None:
        rows = rows.filter(event_type__startswith=event_type_prefix)
    if exclude_event_type_prefix is not None:
        rows = rows.exclude(event_type__startswith=exclude_event_type_prefix)
    counts = {}
    groups = rows.values("last_failure_category", "last_http_status", "rejection_code").annotate(
        n=Count("id")
    )
    for group in groups:
        cause = classify_dead_letter(
            group["last_failure_category"], group["last_http_status"], group["rejection_code"]
        )
        counts[cause] = counts.get(cause, 0) + group["n"]
    return {cause: counts[cause] for cause in CAUSES if cause in counts}


def dead_letter_guidance(cause) -> str:
    """What the operator does first about the dead letters of one cause."""
    return _GUIDANCE[cause]
