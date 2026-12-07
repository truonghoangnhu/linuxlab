"""Simulated learner sessions against a LinuxLab Node (pilot load tool).

Standard library only. Each simulated session behaves like one browser:
its own cookie jar, landing page -> Start -> attempt page -> Submit, with
the CSRF token taken from the page exactly as the real page script does.
The tool knows no answer key: it picks options by a fixed rule
(session number + question number), so a rerun gives the same answers.

Two phases, so the Internet uplink can be cut between them:

    # 1. every session opens the activity and starts an attempt
    python3 simulate_learners.py open --base-url http://NODE:8080 \
        --source SOURCE_UUID --activity ACTIVITY_UUID --version 1 \
        --sessions 50 --state sessions.json

    # 2. every session submits its answers
    python3 simulate_learners.py submit --state sessions.json

`--state` holds each session's cookie and attempt id between the phases.
These are SIMULATED sessions from one machine; they measure the Node
server, not 50 real classroom devices or the classroom Wi-Fi/LAN.
"""

import argparse
import http.cookiejar
import json
import re
import statistics
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser

TIMEOUT_SECONDS = 30


class _AttemptPage(HTMLParser):
    """Collects the CSRF token and, per question, its option ids in page order."""

    def __init__(self):
        super().__init__()
        self.csrf = None
        self.questions = {}  # (question_public_id, version) -> [option ids]

    def handle_starttag(self, tag, attrs):
        if tag != "input":
            return
        attr = dict(attrs)
        if attr.get("name") == "csrfmiddlewaretoken":
            self.csrf = attr.get("value")
        if attr.get("type") == "radio" and "data-question-public-id" in attr:
            key = (attr["data-question-public-id"], int(attr["data-question-version"]))
            self.questions.setdefault(key, []).append(attr.get("value"))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _opener(jar):
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), _NoRedirect)


def _request(opener, url, *, data=None, headers=None):
    request = urllib.request.Request(url, data=data, headers=headers or {})
    started = time.monotonic()
    try:
        with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            body = response.read().decode("utf-8", "replace")
            return response.status, dict(response.headers), body, time.monotonic() - started
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", "replace")
        return error.code, dict(error.headers), body, time.monotonic() - started


def _jar_from(cookies, base_url):
    jar = http.cookiejar.CookieJar()
    host = re.sub(r"^https?://", "", base_url).split("/")[0].split(":")[0]
    for name, value in cookies.items():
        jar.set_cookie(
            http.cookiejar.Cookie(
                0, name, value, None, False, host, True, False, "/", True, False, None, False,
                None, None, {},
            )
        )
    return jar


def _open_one(index, args, barrier):
    record = {"session": index, "ok": False}
    try:
        jar = http.cookiejar.CookieJar()
        opener = _opener(jar)
        landing = (
            f"{args.base_url}/learn/{args.source}/activity/{args.activity}/{args.version}/"
        )
        barrier.wait(timeout=60)
        status, _headers, body, t_landing = _request(opener, landing)
        record["landing_status"] = status
        record["landing_seconds"] = round(t_landing, 4)
        if status != 200:
            return record
        page = _AttemptPage()
        page.feed(body)
        status, headers, _body, t_start = _request(
            opener,
            landing + "start/",
            data=urllib.parse.urlencode({"csrfmiddlewaretoken": page.csrf}).encode(),
            headers={"Referer": landing},
        )
        record["start_status"] = status
        record["start_seconds"] = round(t_start, 4)
        location = headers.get("Location", "")
        match = re.search(r"/learn/attempt/([0-9a-f-]{36})/", location)
        if status != 303 or not match:
            return record
        record["attempt_public_id"] = match.group(1)
        record["cookies"] = {cookie.name: cookie.value for cookie in jar}
        record["ok"] = True
    except Exception as error:  # noqa: BLE001 -- recorded per session, the run continues
        record["error"] = type(error).__name__
    return record


def _submit_one(session, base_url, barrier):
    record = {"session": session["session"], "attempt_public_id": session["attempt_public_id"], "ok": False}
    try:
        opener = _opener(_jar_from(session["cookies"], base_url))
        attempt_url = f"{base_url}/learn/attempt/{session['attempt_public_id']}/"
        barrier.wait(timeout=60)
        status, _headers, body, t_page = _request(opener, attempt_url)
        record["page_status"] = status
        record["page_seconds"] = round(t_page, 4)
        if status != 200:
            return record
        page = _AttemptPage()
        page.feed(body)
        responses = []
        for number, ((question_id, version), options) in enumerate(page.questions.items()):
            choice = options[(session["session"] + number) % len(options)]
            responses.append(
                {
                    "question_public_id": question_id,
                    "question_version": version,
                    "selected_option_id": choice,
                }
            )
        status, _headers, body, t_submit = _request(
            opener,
            attempt_url + "submit/",
            data=json.dumps({"responses": responses}).encode(),
            headers={"Content-Type": "application/json", "X-CSRFToken": page.csrf, "Referer": attempt_url},
        )
        record["submit_status"] = status
        record["submit_seconds"] = round(t_submit, 4)
        if status == 200:
            result = json.loads(body)
            record["score"] = result.get("score")
            record["max_score"] = result.get("max_score")
            record["ok"] = True
    except Exception as error:  # noqa: BLE001 -- recorded per session, the run continues
        record["error"] = type(error).__name__
    return record


def _percentile(values, fraction):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))]


def _timing(records, key):
    values = [record[key] for record in records if key in record]
    if not values:
        return None
    return {
        "n": len(values),
        "median_s": round(statistics.median(values), 4),
        "p95_s": round(_percentile(values, 0.95), 4),
        "max_s": round(max(values), 4),
    }


def _run(worker, items, concurrency):
    barrier = threading.Barrier(min(concurrency, len(items)))
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        records = list(pool.map(lambda item: worker(item, barrier), items))
    return records, time.monotonic() - started


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="phase", required=True)
    open_parser = sub.add_parser("open")
    open_parser.add_argument("--base-url", required=True)
    open_parser.add_argument("--source", required=True)
    open_parser.add_argument("--activity", required=True)
    open_parser.add_argument("--version", type=int, required=True)
    open_parser.add_argument("--sessions", type=int, required=True)
    open_parser.add_argument("--state", required=True)
    submit_parser = sub.add_parser("submit")
    submit_parser.add_argument("--state", required=True)
    args = parser.parse_args()

    if args.phase == "open":
        args.base_url = args.base_url.rstrip("/")
        records, elapsed = _run(
            lambda index, barrier: _open_one(index, args, barrier),
            list(range(args.sessions)),
            args.sessions,
        )
        state = {"base_url": args.base_url, "sessions": [r for r in records if r["ok"]]}
        with open(args.state, "w") as handle:
            json.dump(state, handle)
        summary = {
            "phase": "open",
            "sessions_requested": args.sessions,
            "attempts_started": len(state["sessions"]),
            "failed": len(records) - len(state["sessions"]),
            "wall_seconds": round(elapsed, 3),
            "landing": _timing(records, "landing_seconds"),
            "start": _timing(records, "start_seconds"),
        }
    else:
        with open(args.state) as handle:
            state = json.load(handle)
        sessions = state["sessions"]
        records, elapsed = _run(
            lambda session, barrier: _submit_one(session, state["base_url"], barrier),
            sessions,
            len(sessions),
        )
        ok = [r for r in records if r["ok"]]
        summary = {
            "phase": "submit",
            "sessions": len(sessions),
            "submitted_ok": len(ok),
            "failed": len(records) - len(ok),
            "wall_seconds": round(elapsed, 3),
            "attempt_page": _timing(records, "page_seconds"),
            "submit": _timing(records, "submit_seconds"),
            "score_total": sum(r["score"] for r in ok),
            "max_score_total": sum(r["max_score"] for r in ok),
            "results": [
                {"session": r["session"], "attempt_public_id": r["attempt_public_id"], "score": r.get("score"),
                 "max_score": r.get("max_score"), "status": r.get("submit_status", r.get("page_status"))}
                for r in records
            ],
        }
    json.dump(summary, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
