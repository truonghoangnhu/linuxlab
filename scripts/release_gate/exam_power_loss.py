"""The exam acceptance case, played on two real deployments (Phase 2
backlog E14; docs/plans/Phase2-Exam-Requirements.md section 4): a
workstation loses power in the middle of an exam and the candidate goes on
at a spare machine.

What is real: two PostgreSQL databases, Central and Node in their own
Gunicorn, every step through the page or the operator command a person
would use, the package file carried from one to the other, cookies and
form tokens as a browser handles them. Central is switched off for the
whole session, so the Node has nobody to ask (invariant 11).

What stands in for something: the clock (exam_rehearsal/clock.py), the
paths of the key files, and TLS -- as Caddy does in the reference
deployment, the Browser below states the scheme to Gunicorn on the
loopback in X-Forwarded-Proto.

play_power_loss() only plays the case and writes down what it saw; it
judges nothing. scripts/tests/test_exam_power_loss_acceptance.py holds the
expected results.
"""

import datetime
import http.client
import http.cookies
import json
import os
import re
import shutil
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlencode

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from scripts.release_gate.e2e_support import PYTHON, READY_TIMEOUT_SECONDS, REPO_ROOT
from scripts.release_gate.exam_rehearsal.clock import CLOCK_FILE_VARIABLE, RehearsalClock
from scripts.release_gate.processes import restart_gunicorn, stop_process

# exam_rehearsal/apps.py reads it; importing that module would replace the
# clock of this process.
_KEYS_DIRECTORY_VARIABLE = "LINUXLAB_GATE_KEYS_DIR"

# The interval of exam/session.html while an attempt is in progress.
_PAGE_ASKS_EVERY = datetime.timedelta(seconds=15)

ANSWERED_BEFORE_THE_POWER_LOSS = 14
# HS-017 answers this question wrong, every other one right.
WRONG_QUESTION_NUMBER = 3

_RADIO = re.compile(r'<input type="radio" name="([0-9a-f-]{36})" value="([^"]+)"( checked)?>')
_FORM_TOKEN = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')
_REMAINING = re.compile(r'data-remaining-seconds="(\d+)"')
_PACKAGE_OPTION = re.compile(r'<option value="([0-9a-f-]{36})">')


class RehearsalError(Exception):
    """A step that only prepares the case did not work."""


@dataclass
class Answer:
    status: int
    text: str
    location: str

    def json(self):
        return json.loads(self.text)


class Browser:
    """One browser on one machine: its cookies and the form token of the
    page it last loaded. Switching the machine off loses neither -- both
    are on its disk or on the restored page."""

    def __init__(self, scenario):
        self._scenario = scenario
        self._cookies = {}
        self._token = ""

    def _request(self, method, path, body=None, content_type=None, secure=True):
        node = self._scenario.deployment.node
        host = f"{node.listener_host}:{node.listener_port}"
        headers = {"Host": host}
        if secure:
            headers |= {"X-Forwarded-Proto": "https", "Referer": f"https://{host}{path}"}
        if self._cookies:
            headers["Cookie"] = "; ".join(f"{name}={value}" for name, value in self._cookies.items())
        if content_type:
            headers["Content-Type"] = content_type
            headers["X-CSRFToken"] = self._token
        connection = http.client.HTTPConnection(node.listener_host, node.listener_port, timeout=30)
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            text = response.read().decode("utf-8")
            for line in response.headers.get_all("Set-Cookie") or []:
                for name, morsel in http.cookies.SimpleCookie(line).items():
                    self._cookies[name] = morsel.value
            token = _FORM_TOKEN.search(text)
            if token:
                self._token = token.group(1)
            return Answer(response.status, text, response.headers.get("Location") or "")
        finally:
            connection.close()

    def get(self, path, *, secure=True):
        return self._request("GET", path, secure=secure)

    def post(self, path, fields):
        return self._request(
            "POST", path, urlencode(fields).encode(), "application/x-www-form-urlencoded"
        )

    def post_json(self, path, payload):
        return self._request("POST", path, json.dumps(payload).encode(), "application/json")


@dataclass
class Page:
    """The paper as one browser was shown it."""

    # [(question public_id, [choice id, ...]), ...] in the order shown.
    questions: list
    # question public_id -> the choice that is ticked.
    ticked: dict
    remaining_seconds: int
    text: str


def _read_paper(answer):
    if answer.status != 200:
        raise RehearsalError(f"the candidate's page answered {answer.status}")
    questions, ticked = [], {}
    for question, choice, checked in _RADIO.findall(answer.text):
        if not questions or questions[-1][0] != question:
            questions.append((question, []))
        questions[-1][1].append(choice)
        if checked:
            ticked[question] = choice
    remaining = _REMAINING.search(answer.text)
    if not questions or remaining is None:
        raise RehearsalError("the candidate's page shows no paper")
    return Page(questions, ticked, int(remaining.group(1)), answer.text)


@dataclass
class Evidence:
    """What play_power_loss() saw, in the order of the steps of section
    4.3. `node_*` are readings of the Node's database."""

    started_at: datetime.datetime = None
    answer_key: dict = field(default_factory=dict)
    plain_http_status: int = None
    central_was_off: bool = None
    # steps 1 to 3
    paper_on_m12: Page = None
    node_after_release: dict = None
    lost_choice: tuple = None
    node_at_power_loss: dict = None
    # step 4
    board_after_power_loss: str = None
    node_after_contact_lost: dict = None
    # steps 5 to 7
    m12_after_the_move: list = field(default_factory=list)
    paper_on_m31: Page = None
    node_after_sign_in_on_m31: dict = None
    # step 8, and the remaining time of the candidate at T+22:00 without it
    remaining_after_step_8: int = None
    node_after_step_8: dict = None
    # variation (a)
    node_before_restart: dict = None
    node_after_restart: dict = None
    paper_after_restart: Page = None
    # steps 9 and 10
    node_after_hand_in: dict = None
    late_requests_of_m12: list = field(default_factory=list)
    node_after_late_requests: dict = None
    # steps 11 and 12
    history_page: str = None
    node_at_the_end: dict = None
    central_while_off: str = None
    central_results: list = field(default_factory=list)
    reconciliation: str = None
    dossier_verification: str = None
    dossier: bytes = None
    dossier_public_key: bytes = None


class Scenario:
    def __init__(self, deployment):
        self.deployment = deployment
        workspace = deployment.tmp_dir
        self.workspace = workspace
        self.clock = RehearsalClock(workspace / "clock")
        self.started_at = datetime.datetime.now(datetime.UTC).replace(microsecond=0)
        self.clock.set(self.started_at)
        self.plan = {}
        # The browsers with a candidate's page open: their pages keep
        # asking the Node for the time while the clock moves.
        self.open_pages = []
        self._prepare_profiles()

    # --- the two deployments ------------------------------------------------------------

    def _prepare_profiles(self):
        """Restart both deployments of dual_deployment() on the run's
        clock and with the run's keys: Central holds the package-signing
        key, the Node its two private keys and Central's public key."""
        deployment = self.deployment
        central_keys, node_keys = self.workspace / "central-keys", self.workspace / "node-keys"
        for directory in (central_keys, node_keys):
            directory.mkdir(mode=0o700)
        shutil.copy2(deployment.private_key_path, central_keys / "package-signing.key")
        shutil.copy2(deployment.public_key_path, node_keys / "package-signing-public.key")
        for name, key in (
            ("exam-encryption.key", X25519PrivateKey.generate()),
            ("dossier-signing.key", Ed25519PrivateKey.generate()),
        ):
            pem = key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
            fd = os.open(node_keys / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(pem)
        for profile, keys in (("central", central_keys), ("node", node_keys)):
            env = getattr(deployment, f"{profile}_profile_env")
            env["DJANGO_SETTINGS_MODULE"] = (
                f"scripts.release_gate.exam_rehearsal.settings_{profile}"
            )
            env[CLOCK_FILE_VARIABLE] = str(self.clock.path)
            env[_KEYS_DIRECTORY_VARIABLE] = str(keys)
        self.restart("central")
        self.restart("node")

    def restart(self, profile):
        """Stop the web process of a deployment and start it again. A new
        Central has a new address, which the Node's worker is told."""
        deployment = self.deployment
        restart_gunicorn(
            getattr(deployment, profile),
            getattr(deployment, f"{profile}_profile_env"),
            self.workspace / f"{profile}.log",
            timeout_seconds=READY_TIMEOUT_SECONDS,
            on_replacement_started=lambda process: setattr(deployment, profile, process),
        )
        if profile == "central":
            deployment.node_profile_env["LINUXLAB_CENTRAL_URL"] = deployment.central.base_url

    def command(self, profile, *arguments, must_succeed=True):
        """Run one operator command on a deployment; what it printed."""
        result = subprocess.run(
            [str(PYTHON), "manage.py", *(str(argument) for argument in arguments)],
            cwd=str(REPO_ROOT),
            env={**os.environ, **getattr(self.deployment, f"{profile}_profile_env")},
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if must_succeed and result.returncode != 0:
            raise RehearsalError(
                f"{arguments[0]} failed on {profile} (exit {result.returncode}): "
                f"{result.stderr[-2000:]}"
            )
        return result.stdout if must_succeed else result.stdout + result.stderr

    def at(self, minutes, seconds=0):
        """Move the clock to T+minutes:seconds; T is the paper's release.
        On the way every open candidate's page asks for its status as
        often as exam/session.html does."""
        moment = self.started_at + datetime.timedelta(minutes=minutes, seconds=seconds)
        while self.clock.now() < moment:
            step = _PAGE_ASKS_EVERY if self.open_pages else moment - self.clock.now()
            self.clock.set(min(self.clock.now() + step, moment))
            for browser in self.open_pages:
                browser.get(self.path("status/"))

    def read_node(self, *flags):
        printed = self.command(
            "node", "read_exam_rehearsal", "--session", self.plan["session"], *flags
        )
        return json.loads(printed.strip().splitlines()[-1])

    # --- people at machines ---------------------------------------------------------------

    def path(self, page=""):
        return f"/exam/{self.plan['session']}/{page}"

    def staff_browser(self):
        browser = Browser(self)
        browser.get(self.path("staff/"))
        answer = browser.post(
            self.path("staff/"),
            {"account": self.plan["invigilator"], "access_code": self.plan["staff_code"]},
        )
        if answer.status != 303:
            raise RehearsalError("the invigilator could not sign in")
        return browser

    def workstation(self, label):
        """A machine of the room, registered by the invigilator sitting at it."""
        browser = self.staff_browser()
        browser.get(self.path("workstation/"))
        if label not in browser.post(self.path("workstation/"), {"label": label}).text:
            raise RehearsalError(f"{label} was not registered")
        return browser

    def order(self, desk, command, **fields):
        """The invigilator gives a command on the screen."""
        desk.get(self.path("invigilate/"))
        answer = desk.post(self.path("invigilate/command/"), {"command": command, **fields})
        screen = desk.get(self.path("invigilate/"))
        if answer.status != 303 or 'role="alert"' in screen.text:
            raise RehearsalError(f"the command {command} was not carried out")

    def sign_in(self, machine, number):
        machine.get(self.path("check-in/"))
        answer = machine.post(
            self.path("check-in/"),
            {"candidate_number": number, "access_code": self.plan["candidate_codes"][number]},
        )
        if answer.status != 303:
            raise RehearsalError(f"{number} could not sign in")
        self.check_machine(machine)

    def check_machine(self, machine):
        """What the candidate's page does first on a machine: it reports
        what it measured, and the Node finds the machine fit."""
        machine.get(self.path())
        answer = machine.post_json(
            self.path("device-check/"),
            {
                "screen_width": 1366,
                "screen_height": 768,
                "round_trip_ms": 20,
                "client_time_ms": int(self.clock.now().timestamp() * 1000),
                "features": {"fetch": True, "crypto": True, "promise": True},
            },
        )
        if answer.status != 200 or not json.loads(answer.text)["passed"]:
            raise RehearsalError("a machine did not pass its check")

    def paper(self, machine):
        return _read_paper(machine.get(self.path()))

    def choice(self, question, *, right):
        correct = self.plan["answer_key"][question]
        return correct if right else "abcd"[("abcd".index(correct) + 1) % 4]

    def save(self, machine, question, choice):
        return machine.post_json(
            self.path("responses/"),
            {
                "question_public_id": question,
                "value": {"selected_option_id": choice},
                "save_id": str(uuid.uuid4()),
            },
        )

    def answer_questions(self, machine, page, numbers):
        for number in numbers:
            question = page.questions[number - 1][0]
            choice = self.choice(question, right=number != WRONG_QUESTION_NUMBER)
            answer = self.save(machine, question, choice)
            if answer.status != 200 or answer.json()["saved"] is not True:
                raise RehearsalError(f"answer {number} was not saved ({answer.status})")


def _bring_the_session_to_the_node(scenario):
    """Before the day: the Node's keys registered on Central, the session
    planned, its package built, carried over and imported."""
    deployment = scenario.deployment
    for command, action in (
        ("manage_node_exam_package", "set-exam-key"),
        ("manage_node_exam_dossier", "set-dossier-key"),
    ):
        printed = scenario.command("node", command, "key")
        pem = scenario.workspace / f"{action}.pem"
        pem.write_text(printed[printed.index("-----BEGIN") :])
        scenario.command(
            "central", "manage_sync_node", action, deployment.node_id, "--public-key-file", pem
        )
    scenario.plan = json.loads(
        scenario.command("central", "plan_exam_rehearsal").strip().splitlines()[-1]
    )
    package = scenario.workspace / "session.llpkg"
    printed = scenario.command(
        "central", "manage_central_exam_package", "build",
        "--session", scenario.plan["session"],
        "--node", deployment.node_id,
        "--opens-at", scenario.started_at.isoformat(),
        "--actor", scenario.plan["teacher"],
        "--output", package,
    )  # fmt: skip
    scenario.command("node", "manage_node_exam_package", "import", "--file", package)
    return re.search(r"^UnlockCode: (\S+)$", printed, re.MULTILINE).group(1)


def play_power_loss(deployment, *, extra_time=True, restart_node=False):
    """Play the case of section 4.3 and return the Evidence. The two
    variations of section 4.4: `restart_node` restarts the Node at
    T+25:00, `extra_time=False` leaves step 8 out."""
    scenario = Scenario(deployment)
    seen = Evidence(started_at=scenario.started_at)
    at = scenario.at

    unlock_code = _bring_the_session_to_the_node(scenario)
    seen.answer_key = scenario.plan["answer_key"]
    # From here until everything is over there is no Central.
    stop_process(deployment.central)

    # The room is prepared.
    at(-10)
    first = Browser(scenario)
    seen.plain_http_status = first.get("/exam/unlock/", secure=False).status
    package = _PACKAGE_OPTION.search(first.get("/exam/unlock/").text).group(1)
    if first.post("/exam/unlock/", {"package": package, "unlock_code": unlock_code}).status != 303:
        raise RehearsalError("the package was not unlocked")
    m12, m13, m31 = (scenario.workstation(label) for label in ("M12", "M13", "M31"))
    desk = scenario.staff_browser()
    scenario.order(desk, "open")
    at(-2)
    scenario.sign_in(m12, "HS-017")
    scenario.sign_in(m13, "HS-018")
    scenario.open_pages = [m12, m13]

    # Step 1.
    at(0)
    scenario.order(desk, "release")
    seen.paper_on_m12 = page = scenario.paper(m12)
    other_page = scenario.paper(m13)
    seen.node_after_release = scenario.read_node()

    # Step 2: 14 of 20 answers, the last one at T+18:40.
    for number in range(1, ANSWERED_BEFORE_THE_POWER_LOSS + 1):
        if number == ANSWERED_BEFORE_THE_POWER_LOSS:
            at(18, 40)
        else:
            at(number)
        scenario.answer_questions(m12, page, [number])
    scenario.answer_questions(m13, other_page, range(1, 11))

    # Step 3: question 15 is chosen on M12 and the power goes before the
    # request leaves the machine.
    question_15 = page.questions[ANSWERED_BEFORE_THE_POWER_LOSS][0]
    seen.lost_choice = (question_15, scenario.choice(question_15, right=False))
    scenario.open_pages.remove(m12)
    seen.node_at_power_loss = scenario.read_node()

    # Step 4: M13 is still heard from, M12 is not.
    at(19, 10)
    seen.board_after_power_loss = desk.get(scenario.path("invigilate/board/")).text
    seen.node_after_contact_lost = scenario.read_node()

    # Step 5.
    at(20)
    scenario.order(desk, "allow_move", candidate="HS-017", reason="mất điện máy M12")

    # Steps 6 and 7.
    at(21, 30)
    scenario.sign_in(m31, "HS-017")
    seen.paper_on_m31 = scenario.paper(m31)
    scenario.open_pages.append(m31)
    seen.node_after_sign_in_on_m31 = scenario.read_node()

    # Step 8.
    at(22)
    if extra_time:
        scenario.order(
            desk,
            "extend_time",
            candidate="HS-017",
            minutes=3,
            reason="thời gian mất do sự cố T+18:40 → T+21:30",
        )
    seen.remaining_after_step_8 = m31.get(scenario.path("status/")).json()["remaining_seconds"]
    seen.node_after_step_8 = scenario.read_node()

    # Step 9, with variation (a) in the middle of it.
    at(24)
    scenario.answer_questions(m31, page, [15, 16])
    if restart_node:
        at(25)
        seen.node_before_restart = scenario.read_node()
        scenario.restart("node")
        seen.node_after_restart = scenario.read_node()
        seen.paper_after_restart = scenario.paper(m31)
    at(39)
    scenario.answer_questions(m31, page, range(17, len(page.questions) + 1))
    at(40)
    if m31.post(scenario.path("hand-in/"), {}).status != 303:
        raise RehearsalError("HS-017 could not hand in")
    scenario.open_pages.remove(m31)
    seen.node_after_hand_in = scenario.read_node()

    # Step 10: the power is back on M12 and its old page sends what it had.
    at(41)
    seen.late_requests_of_m12 = [
        scenario.save(m12, *seen.lost_choice).status,
        m12.post(scenario.path("hand-in/"), {}).status,
    ]
    seen.node_after_late_requests = scenario.read_node()
    # The sync worker runs all the while and finds nobody.
    seen.central_while_off = scenario.command(
        "node", "sync_events", "--once", must_succeed=False
    )

    # The time of HS-018 runs out with nobody asking; the session is closed.
    scenario.open_pages.clear()
    at(45)
    scenario.command("node", "run_exam_clock", "--once")
    at(50)
    scenario.order(desk, "close")

    # Step 12.
    candidate = seen.node_after_release["candidates"]["HS-017"]["public_id"]
    seen.history_page = desk.get(scenario.path(f"invigilate/candidates/{candidate}/")).text
    printed = scenario.command(
        "node", "manage_node_exam_dossier", "export",
        "--session", scenario.plan["session"],
        "--actor", scenario.plan["invigilator"],
        "--output-dir", scenario.workspace,
    )  # fmt: skip
    dossier = Path(re.search(r"^dossier: (.+)$", printed, re.MULTILINE).group(1))
    public_key = scenario.workspace / "set-dossier-key.pem"
    seen.dossier, seen.dossier_public_key = dossier.read_bytes(), public_key.read_bytes()
    seen.dossier_verification = scenario.command(
        "central", "manage_exam_dossier", "verify", dossier, "--public-key-file", public_key
    )
    seen.node_at_the_end = scenario.read_node("--try-to-change-the-log")

    # Step 11: Central is back, two hours later; the worker runs twice.
    seen.central_was_off = deployment.central.popen.poll() is not None
    scenario.restart("central")
    for minutes in (180, 181):
        at(minutes)
        scenario.command("node", "sync_events", "--once")
    printed = scenario.command(
        "central", "manage_central_exam_results", "list", "--session", scenario.plan["session"]
    )
    seen.central_results = [
        line for line in printed.splitlines() if line.startswith("submission ")
    ]
    seen.reconciliation = scenario.command(
        "central", "manage_central_exam_results", "reconcile", "--dossier", dossier
    )
    return seen
