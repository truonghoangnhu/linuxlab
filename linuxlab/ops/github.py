"""The one external fact the bug register needs: that a number really is
an Issue of this project's repository (ADR-016 section 5).

A bug becomes `confirmed` only together with its one main GitHub Issue.
Before recording the number, LinuxLab asks GitHub's public REST API
whether it is an open Issue -- not a pull request, not another
repository's -- of REPOSITORY. Only the issue number is sent; no token, no
LinuxLab data.

If GitHub cannot be reached the check FAILS CLOSED with
IssueCheckUnavailable: the bug stays a draft (owner assigned, incidents
triaged) and is confirmed later. Nothing is ever recorded on trust.

The checker is a setting (LINUXLAB_GITHUB_ISSUE_VERIFIER) so tests use a
fixture and never touch GitHub.
"""

import json
import urllib.error
import urllib.request

from django.conf import settings
from django.utils.module_loading import import_string

REPOSITORY = "truonghoangnhu/linuxlab"
ISSUE_URL = "https://github.com/" + REPOSITORY + "/issues/{number}"
_API_URL = "https://api.github.com/repos/" + REPOSITORY + "/issues/{number}"
_TIMEOUT_SECONDS = 10


class IssueRejected(ValueError):
    """GitHub answered, and the number is not a usable main Issue."""


class IssueCheckUnavailable(RuntimeError):
    """GitHub could not be asked right now; nothing was learned."""


def verify_issue(number: int) -> dict:
    """Ask GitHub whether `number` is an open Issue of REPOSITORY."""
    request = urllib.request.Request(
        _API_URL.format(number=int(number)),
        headers={"Accept": "application/vnd.github+json", "User-Agent": "linuxlab-ops"},
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code in (404, 410):
            raise IssueRejected(f"#{number} is not an Issue of {REPOSITORY}") from None
        raise IssueCheckUnavailable(f"GitHub answered HTTP {error.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise IssueCheckUnavailable("GitHub could not be reached") from None
    return check_issue_payload(number, data)


def check_issue_payload(number: int, data) -> dict:
    """The acceptance rule, separate from the network call so it is
    testable with recorded answers."""
    if not isinstance(data, dict) or data.get("number") != number:
        raise IssueCheckUnavailable("GitHub returned an unexpected answer")
    if "pull_request" in data:
        raise IssueRejected(f"#{number} is a pull request, not an Issue")
    if data.get("state") != "open":
        raise IssueRejected(f"issue #{number} is not open")
    return {"number": number, "state": "open"}


def refuse_network_in_tests(number: int) -> dict:
    """The verifier of the test settings: a test that reaches it forgot
    its GitHub fixture."""
    raise AssertionError("a test tried to verify a GitHub Issue without a fixture")


def current_verifier():
    return import_string(
        getattr(settings, "LINUXLAB_GITHUB_ISSUE_VERIFIER", "linuxlab.ops.github.verify_issue")
    )
