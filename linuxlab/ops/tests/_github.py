"""A stand-in for GitHub in tests. No test creates or reads a real Issue.

`state` describes what the fake repository contains; the `github` fixture
resets it for every test and points LINUXLAB_GITHUB_ISSUE_VERIFIER here.
"""

from linuxlab.ops import github

state = {"issues": {}, "available": True, "asked": []}


def reset():
    state["issues"] = {}
    state["available"] = True
    state["asked"] = []


def verify(number):
    """Same contract as linuxlab.ops.github.verify_issue, answering from
    `state` and applying the REAL acceptance rule to the recorded answer."""
    state["asked"].append(number)
    if not state["available"]:
        raise github.IssueCheckUnavailable("GitHub could not be reached")
    if number not in state["issues"]:
        raise github.IssueRejected(f"#{number} is not an Issue of {github.REPOSITORY}")
    return github.check_issue_payload(number, {"number": number, **state["issues"][number]})


class FakeGitHub:
    def add_issue(self, number, *, state_="open"):
        state["issues"][number] = {"state": state_}

    def add_pull_request(self, number):
        state["issues"][number] = {"state": "open", "pull_request": {"url": "synthetic"}}

    def go_down(self):
        state["available"] = False

    def come_back(self):
        state["available"] = True

    @property
    def asked(self):
        return list(state["asked"])
