import uuid

from django.db import transaction

from linuxlab.identity.models import Account, Learner, LearningContext, RoleAssignment

_CONTEXT_KIND_LIMIT = 100
_CONTEXT_NAME_LIMIT = 255


def _clean_text(value, label, limit):
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text")  # noqa: TRY004
    value = value.strip()
    if not value:
        raise ValueError(f"{label} must not be empty")
    if len(value) > limit:
        raise ValueError(f"{label} is longer than {limit} characters")
    return value


def _public_id(value):
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise ValueError("public_id is not a UUID") from None


def create_learning_context(*, kind, name, public_id=None):
    """A new context that role assignments can be scoped to (spec 11.3).
    Other modules create their contexts here instead of writing the model
    (ADR-011); `kind` says what the context is, e.g. "exam_session".

    `public_id` is given only when the context already has an identity on
    another instance -- a session planned on Central and installed on a
    Node (ADR-018 point 4). An identity is used once: ValueError when a
    context with it exists here."""
    fields = {
        "kind": _clean_text(kind, "context kind", _CONTEXT_KIND_LIMIT),
        "name": _clean_text(name, "context name", _CONTEXT_NAME_LIMIT),
    }
    if public_id is None:
        return LearningContext.objects.create(**fields)
    public_id = _public_id(public_id)
    with transaction.atomic():
        context, created = LearningContext.objects.get_or_create(public_id=public_id, defaults=fields)
        if not created:
            raise ValueError(f"a context with public_id {public_id} already exists")
        return context


# Django keeps a family name in at most this many characters; a staff
# member's whole display name is stored there.
_DISPLAY_NAME_LIMIT = 150


def ensure_staff_account(*, public_id, display_name):
    """The account of a staff member named in an exam package, on the
    instance that opens the package (ADR-018 point 4).

    When no account has this public_id, one is created that carries the
    public_id and the display name and nothing else: its password is
    UNUSABLE -- nobody signs in with it -- and it has no e-mail address
    and no rights of its own. When one exists and has no usable password,
    its display name follows the package. An account that does sign in
    with a password is returned untouched.

    No password or password hash is accepted here, by design (invariant
    14)."""
    public_id = _public_id(public_id)
    if not isinstance(display_name, str) or not display_name.strip():
        raise ValueError("display name must be text and must not be empty")
    display_name = display_name.strip()
    if len(display_name) > _DISPLAY_NAME_LIMIT:
        raise ValueError(f"display name is longer than {_DISPLAY_NAME_LIMIT} characters")
    with transaction.atomic():
        account = Account.objects.select_for_update().filter(public_id=public_id).first()
        if account is None:
            account = Account(
                public_id=public_id,
                username=f"exam-staff-{public_id}",
                last_name=display_name,
            )
            account.set_unusable_password()
            account.save()
        elif not account.has_usable_password():
            account.first_name = ""
            account.last_name = display_name
            account.save(update_fields=["first_name", "last_name"])
        return account


def assign_role(*, account, role, context):
    """Give `account` the role in `context` (None: globally). Assigning
    the same role in the same context again changes nothing and returns
    the existing assignment."""
    if account is None:
        raise ValueError("account is required")
    if role not in RoleAssignment.Role.values:
        raise ValueError(f"unknown role {role!r}")
    with transaction.atomic():
        # RoleAssignment has no uniqueness constraint; the account row is
        # the mutex that keeps two concurrent calls from both inserting.
        Account.objects.select_for_update().get(pk=account.pk)
        existing = RoleAssignment.objects.filter(account=account, role=role, context=context).first()
        if existing is not None:
            return existing
        return RoleAssignment.objects.create(account=account, role=role, context=context)


def role_holders(context):
    """The accounts that hold a role in exactly this context, each with
    the sorted values of its roles there, in a stable order. A global
    assignment is not one in a context."""
    if context is None:
        raise ValueError("context is required")
    holders = {}
    assignments = (
        RoleAssignment.objects.filter(context=context).select_related("account").order_by("account_id")
    )
    for assignment in assignments:
        _, roles = holders.setdefault(assignment.account_id, (assignment.account, set()))
        roles.add(assignment.role)
    return [(account, sorted(roles)) for account, roles in holders.values()]


def get_account(public_id):
    """The account with this public_id, or None -- also for anything that
    is not a UUID."""
    if public_id is None:
        return None
    try:
        public_id = uuid.UUID(str(public_id))
    except ValueError:
        return None
    return Account.objects.filter(public_id=public_id).first()


def get_account_by_username(username):
    """The account that signs in under exactly this name, or None. For an
    operator command that is told on whose behalf it acts."""
    if not isinstance(username, str) or not username:
        return None
    return Account.objects.filter(username=username).first()


def ensure_learner(account):
    if account is None:
        raise ValueError("account is required")

    learner, _ = Learner.objects.get_or_create(account=account)
    return learner


def resolve_or_create_guest_learner(*, public_id=None):
    """Resolve an existing guest Learner (account=None) by its stable
    public_id, or mint a fresh one (T15-D27 corrective: identity-boundary
    finding). Guest identity has no Account dependency (ADR-006/ADR-012);
    this is the identity-owned counterpart to ensure_learner() for the
    anonymous/session-bound case.

    `public_id` must come from a caller's own trusted state (e.g. a
    server-side session value it previously set itself) -- never from an
    arbitrary request payload. A public_id that does not resolve to a
    genuine guest row (unknown, or an existing Account-backed Learner)
    never returns that other row; it mints a fresh guest instead, so a
    forged/mismatched id can never attach to someone else's identity.
    """
    if public_id is not None:
        learner = Learner.objects.filter(public_id=public_id, account__isnull=True).first()
        if learner is not None:
            return learner

    return Learner.objects.create(account=None)


def resolve_existing_guest_learner(*, public_id=None):
    """Fully read-only counterpart to resolve_or_create_guest_learner()
    (T15-D27 final corrective, read-only-authorization finding): resolves
    an EXISTING guest Learner (account=None) by its stable public_id, or
    None -- never creates a Learner. For authorizing access to an
    already-existing resource (e.g. an existing Attempt), where a denied
    request must leave zero trace: no new Learner row and no new session
    state.

    Never returns an Account-backed Learner even if `public_id` happens
    to match one -- an arbitrary/forged public_id can never authorize as
    someone else's registered identity.
    """
    if public_id is None:
        return None
    return Learner.objects.filter(public_id=public_id, account__isnull=True).first()


def resolve_existing_learner_for_account(account):
    """Fully read-only counterpart to ensure_learner() (T15-D27 final
    corrective, read-only-authorization finding): resolves the EXISTING
    Learner linked to `account`, or None if none exists yet -- never
    creates one. For authorizing access to an already-existing resource
    without side-effecting a first-time Learner creation."""
    if account is None:
        return None
    return Learner.objects.filter(account=account).first()
