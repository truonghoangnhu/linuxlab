"""Phase 2 backlog E19: the exam-mode profile of a workstation
(deploy/exam-mode/), as far as it can be tested without a workstation.

Every path of the tool points into a directory of the test, and every
command it would run is recorded instead of run, but for openssl. Nothing
here touches the machine the tests run on. What the profile does to a real
operating system was tried in a virtual machine:
docs/development/EXAM_MODE_PROFILE.md.
"""

import configparser
import contextlib
import datetime
import grp
import importlib.util
import json
import os
import re
import shutil
import subprocess
import types
import uuid
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from cryptography.x509.oid import NameOID

PROFILE = Path(__file__).resolve().parents[2] / "deploy" / "exam-mode"
SESSION = "6653bd0c-3e41-440c-b99f-14a87dc4c1f1"
CONFIG = """\
[node]
name = node.lab.test
address = 10.0.2.2
[workstation]
label = m01
[exam-mode]
"""
HID, HUB, STORAGE, NETWORK = 0x03, 0x09, 0x08, 0x02
# The administrator's, under the names that exam mode uses.
OTHER_TABLE = "table inet linuxlab_exam {\n\tchain mine {\n\t}\n}\n"
OTHER_RULE = 'ACTION=="add", SUBSYSTEM=="usb", TAG+="mine"\n'
real_rmtree = shutil.rmtree


def load():
    spec = importlib.util.spec_from_file_location(
        "linuxlab_exam_mode", PROFILE / "linuxlab_exam_mode.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Interrupted(BaseException):
    """The tool is killed, or the power goes, right before a command."""


class Machine:
    """What the tool sees instead of a workstation: files in a directory,
    and commands that are written down. What systemd, logind and the user
    database would do is imitated as far as the tool looks at it. `answers`
    maps the beginning of a command line to (exit status, output): such a
    command says so and does nothing. `firewall` is the table of exam
    mode's name as nft shows it, or False."""

    EXAM = frozenset(
        {
            "linuxlab-exam.target",
            "linuxlab-exam-guard.service",
            "linuxlab-exam-kiosk.service",
            "linuxlab-exam-console.service",
            "linuxlab-exam-keys.service",
            "linuxlab-exam-verify.timer",
        }
    )

    def __init__(self, root):
        self.root = root
        self.commands = []
        self.answers = {}
        self.real_run = None
        self.active = {"graphical.target"}
        self.absent = set()
        self.oneshots = set()
        self.outlives = False  # Processes of the kiosk outlive its unit,
        self.stubborn = False  # and even being killed.
        self.kiosk_processes = False
        self.users = set()
        self.firewall = False
        self.masks = root / "root/run/systemd/system"
        self.now = 1000.0
        self.clock = 0
        self.interrupt_at = None

    def systemctl(self, action, *arguments):
        units = [argument for argument in arguments if not argument.startswith("-")]
        if action == "is-active":
            return (0 if units[0] in self.active else 3), ""
        if action == "show" and "ActiveState" in arguments:
            return 0, "active" if units[-1] in self.active else "inactive"
        if action == "show" and "LoadState" in arguments:
            kind = "oneshot" if units[-1] in self.oneshots else "simple"
            state = "not-found" if units[-1] in self.absent else "loaded"
            return 0, f"Type={kind}\nLoadState={state}\nCanStart=yes\n"
        if action == "list-units" and not any("getty" in unit for unit in units):
            shown = sorted(unit for unit in self.active if not unit.endswith(".target"))
            return 0, "".join(f"{unit} loaded active running\n" for unit in shown)
        if action == "isolate":
            (target,) = units
            self.active = set(self.EXAM) if target == "linuxlab-exam.target" else {target}
            self.kiosk_processes = "linuxlab-exam-kiosk.service" in self.active or (
                self.kiosk_processes and self.outlives
            )
        elif action == "start":
            self.active |= set(units)
        elif action == "stop":
            self.active -= set(units)
            if "linuxlab-exam-kiosk.service" in units:
                self.kiosk_processes = self.outlives
        elif action == "mask":
            self.masks.mkdir(parents=True, exist_ok=True)
            for unit in units:
                if not (self.masks / unit).is_symlink():
                    (self.masks / unit).symlink_to("/dev/null")
                    self.clock += 1
                    os.utime(self.masks / unit, ns=(self.clock,) * 2, follow_symlinks=False)
        elif action == "unmask":
            for unit in units:
                (self.masks / unit).unlink(missing_ok=True)
        elif action == "get-default":
            link = self.root / "root/etc/systemd/system/default.target"
            return 0, link.readlink().name if link.is_symlink() else "graphical.target"
        return 0, ""

    def act(self, command, stdin):
        name, *arguments = map(str, command)
        if name == "systemctl":
            return self.systemctl(*arguments)
        if name == "pgrep":
            return (0 if self.kiosk_processes else 1), ""
        if name == "pkill" and not self.stubborn:
            self.kiosk_processes = False
        if name == "nft":
            if arguments[0] == "list":
                return (0, self.firewall) if self.firewall else (1, "No such file or directory")
            _, _, loaded = stdin.partition("delete table inet linuxlab_exam\n")
            self.firewall = loaded or False
        if name == "useradd":
            self.users.add(arguments[-1])
        if name == "userdel":
            self.users.discard(arguments[-1])
        return 0, ""

    def getpwnam(self, name):
        if name not in self.users:
            raise KeyError(name)
        return types.SimpleNamespace(pw_uid=999, pw_gid=999)

    def sleep(self, seconds):
        self.now += seconds

    def run(self, *command, check=True, stdin=None):
        line = " ".join(str(part) for part in command)
        if command[0] == "openssl":
            return self.real_run(*command, check=check, stdin=stdin)
        if self.interrupt_at == len(self.commands):
            raise Interrupted(line)
        self.commands.append(line if stdin is None else f"{line} << {stdin}")
        answers = [answer for start, answer in self.answers.items() if line.startswith(start)]
        status, output = answers[-1] if answers else self.act(command, stdin)
        if check and status:
            raise self.error(f"{command[0]} failed: {output}")
        return subprocess.CompletedProcess(command, status, output, output if status else "")

    def usb(self, name, *classes, identity="1234:5678", authorized="1"):
        path = self.root / "sys/usb" / name
        path.mkdir(parents=True)
        vendor, product = identity.split(":")
        (path / "idVendor").write_text(vendor + "\n")
        (path / "idProduct").write_text(product + "\n")
        (path / "descriptors").write_bytes(descriptors(*classes))
        (path / "authorized").write_text(authorized + "\n")
        return path

    def usb_host(self, name="usb1"):
        path = self.root / "sys/usb" / name
        path.mkdir(parents=True)
        (path / "authorized_default").write_text("1\n")
        return path / "authorized_default"

    def display(self, name, status):
        path = self.root / "sys/drm" / f"card0-{name}"
        path.mkdir(parents=True)
        (path / "status").write_text(status + "\n")
        return path / "status"


def descriptors(*classes):
    device = bytes([18, 1]) + bytes(16)
    configuration = bytes([9, 2]) + bytes(7)
    interfaces = b"".join(
        bytes([9, 4, number, 0, 1, kind, 0, 0, 0]) + bytes([7, 5]) + bytes(5)
        for number, kind in enumerate(classes)
    )
    return device + configuration + interfaces


@pytest.fixture
def tool():
    return load()


@pytest.fixture
def machine(tool, tmp_path, monkeypatch):
    machine = Machine(tmp_path)
    machine.real_run, machine.error = tool.run, tool.ExamModeError
    monkeypatch.setattr(tool, "run", machine.run)
    for name, value in vars(tool).items():
        if name.isupper() and isinstance(value, Path) and name != "SOURCE":
            monkeypatch.setattr(tool, name, tmp_path / "root" / str(value).lstrip("/"))
    # A path may also come from the configuration, past the loop above. As
    # root such a mistake would change the machine the tests run on.
    mkdir = Path.mkdir

    def mkdir_of_the_test(path, *args, **kwargs):
        assert path.is_relative_to(tmp_path), f"{path} is outside the directory of the test"
        return mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", mkdir_of_the_test)
    monkeypatch.setattr(tool, "USB", tmp_path / "sys/usb")
    monkeypatch.setattr(tool, "DRM", tmp_path / "sys/drm")
    for path, text in ((tool.SYSRQ, "176\n"), (tool.FOREGROUND, "tty7\n"), (tool.MOUNTS, "")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    machine.switch_on = lambda: tool.write_file(tool.BOOT_ID, f"{uuid.uuid4()}\n")
    machine.switch_on()
    (tmp_path / "root/run").mkdir(exist_ok=True)
    (tmp_path / "root/etc/systemd/system").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(tool.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(tool.os, "fchown", lambda *a: None)
    monkeypatch.setattr(tool.os, "chown", lambda *a: None)
    monkeypatch.setattr(tool.pwd, "getpwnam", machine.getpwnam)
    monkeypatch.setattr(grp, "getgrnam", machine.getpwnam)
    clock = types.SimpleNamespace(monotonic=lambda: machine.now, sleep=machine.sleep)
    monkeypatch.setattr(tool, "time", clock)
    return machine


@pytest.fixture
def config(tool):
    return tool.Config(CONFIG)


# --- configuration --------------------------------------------------------------------------


def test_the_example_configuration_is_a_valid_one(tool):
    config = tool.Config((PROFILE / "exam-mode.conf.example").read_text())
    assert config.node_name == "node.example.invalid"
    assert config.usb_allowed == frozenset()
    assert config.ntp_servers == []


@pytest.mark.parametrize(
    ("old", "new"),
    [
        # Caddy needs the name: a browser sends none to an address.
        ("name = node.lab.test", "name = 10.0.2.2"),
        ("name = node.lab.test", "name = node.lab.test/exam"),
        ("name = node.lab.test", ""),
        ("address = 10.0.2.2", "address = node.lab.test"),
        ("address = 10.0.2.2", "address = 10.0.2.0/24"),
        ("label = m01", "label = M01; rm"),
        ("label = m01", "label ="),
        ("[exam-mode]", "[exam-mode]\nmax_hours = 0"),
        ("[exam-mode]", "[exam-mode]\nmax_hours = 100"),
        ("[exam-mode]", "[exam-mode]\nusb_allowed = everything"),
        ("[exam-mode]", "[exam-mode]\ndisplay = ../../x"),
        ("[exam-mode]", "[exam-mode]\nbrowser = chrome"),
        ("[exam-mode]", "[exam-mode]\nbrowser_policy_dir = /etc/a:/etc/b"),
        ("[exam-mode]", "[exam-mode]\nntp_servers = pool.ntp.org"),
    ],
)
def test_a_configuration_that_cannot_be_right_is_refused(tool, old, new):
    assert old in CONFIG
    with pytest.raises(tool.ExamModeError):
        tool.Config(CONFIG.replace(old, new))


# --- network --------------------------------------------------------------------------------


def _chain(rules, name):
    return re.search(rf"chain {name} {{\n(.*?)\n\t}}", rules, re.DOTALL).group(1)


def test_the_firewall_lets_out_only_what_is_named(tool, config):
    rules = tool.firewall_rules(config)

    for name in ("input", "output", "forward"):
        assert f"type filter hook {name} priority -10; policy drop;" in _chain(rules, name)
    accepted = [line.strip() for line in _chain(rules, "output").splitlines()[1:]]
    assert accepted == [
        'oifname "lo" accept',
        "ip daddr 10.0.2.2 tcp dport 443 accept",
        "udp sport 68 udp dport 67 accept",
    ]
    # Nothing comes in but answers: no port of this machine is open, and
    # a connection from before exam mode is worth nothing.
    incoming = [line.strip() for line in _chain(rules, "input").splitlines()[1:]]
    assert incoming == [
        'iifname "lo" accept',
        "ip saddr 10.0.2.2 tcp sport 443 ct state established accept",
        "udp sport 67 udp dport 68 accept",
    ]
    assert "dport 53" not in rules


def test_time_servers_and_ipv6_are_exceptions_only_when_configured(tool):
    text = CONFIG.replace("10.0.2.2", "fd00::2") + "ntp_servers = 10.0.2.3\n"
    rules = tool.firewall_rules(tool.Config(text))
    assert "ip6 daddr fd00::2 tcp dport 443 accept" in rules
    assert "ip daddr 10.0.2.3 udp dport 123 accept" in rules
    assert "nd-neighbor-solicit" in rules
    assert "icmp" not in tool.firewall_rules(tool.Config(CONFIG))


def test_the_firewall_table_says_whose_it_is(tool, config):
    """Of the table, not of a rule: it is there also after a flush."""
    _, _, loaded = tool.firewall_rules(config).partition("delete table inet linuxlab_exam\n")
    assert loaded.startswith('table inet linuxlab_exam {\n\tcomment "LinuxLab exam mode"\n')


def test_a_firewall_that_is_gone_or_changed_is_noticed(tool, machine, config):
    machine.answers["nft list"] = (0, "table as it was loaded")
    tool.apply_firewall(config)
    assert tool.firewall_problem() == ""

    machine.answers["nft list"] = (0, "table with one more accept")
    assert "changed" in tool.firewall_problem()
    machine.answers["nft list"] = (1, "")
    assert "not loaded" in tool.firewall_problem()


# --- USB ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("classes", "identity", "allowed"),
    [
        ((HID,), "1:1", True),
        ((HID, HID), "1:1", True),
        ((HUB,), "1:1", True),
        ((STORAGE,), "1:1", False),
        # A stick that calls itself a keyboard as well.
        ((HID, STORAGE), "1:1", False),
        ((NETWORK,), "1:1", False),
        ((NETWORK,), "0b95:1790", True),
        # Naming a stick does not let it in.
        ((STORAGE,), "0b95:1790", False),
        ((), "0b95:1790", False),
    ],
)
def test_which_usb_devices_are_let_in(tool, classes, identity, allowed):
    named = frozenset({"0b95:1790"})
    assert tool.usb_is_allowed(identity, descriptors(*classes), named) is allowed


def test_descriptors_that_make_no_sense_let_nothing_in(tool):
    broken = descriptors(HID) + bytes([0, 4])
    assert tool.interface_classes(broken) == set()
    assert tool.interface_classes(descriptors(HID)[:-3]) == set()
    assert not tool.usb_is_allowed("1:1", broken, frozenset())


def test_a_device_plugged_in_during_the_exam_is_judged(tool, machine, config):
    stick = machine.usb("1-2", STORAGE, authorized="0")
    keyboard = machine.usb("1-3.1", HID, authorized="0")

    assert tool.judge_usb(stick, config) is False
    assert tool.judge_usb(keyboard, config) is True
    assert (stick / "authorized").read_text().strip() == "0"
    assert (keyboard / "authorized").read_text().strip() == "1"
    assert tool.usb_problem(config) == ""

    (stick / "authorized").write_text("1")
    assert "1-2" in tool.usb_problem(config)


def test_storage_with_something_mounted_stops_the_precheck_and_an_empty_reader_does_not(
    tool, machine
):
    disk = machine.usb("1-2", STORAGE) / "1-2:1.0/host0/target0/0:0:0:0/block/sda"
    (disk / "holders").mkdir(parents=True)
    (disk / "dev").write_text("8:0\n")
    partition = disk / "sda1"
    (partition / "holders").mkdir(parents=True)
    (partition / "partition").write_text("1\n")
    (partition / "dev").write_text("8:1\n")
    assert tool.usb_storage_in_use() == []

    tool.MOUNTS.write_text("29 1 8:1 / /media/usb rw - vfat /dev/sda1 rw\n")
    assert tool.usb_storage_in_use() == ["1-2 (1234:5678)"]


# --- displays -------------------------------------------------------------------------------


def test_one_display_is_chosen_and_every_other_connector_is_forced_off(tool, machine, config):
    laptop = machine.display("eDP-1", "connected")
    hdmi = machine.display("HDMI-A-1", "disconnected")
    writeback = machine.display("Writeback-1", "unknown")

    chosen = tool.choose_display(config, None, tool.connected_displays())
    tool.apply_display(chosen)

    assert chosen == "eDP-1"
    assert laptop.read_text().strip() == "connected"
    # Also the one nothing is plugged into yet.
    assert hdmi.read_text() == "off"
    assert writeback.read_text().strip() == "unknown"
    assert tool.display_problem(chosen) == ""
    hdmi.write_text("connected")
    assert "HDMI-A-1" in tool.display_problem(chosen)


def test_two_displays_are_not_chosen_between(tool, config):
    with pytest.raises(tool.ExamModeError, match="more than one"):
        tool.choose_display(config, None, ["DP-1", "HDMI-A-1"])
    with pytest.raises(tool.ExamModeError, match="no display"):
        tool.choose_display(config, None, [])
    # During an exam: the one it began with.
    assert tool.choose_display(config, "DP-1", ["DP-1", "HDMI-A-1"]) == "DP-1"
    named = tool.Config(CONFIG + "display = HDMI-A-1\n")
    assert tool.choose_display(named, None, ["DP-1", "HDMI-A-1"]) == "HDMI-A-1"
    with pytest.raises(tool.ExamModeError, match="HDMI-A-1"):
        tool.choose_display(named, None, ["DP-1"])


# --- the browser ----------------------------------------------------------------------------


def test_the_browser_reaches_the_exam_pages_of_the_node_and_nothing_else(tool, config):
    policy = tool.browser_policy(config, "LinuxLab kiosk CA")

    assert "*" in policy["URLBlocklist"]
    assert "chrome://*" in policy["URLBlocklist"]
    assert policy["URLAllowlist"] == ["https://node.lab.test/exam/"]
    assert policy["SSLErrorOverrideAllowed"] is False
    assert policy["DownloadRestrictions"] == 3
    assert policy["AllowFileSelectionDialogs"] is False
    assert policy["DeveloperToolsAvailability"] == 2
    assert policy["ExtensionInstallBlocklist"] == ["*"]
    (choice,) = policy["AutoSelectCertificateForUrls"]
    assert json.loads(choice) == {
        "pattern": "https://node.lab.test",
        "filter": {"ISSUER": {"CN": "LinuxLab kiosk CA"}},
    }


def test_the_browser_is_started_with_the_node_and_the_session_and_its_sandbox(tool, config):
    command = tool.browser_command(config, SESSION)
    assert command[-1] == f"https://node.lab.test/exam/{SESSION}/check-in/"
    assert "--kiosk" in command
    # No DNS: one name, one address.
    assert "--host-resolver-rules=MAP node.lab.test 10.0.2.2, MAP * ~NOTFOUND" in command
    joined = " ".join(command)
    for weakening in ("sandbox", "remote-debugging", "ignore-certificate", "insecure", "web-security"):
        assert weakening not in joined


# --- the credential -------------------------------------------------------------------------


def _certificate(label, key, days=30):
    now = datetime.datetime.now(datetime.UTC)
    ca = ec.generate_private_key(ec.SECP256R1())
    return (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, label)]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "LinuxLab kiosk CA")]))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=60))
        .not_valid_after(now + datetime.timedelta(days=days))
        .sign(ca, hashes.SHA256())
        .public_bytes(Encoding.PEM)
    )


@pytest.fixture
def key(tool, machine):
    key = ec.generate_private_key(ec.SECP256R1())
    tool.write_file(
        tool.KEY, key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()), 0o600
    )
    return key


def test_the_credential_must_be_of_this_key_this_label_and_in_time(tool, key, config):
    other = ec.generate_private_key(ec.SECP256R1())
    assert "no workstation certificate" in tool.credential_problem(config)

    for certificate, problem in (
        (_certificate("M01", key), ""),
        (_certificate("M02", key), "not that of workstation M01"),
        (_certificate("M01", other), "not made for the key"),
        (_certificate("M01", key, days=-1), "ended on"),
        (b"no certificate", "is not a certificate"),
    ):
        tool.CERTIFICATE.write_bytes(certificate)
        found = tool.credential_problem(config)
        assert problem in found
        assert bool(problem) == bool(found)


def test_a_workstation_draws_its_key_once_and_only_the_request_leaves_it(tool, machine, tmp_path):
    tool.write_file(tool.CONFIG, CONFIG)

    first = tool.request(tmp_path).read_text()
    private = tool.KEY.read_text()
    second = tool.request(tmp_path).read_text()

    assert tool.KEY.read_text() == private
    assert tool.KEY.stat().st_mode & 0o777 == 0o600
    assert "PRIVATE" not in first + second
    csr = x509.load_pem_x509_csr(first.encode())
    assert csr.subject.rfc4514_string() == "CN=M01"


# --- what the Node says ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "ahead", "expected"),
    [(200, 0, ""), (404, 0, "does not hold"), (403, 0, "refuses"), (503, 0, "refuses"),
     (302, 0, "refuses"), (200, 600, "clock")],
)  # fmt: skip
def test_the_node_is_asked_before_anything_is_locked(
    tool, config, monkeypatch, status, ahead, expected
):
    node_time = datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=ahead)
    monkeypatch.setattr(tool, "ask_node", lambda config, session: (status, node_time))
    problem = tool.node_problem(config, SESSION)
    assert expected in problem
    assert bool(expected) == bool(problem)


def test_a_node_that_does_not_answer_is_a_problem(tool, config, monkeypatch):
    def unreachable(config, session):
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(tool, "ask_node", unreachable)
    assert "does not answer" in tool.node_problem(config, SESSION)


# --- turning it on and off ------------------------------------------------------------------


@pytest.fixture
def ready(tool, machine, config, monkeypatch):
    """A workstation that passes the precheck, with a stick, a keyboard
    and SSH running."""
    monkeypatch.setattr(tool, "precheck", lambda *a, **k: [])
    monkeypatch.setattr(tool, "certificate_issuer", lambda path: "LinuxLab kiosk CA")
    monkeypatch.setattr(tool, "credential_problem", lambda config: "")
    tool.write_file(tool.CONFIG, CONFIG)
    tool.write_file(tool.VAR / "udev.rules", "rules")
    tool.DEFAULT_TARGET.symlink_to("/lib/systemd/system/graphical.target")
    machine.host = machine.usb_host()
    machine.stick = machine.usb("1-1", STORAGE)
    machine.keyboard = machine.usb("1-2", HID)
    machine.kept_out = machine.usb("1-3", NETWORK, authorized="0")
    machine.screen = machine.display("DP-1", "connected")
    machine.other_screen = machine.display("HDMI-A-1", "disconnected")
    machine.answers["systemctl is-enabled autovt"] = (1, "masked-runtime")
    machine.answers["systemctl is-enabled ctrl"] = (1, "masked-runtime")
    machine.active.add("ssh.service")
    machine.users.add("linuxlab-kiosk")
    return machine


def test_a_failed_precheck_changes_nothing(tool, machine, config, monkeypatch):
    monkeypatch.setattr(tool, "precheck", lambda *a, **k: ["two displays"])
    with pytest.raises(tool.ExamModeError, match="nothing was changed"):
        tool.activate(config, SESSION, 2)
    assert tool.load_state() is None
    assert machine.commands == []


def test_the_precheck_names_everything_that_is_in_the_way(tool, machine, config, monkeypatch):
    monkeypatch.setattr(tool, "node_problem", lambda config, session: "")
    machine.display("DP-1", "connected")
    machine.display("DP-2", "connected")
    machine.answers["loginctl list-sessions"] = (0, "3 1000 student seat0 tty2\n")
    machine.answers["loginctl show-session 3"] = (0, "Class=user\nState=active\n")
    config.browser = machine.root / "chrome"

    problems = "\n".join(tool.precheck(config, SESSION))

    for expected in ("browser", "no workstation key", "exit code", "exactly one display", "student"):
        assert expected in problems
    assert "student" not in "\n".join(tool.precheck(config, SESSION, close_sessions=True))


def test_activation_writes_down_the_way_back_before_it_changes_anything(tool, ready, config):
    def isolate(*command, **kwargs):
        if command[:2] == ("systemctl", "isolate"):
            state = tool.load_state()
            assert state["session"] == SESSION
            assert state["default_target"] == "/lib/systemd/system/graphical.target"
            assert state["units"] == ["ssh.service"]
            assert state["display"] == "DP-1"
            # A power cut from here on leads back into exam mode.
            assert tool.os.readlink(tool.DEFAULT_TARGET).endswith("linuxlab-exam.target")
            ready.isolated = True
        return ready.run(*command, **kwargs)

    tool.run = isolate
    tool.activate(config, SESSION, 2)
    assert ready.isolated
    with pytest.raises(tool.ExamModeError, match="active already"):
        tool.activate(config, SESSION, 2)


def test_an_activation_that_fails_half_way_is_undone(tool, ready, config):
    ready.answers["systemctl isolate --no-block linuxlab-exam.target"] = (1, "no such unit")
    with pytest.raises(tool.ExamModeError, match="no such unit"):
        tool.activate(config, SESSION, 2)
    assert tool.load_state() is None
    assert tool.os.readlink(tool.DEFAULT_TARGET) == "/lib/systemd/system/graphical.target"


@pytest.mark.parametrize("hours", [0, 9])
def test_exam_mode_always_has_an_end(tool, ready, config, hours):
    with pytest.raises(tool.ExamModeError, match="hours"):
        tool.activate(config, SESSION, hours)


@pytest.fixture
def active(tool, ready, config):
    tool.activate(config, SESSION, 2)
    tool.apply(config, tool.load_state())
    ready.commands.clear()
    return ready


def test_the_rules_are_applied_and_hold(tool, active, config):
    assert active.host.read_text() == "0"
    assert (active.stick / "authorized").read_text() == "0"
    assert (active.keyboard / "authorized").read_text().strip() == "1"
    assert active.other_screen.read_text() == "off"
    assert tool.SYSRQ.read_text() == "0"
    assert tool.UDEV_RULES.exists()
    assert tool.state_problems(config, tool.load_state()) == {}


def test_the_network_is_closed_first_whatever_fails_after_it(tool, ready, config):
    tool.activate(config, SESSION, 2)
    ready.commands.clear()
    ready.answers["udevadm"] = (1, "broken")
    with pytest.raises(tool.ExamModeError):
        tool.apply(config, tool.load_state())
    assert ready.commands[0].startswith("nft -f - << table inet linuxlab_exam")


def test_deactivation_restores_what_was_there(tool, active):
    tool.deactivate()

    assert tool.load_state() is None
    assert tool.os.readlink(tool.DEFAULT_TARGET) == "/lib/systemd/system/graphical.target"
    assert active.host.read_text() == "1"
    assert (active.stick / "authorized").read_text() == "1"
    # Kept out before exam mode, and still.
    assert (active.kept_out / "authorized").read_text().strip() == "0"
    assert active.other_screen.read_text() == "detect"
    assert tool.SYSRQ.read_text() == "176"
    assert not tool.UDEV_RULES.exists()
    assert not tool.RUN.exists()
    assert any("delete table inet linuxlab_exam" in line for line in active.commands)
    assert "systemctl isolate --no-block graphical.target" in active.commands
    assert "systemctl start ssh.service" in active.commands


def test_a_deactivation_that_fails_is_finished_later_and_never_turned_around(
    tool, active, config
):
    active.answers["nft -f"] = (1, "busy")
    with pytest.raises(tool.ExamModeError, match="firewall"):
        tool.deactivate()
    # Already sure to start normally; and the timer goes on taking the
    # rules away instead of putting them back.
    assert tool.os.readlink(tool.DEFAULT_TARGET) == "/lib/systemd/system/graphical.target"
    assert tool.is_expired(tool.load_state())

    del active.answers["nft -f"]
    tool.verify_active(config)
    assert tool.load_state() is None


def test_deactivation_on_a_machine_without_exam_mode_harms_nothing(tool, ready):
    tool.deactivate()
    assert active_default(tool) == "/lib/systemd/system/graphical.target"
    assert not any("isolate" in line for line in ready.commands)


def active_default(tool):
    return tool.os.readlink(tool.DEFAULT_TARGET)


def test_exam_mode_ends_by_itself(tool, active, config):
    state = tool.load_state()
    ends = datetime.datetime.fromisoformat(state["expires_at"])
    begins = datetime.datetime.fromisoformat(state["activated_at"])
    second = datetime.timedelta(seconds=1)
    assert not tool.is_expired(state, ends - second)
    assert tool.is_expired(state, ends)
    # A clock that lost its battery does not lock the machine for years.
    assert tool.is_expired(state, begins - datetime.timedelta(days=2))

    tool.save_state({**state, "expires_at": begins.isoformat()})
    tool.verify_active(config)
    assert tool.load_state() is None


def test_a_rule_that_was_lifted_is_put_back(tool, active, config):
    active.host.write_text("1")
    active.other_screen.write_text("connected")
    tool.verify_active(config)
    assert active.host.read_text() == "0"
    assert active.other_screen.read_text() == "off"
    assert "systemctl stop linuxlab-exam-kiosk.service" not in active.commands


def test_while_a_rule_does_not_hold_there_is_no_kiosk_and_no_credential(
    tool, active, config, key
):
    active.answers["nft list"] = (1, "")

    with pytest.raises(tool.ExamModeError, match="held"):
        tool.verify_active(config)
    assert "systemctl stop linuxlab-exam-kiosk.service" in active.commands

    with pytest.raises(tool.ExamModeError, match="no kiosk"):
        tool.prepare(config, tool.load_state())
    assert not (tool.KIOSK_RUN / "pki").exists()
    assert not any("pk12util" in line for line in active.commands)


def test_the_browser_gets_the_credential_when_every_rule_holds(tool, active, config, key):
    tool.CERTIFICATE.write_bytes(_certificate("M01", key))
    tool.NODE_ROOT.write_text("root")
    tool.KIOSK_HOME.mkdir(parents=True)

    tool.prepare(config, tool.load_state())

    (given,) = [line for line in active.commands if line.startswith("pk12util")]
    # The password is in a file, never on a command line others can read.
    assert str(tool.RUN / "bundle.password") in given
    assert not (tool.RUN / "bundle.p12").exists()
    assert not (tool.RUN / "bundle.password").exists()
    assert (tool.KIOSK_HOME / ".pki").readlink() == tool.KIOSK_RUN / "pki"
    assert SESSION in (tool.KIOSK_RUN / "browser").read_text()


def test_a_remote_access_service_or_another_login_is_a_problem(tool, active, config):
    active.active.add("xrdp.service")
    assert "xrdp" in tool.remote_problem()
    active.active.discard("xrdp.service")
    active.answers["loginctl list-sessions"] = (0, "9 1000 student - pts/0\n")
    active.answers["loginctl show-session 9"] = (0, "Class=user\nState=active\n")
    assert "student" in tool.remote_problem()
    active.answers["loginctl list-sessions"] = (0, "9 999 linuxlab-kiosk seat0 tty7\n")
    assert tool.remote_problem() == ""


def test_a_login_prompt_on_another_terminal_is_a_problem(tool, active):
    assert tool.terminal_problem() == ""
    active.answers["systemctl list-units"] = (0, "getty@tty1.service loaded active running\n")
    assert "getty@tty1.service" in tool.terminal_problem()


def test_an_expired_machine_that_is_switched_on_is_not_handled_from_its_own_unit(tool, active):
    state = tool.load_state()
    tool.save_state({**state, "expires_at": state["activated_at"]})
    for action in ("apply", "prepare"):
        active.commands.clear()
        with pytest.raises(tool.ExamModeError, match="over"):
            tool.run_for_a_unit(action, types.SimpleNamespace())
        assert active.commands == [
            "systemctl start --no-block linuxlab-exam-verify.service",
        ]


def test_the_units_do_nothing_on_a_machine_that_is_not_in_exam_mode(tool, ready, config):
    ready.commands.clear()
    tool.verify_active(config)
    for action in ("apply", "prepare", "usb-event"):
        with pytest.raises(tool.ExamModeError, match="not active"):
            tool.run_for_a_unit(action, types.SimpleNamespace(device="1-1"))
    assert ready.commands == []


# --- a way back that fails half-way ----------------------------------------------------------


def assert_everyday_machine(tool, machine):
    """Everything exam mode changed is as it was, and nothing is left of
    the activation."""
    assert "graphical.target" in machine.active
    assert not machine.active & machine.EXAM
    assert "ssh.service" in machine.active
    assert not machine.kiosk_processes
    assert not machine.firewall
    assert machine.host.read_text().strip() == "1"
    assert (machine.stick / "authorized").read_text().strip() == "1"
    assert (machine.kept_out / "authorized").read_text().strip() == "0"
    assert machine.other_screen.read_text() == "detect"
    assert tool.SYSRQ.read_text().strip() == "176"
    assert active_default(tool) == "/lib/systemd/system/graphical.target"
    assert not list(machine.masks.glob("*"))
    for path in (tool.STATE, tool.RUN, tool.UDEV_RULES, tool.KIOSK_RUN / "pki"):
        assert not path.exists(), path


STAGES = {
    "stopping the kiosk": "systemctl stop linuxlab-exam-kiosk.service",
    "udev": "udevadm",
    "masked units": "systemctl unmask",
    "firewall": "nft -f",
    "daemon-reload": "systemctl daemon-reload",
    "the default target": "systemctl get-default",
    "the normal target": "systemctl isolate --no-block graphical.target",
    "remote access": "systemctl start",
}


@pytest.mark.parametrize("command", STAGES.values(), ids=STAGES.keys())
def test_a_deactivation_that_fails_at_any_stage_is_finished_by_running_it_again(
    tool, active, command
):
    active.answers[command] = (1, "Transport endpoint is not connected")
    for _ in range(2):
        with pytest.raises(tool.ExamModeError, match="Transport endpoint"):
            tool.deactivate()
        # What it takes to go back is still written down, and the timer
        # goes on taking the rules away instead of putting them back.
        assert tool.load_state()["units"] == ["ssh.service"]
        assert tool.is_expired(tool.load_state())
        assert active_default(tool) == "/lib/systemd/system/graphical.target"

    del active.answers[command]
    tool.deactivate()
    assert_everyday_machine(tool, active)
    tool.deactivate()
    assert_everyday_machine(tool, active)


@pytest.mark.parametrize("name", [".default.target.linuxlab", "sysrq", "saved.json", "state.json"])
def test_a_file_that_cannot_be_changed_is_not_passed_over(tool, active, monkeypatch, name):
    def refuse(method):
        real = getattr(Path, method)

        def refused(path, *args, **kwargs):
            if path.name == name:
                raise PermissionError(f"not permitted: {path}")
            return real(path, *args, **kwargs)

        return refused

    with monkeypatch.context() as broken:
        for method in ("write_text", "read_text", "unlink", "symlink_to"):
            broken.setattr(Path, method, refuse(method))
        broken.setattr(tool.shutil, "rmtree", refuse_tree(name))
        with pytest.raises((tool.ExamModeError, OSError), match="not permitted"):
            tool.deactivate()
    assert tool.STATE.exists()

    tool.deactivate()
    assert_everyday_machine(tool, active)


def refuse_tree(name):
    def rmtree(path, ignore_errors=False):
        if any(inside.name == name for inside in Path(path).rglob("*")):
            if ignore_errors:
                return
            raise PermissionError(f"not permitted: {path}")
        real_rmtree(path, ignore_errors=ignore_errors)

    return rmtree


@pytest.mark.parametrize("restarted", [False, True], ids=["killed", "power cut"])
def test_a_deactivation_interrupted_at_any_command_is_finished_by_running_it_again(
    tool, ready, config, restarted
):
    """At every single command, one after the other: after being killed
    there the next run finishes it, and after a power cut the machine
    starts normally or back into the exam, and the next run finishes it."""
    at, finished = 0, False
    while not finished:
        ready.active = {"graphical.target", "ssh.service"}
        ready.screen.write_text("connected")
        ready.other_screen.write_text("disconnected")
        tool.activate(config, SESSION, 2)
        tool.apply(config, tool.load_state())
        (tool.KIOSK_RUN / "pki").mkdir(parents=True)
        ready.commands.clear()
        ready.interrupt_at = at
        try:
            tool.deactivate()
            finished = True
        except Interrupted:
            pass
        ready.interrupt_at = None
        if restarted and not finished:
            switch_off_and_on(tool, ready)
        assert finished or tool.load_state() is not None, ready.commands
        tool.deactivate()
        assert_everyday_machine(tool, ready)
        at += 1
    assert at > 10


def switch_off_and_on(tool, machine):
    """/run is empty, the kernel starts from its defaults, and systemd
    from the default target."""
    for path in (tool.RUN, tool.KIOSK_RUN, machine.masks):
        real_rmtree(path, ignore_errors=True)
    tool.UDEV_RULES.unlink(missing_ok=True)
    tool.SYSRQ.write_text("176")
    machine.host.write_text("1")
    (machine.stick / "authorized").write_text("1")
    machine.other_screen.write_text("detect")
    machine.firewall = machine.kiosk_processes = False
    machine.switch_on()
    machine.systemctl("isolate", active_default(tool).rsplit("/", 1)[1])
    if "graphical.target" in machine.active:
        machine.active.add("ssh.service")


def test_a_stage_begins_only_when_the_one_before_is_done(tool, active):
    """The normal target ends the timer that tries again, and a service
    that ran before may open the machine to others."""
    active.answers["nft -f"] = (1, "busy")
    with pytest.raises(tool.ExamModeError, match="busy"):
        tool.deactivate()
    assert not any("isolate" in line for line in active.commands)

    active.answers = {"systemctl isolate --no-block graphical.target": (1, "refused")}
    with pytest.raises(tool.ExamModeError, match="refused"):
        tool.deactivate()
    assert "systemctl start ssh.service" not in active.commands


def test_a_unit_of_exam_mode_that_keeps_running_is_noticed(tool, active):
    active.answers["systemctl isolate --no-block graphical.target"] = (0, "")
    active.active.add("graphical.target")
    with pytest.raises(tool.ExamModeError, match="still running: .*linuxlab-exam-guard.service"):
        tool.deactivate()
    assert tool.STATE.exists()


def test_a_service_that_starts_and_does_not_run_is_noticed(tool, active):
    active.answers["systemctl start"] = (0, "")
    with pytest.raises(tool.ExamModeError, match="ssh.service: .*does not run"):
        tool.deactivate()
    assert tool.STATE.exists()


def test_the_record_goes_only_after_what_belongs_to_this_start(tool, active, monkeypatch):
    """The other way round the next activation would take the old
    saved.json for its own."""
    with monkeypatch.context() as broken:
        broken.setattr(tool.shutil, "rmtree", refuse_tree("saved.json"))
        with pytest.raises(tool.ExamModeError, match="not permitted"):
            tool.deactivate()
    assert tool.STATE.exists()
    with monkeypatch.context() as broken:
        broken.setattr(tool.shutil, "rmtree", lambda path, **kwargs: None)
        with pytest.raises(tool.ExamModeError, match="still there"):
            tool.deactivate()
    tool.deactivate()
    assert_everyday_machine(tool, active)


def test_nothing_new_starts_before_exam_mode_has_ended_completely(
    tool, active, config, capsys
):
    active.answers["systemctl daemon-reload"] = (1, "busy")
    with pytest.raises(tool.ExamModeError):
        tool.deactivate()
    with pytest.raises(tool.ExamModeError, match="did not end completely"):
        tool.activate(config, SESSION, 2)
    assert tool.print_status() == 1
    assert "did not end completely" in capsys.readouterr().out


def test_a_machine_without_exam_mode_is_not_sent_to_another_target(tool, ready):
    ready.active = {"multi-user.target"}
    tool.deactivate()
    assert ready.active == {"multi-user.target"}


def test_the_way_back_is_forgotten_only_when_the_normal_target_is_really_there(tool, active):
    """`systemctl isolate --no-block` says yes to a job, not to its end."""
    active.answers["systemctl isolate --no-block graphical.target"] = (0, "")
    with pytest.raises(tool.ExamModeError, match="graphical.target"):
        tool.deactivate()
    assert tool.STATE.exists()
    assert tool.SAVED.exists()

    del active.answers["systemctl isolate --no-block graphical.target"]
    tool.deactivate()
    assert_everyday_machine(tool, active)


def test_a_record_that_makes_no_sense_does_not_lock_the_machine_for_good(tool, active):
    tool.STATE.write_text("{")
    tool.deactivate()
    # The distribution's own default, and what this start remembers.
    assert not tool.DEFAULT_TARGET.is_symlink()
    assert "graphical.target" in active.active
    assert not active.active & active.EXAM
    assert not active.firewall
    assert active.host.read_text() == "1"
    assert not tool.STATE.exists()


def test_the_units_that_must_not_be_left_are_those_of_the_profile(tool):
    units = {path.name for path in (PROFILE / "systemd").iterdir()}
    assert set(tool.EXAM_UNITS) == units - {tool.VERIFY_UNIT} == Machine.EXAM


def test_the_timer_finishes_a_deactivation_that_failed_after_the_rules_were_lifted(
    tool, active, config
):
    active.answers["systemctl daemon-reload"] = (1, "busy")
    with pytest.raises(tool.ExamModeError):
        tool.deactivate()
    with pytest.raises(tool.ExamModeError):
        tool.verify_active(config)
    del active.answers["systemctl daemon-reload"]
    tool.verify_active(config)
    assert_everyday_machine(tool, active)


def test_a_workstation_that_is_back_to_normal_is_not_isolated_again(tool, active):
    """Only a remote access service is missing: running it again must not
    stop what somebody started on the desktop since."""
    active.answers["systemctl start"] = (1, "failed")
    with pytest.raises(tool.ExamModeError, match="ssh.service"):
        tool.deactivate()
    active.answers.clear()
    active.active.add("started-by-hand.service")
    tool.deactivate()
    assert_everyday_machine(tool, active)
    assert "started-by-hand.service" in active.active


def test_what_ran_beside_the_normal_target_runs_again(tool, ready, config):
    """Started by hand or by a device: the normal target does not bring
    it. A login's own units and jobs that were done are not started."""
    others = {"started-by-hand.service", "systemd-rfkill.socket"}
    not_ours_to_start = {"user@1000.service", "getty@tty1.service", "done-once.service"}
    ready.active |= others | not_ours_to_start
    ready.oneshots.add("done-once.service")
    tool.activate(config, SESSION, 2)
    tool.apply(config, tool.load_state())
    assert not ready.active & others

    tool.deactivate()

    assert_everyday_machine(tool, ready)
    assert others <= ready.active
    assert not ready.active & not_ours_to_start


def test_a_remote_access_service_removed_meanwhile_does_not_keep_exam_mode_on(tool, active):
    active.absent.add("ssh.service")
    active.answers["systemctl start"] = (5, "Unit ssh.service not found")
    tool.deactivate()
    assert tool.load_state() is None


# --- what is the administrator's under the names of exam mode --------------------------------


def mask(machine, unit="ctrl-alt-del.target"):
    machine.systemctl("mask", "--runtime", unit)
    return machine.masks / unit


def administrators_own(tool, machine):
    """The administrator puts something under every name that exam mode
    uses on the running system. Returns whether all of it is there."""
    masks = [mask(machine, unit) for unit in tool.MASKED]
    tool.write_file(tool.UDEV_RULES, OTHER_RULE)
    machine.firewall = OTHER_TABLE

    def is_there():
        return (
            all(path.is_symlink() for path in masks)
            and tool.UDEV_RULES.read_text() == OTHER_RULE
            and machine.firewall == OTHER_TABLE
        )

    return is_there


def start_exam_mode(tool, config, machine):
    machine.active |= {"graphical.target", "ssh.service"}
    machine.screen.write_text("connected")
    machine.other_screen.write_text("disconnected")
    tool.activate(config, SESSION, 2)
    tool.apply(config, tool.load_state())


def test_a_mask_from_before_the_exam_is_still_there_however_often_it_is_ended(
    tool, ready, config
):
    masked = mask(ready)
    start_exam_mode(tool, config, ready)
    for _ in range(3):
        tool.deactivate()
        assert masked.is_symlink()
        assert not (ready.masks / "autovt@.service").is_symlink()


def test_a_udev_rule_made_after_the_exam_is_not_taken_away(tool, active):
    tool.deactivate()
    tool.write_file(tool.UDEV_RULES, OTHER_RULE)
    for _ in range(3):
        tool.deactivate()
        assert tool.UDEV_RULES.read_text() == OTHER_RULE


def test_a_firewall_table_on_a_machine_without_exam_mode_is_not_taken_away(tool, ready):
    ready.firewall = OTHER_TABLE
    for _ in range(3):
        tool.deactivate()
        assert ready.firewall == OTHER_TABLE


@pytest.mark.parametrize("before", ["never been on", "ended completely"])
def test_where_there_is_nothing_to_end_nothing_is_changed(tool, ready, config, capsys, before):
    if before == "ended completely":
        start_exam_mode(tool, config, ready)
        tool.deactivate()
    own = administrators_own(tool, ready)
    # Byte for byte what the profile has, and still not put there by it.
    tool.write_file(tool.UDEV_RULES.with_name("71-copy.rules"), "rules")
    tool.point_default_target("/lib/systemd/system/multi-user.target")
    tool.SYSRQ.write_text("1")
    ready.host.write_text("0")
    ready.active = {"multi-user.target", "theirs.service"}
    # Somebody uses the account for something else.
    ready.kiosk_processes = True
    was = _everything(ready.root)
    ready.commands.clear()

    for _ in range(3):
        capsys.readouterr()
        tool.deactivate()
        assert before in capsys.readouterr().out

    assert own()
    assert _everything(ready.root) == was
    assert ready.active == {"multi-user.target", "theirs.service"}
    assert ready.kiosk_processes
    # It was only asked, and nothing was told to do anything.
    assert {line.split()[1] for line in ready.commands} == {"is-active", "list"}


def test_what_the_administrator_has_lasts_through_many_exams(tool, ready, config):
    for unit in (*tool.MASKED, *tool.MASKED):
        masked = mask(ready, unit)
        start_exam_mode(tool, config, ready)
        assert {path.name for path in ready.masks.iterdir()} == set(tool.MASKED)
        tool.deactivate()
        assert list(ready.masks.iterdir()) == [masked]

        own = administrators_own(tool, ready)
        tool.deactivate()
        tool.deactivate()
        assert own()
        assert tool.load_state() is None
        assert not tool.RUN.exists()

        real_rmtree(ready.masks)
        tool.UDEV_RULES.unlink()
        ready.firewall = False


@pytest.mark.parametrize(
    "stage", ["the default target", "the normal target", "remote access"]
)
def test_a_rule_is_lifted_only_once_when_a_later_stage_fails(tool, active, stage):
    """However often it takes to finish: what is there under the same name
    since then is not exam mode's."""
    active.answers[STAGES[stage]] = (1, "Transport endpoint is not connected")
    with pytest.raises(tool.ExamModeError, match="Transport endpoint"):
        tool.deactivate()
    own = administrators_own(tool, active)
    tool.SYSRQ.write_text("1")
    active.host.write_text("0")
    with pytest.raises(tool.ExamModeError, match="Transport endpoint"):
        tool.deactivate()
    assert own()

    active.answers.clear()
    for _ in range(2):
        tool.deactivate()
        assert own()
        assert tool.SYSRQ.read_text() == "1"
        assert active.host.read_text() == "0"
        assert not tool.STATE.exists()
        assert not tool.RUN.exists()


def test_a_rule_is_lifted_only_once_when_another_one_cannot_be(tool, active):
    active.answers["nft -f"] = (1, "busy")
    with pytest.raises(tool.ExamModeError, match="busy"):
        tool.deactivate()
    masked = mask(active)
    tool.write_file(tool.UDEV_RULES, OTHER_RULE)
    active.answers.clear()
    tool.deactivate()
    assert masked.is_symlink()
    assert tool.UDEV_RULES.read_text() == OTHER_RULE
    assert not active.firewall


def test_what_is_new_after_an_interruption_is_not_taken_away(tool, ready, config):
    """Killed at any command, one after the other. The administrator puts
    their own where exam mode is gone already; then it is finished."""
    at, finished = 0, False
    while not finished:
        start_exam_mode(tool, config, ready)
        ready.commands.clear()
        ready.interrupt_at = at
        try:
            tool.deactivate()
            finished = True
        except Interrupted:
            pass
        ready.interrupt_at = None
        new = []
        if not ready.masks.exists() or not list(ready.masks.iterdir()):
            masked = mask(ready)
            new.append(masked.is_symlink)
        if not tool.UDEV_RULES.exists():
            tool.write_file(tool.UDEV_RULES, OTHER_RULE)
            new.append(lambda: tool.UDEV_RULES.read_text() == OTHER_RULE)
        if not ready.firewall:
            ready.firewall = OTHER_TABLE
            new.append(lambda: ready.firewall == OTHER_TABLE)
        tool.deactivate()
        assert all(is_there() for is_there in new), (at, ready.commands)
        assert len(new) == 3 or not finished

        real_rmtree(ready.masks, ignore_errors=True)
        tool.UDEV_RULES.unlink(missing_ok=True)
        ready.firewall = False
        assert_everyday_machine(tool, ready)
        at += 1
    assert at > 20


def test_a_default_target_chosen_before_the_end_stays(tool, active):
    active.answers["systemctl isolate --no-block graphical"] = (1, "refused")
    with pytest.raises(tool.ExamModeError, match="refused"):
        tool.deactivate()
    tool.point_default_target("/lib/systemd/system/multi-user.target")
    active.answers.clear()
    tool.deactivate()
    assert active_default(tool) == "/lib/systemd/system/multi-user.target"
    assert "multi-user.target" in active.active


def test_a_rule_file_that_was_changed_is_the_administrators_now(tool, active, capsys):
    tool.UDEV_RULES.write_text("rules and one more")
    tool.deactivate()
    assert tool.UDEV_RULES.read_text() == "rules and one more"
    assert f"kept, because exam mode did not write it: {tool.UDEV_RULES}" in capsys.readouterr().out
    tool.UDEV_RULES.unlink()
    assert_everyday_machine(tool, active)


def test_a_table_that_took_the_place_of_the_exams_is_the_administrators(tool, active, capsys):
    active.firewall = OTHER_TABLE
    tool.deactivate()
    assert active.firewall == OTHER_TABLE
    assert "kept, because exam mode did not load it" in capsys.readouterr().out
    active.firewall = False
    assert_everyday_machine(tool, active)


@pytest.mark.parametrize("keeps_the_mark", [True, False])
def test_the_table_of_the_exam_goes_whatever_the_kernel_keeps_of_it(
    tool, active, keeps_the_mark
):
    """Rules added to it do not make it another; and without its mark it
    is known by what it looked like when it was loaded."""
    if keeps_the_mark:
        active.firewall = active.firewall.replace("policy drop", "policy accept")
    else:
        active.firewall = active.firewall.replace(tool.MARK, "")
        tool.FIREWALL_SEEN.write_text(active.firewall)
    tool.deactivate()
    assert_everyday_machine(tool, active)


@pytest.mark.parametrize("default", ["1", "0"])
def test_usb_devices_are_let_in_again_as_they_would_have_been(tool, ready, config, default):
    """Kept out by the administrator is kept out during the exam and after
    it, a keyboard too; and where new devices were kept out, one that came
    during the exam still is."""
    ready.host.write_text(default)
    keyboard = ready.usb("1-4", HID, authorized="0")
    start_exam_mode(tool, config, ready)
    assert (keyboard / "authorized").read_text().strip() == "0"
    late = ready.usb("1-5", STORAGE, authorized="0")

    tool.deactivate()

    assert (keyboard / "authorized").read_text().strip() == "0"
    assert (late / "authorized").read_text().strip() == default
    assert ready.host.read_text() == default
    ready.host.write_text("1")
    assert_everyday_machine(tool, ready)


def test_the_precheck_refuses_a_udev_rule_and_what_is_left_of_an_exam(
    tool, machine, config, monkeypatch
):
    monkeypatch.setattr(tool, "node_problem", lambda config, session: "")
    assert "deactivate" not in "\n".join(tool.precheck(config, SESSION))
    tool.write_file(tool.UDEV_RULES, OTHER_RULE)
    assert str(tool.UDEV_RULES) in "\n".join(tool.precheck(config, SESSION))
    tool.RUN.mkdir()
    assert "run 'deactivate' first" in "\n".join(tool.precheck(config, SESSION))


# --- records that are lost or damaged -------------------------------------------------------


def lose_saved(tool):
    tool.SAVED.unlink()


def lose_run(tool):
    real_rmtree(tool.RUN)


def damage_saved(tool):
    tool.SAVED.write_text('{"sysrq": "1')


def replace_saved(tool):
    tool.SAVED.write_text('{"usb": 7, "masked": null}')


@pytest.mark.parametrize("verified", [False, True], ids=["at once", "after the timer ran"])
@pytest.mark.parametrize("harm", [lose_saved, lose_run, damage_saved, replace_saved])
def test_without_the_record_of_this_start_the_state_file_is_enough(
    tool, ready, config, harm, verified
):
    """And the timer, which puts the rules back, does not take the locked
    machine for the one that was there before."""
    masked = mask(ready)
    start_exam_mode(tool, config, ready)
    harm(tool)
    if verified:
        ready.host.write_text("1")
        tool.verify_active(config)
        assert ready.host.read_text() == "0"
    tool.deactivate()
    assert masked.is_symlink()
    masked.unlink()
    assert_everyday_machine(tool, ready)


DAMAGE = {
    "empty": "",
    "cut off": '{"session": "6653',
    "not an object": "[]",
    "null": "null",
    "nothing in it": "{}",
    "another shape": json.dumps(
        {
            "session": SESSION,
            "activated_at": "yesterday",
            "expires_at": "today",
            "default_target": 5,
            "units": None,
        }
    ),
}


@pytest.mark.parametrize("damage", [None, *DAMAGE.values()], ids=["gone", *DAMAGE])
def test_without_a_state_file_the_record_of_this_start_is_enough(tool, ready, config, damage):
    masked = mask(ready)
    start_exam_mode(tool, config, ready)
    if damage is None:
        tool.STATE.unlink()
    else:
        tool.STATE.write_text(damage)

    tool.deactivate()

    assert masked.is_symlink()
    masked.unlink()
    # But for the default target and the services, which only it knew.
    assert not tool.DEFAULT_TARGET.is_symlink()
    assert ready.active == {"graphical.target"}
    tool.DEFAULT_TARGET.symlink_to("/lib/systemd/system/graphical.target")
    ready.active.add("ssh.service")
    assert_everyday_machine(tool, ready)
    # And from now on there is nothing to end.
    own = administrators_own(tool, ready)
    tool.deactivate()
    assert own()


def test_a_damaged_state_file_alone_moves_nobody_to_another_target(tool, ready):
    tool.write_file(tool.STATE, "{")
    ready.active = {"multi-user.target", "theirs.service"}
    own = administrators_own(tool, ready)
    tool.deactivate()
    assert ready.active == {"multi-user.target", "theirs.service"}
    assert own()
    assert not tool.STATE.exists()


@pytest.mark.parametrize("sign", ["everything", "units", "default target", "firewall"])
def test_without_any_record_the_machine_still_gets_out(tool, active, capsys, sign):
    """Whatever single sign is left that exam mode is on. A mask does not
    tell whose it is: it stays, and that is said."""
    tool.STATE.unlink()
    real_rmtree(tool.RUN)
    if sign != "everything":
        if sign != "units":
            active.systemctl("isolate", "graphical.target")
        if sign != "default target":
            tool.point_default_target("/lib/systemd/system/graphical.target")
        if sign != "firewall":
            active.firewall = False

    tool.deactivate()

    assert not active.active & active.EXAM
    assert "graphical.target" in active.active
    assert not active.kiosk_processes
    assert not active.firewall
    assert not tool.starts_in_exam_mode()
    assert not tool.UDEV_RULES.exists()
    assert {path.name for path in active.masks.iterdir()} == set(tool.MASKED)
    said = capsys.readouterr().out
    assert "A restart undoes" in said
    assert "masked units (autovt@.service, ctrl-alt-del.target)" in said
    assert tool.find_condition()[0] == "ended"


def test_without_any_record_a_table_of_another_is_left_alone(tool, active, capsys):
    tool.STATE.unlink()
    real_rmtree(tool.RUN)
    own = administrators_own(tool, active)
    tool.deactivate()
    assert not active.active & active.EXAM
    assert own()
    said = capsys.readouterr().out
    assert "kept, because exam mode did not load it: table inet linuxlab_exam" in said
    assert "kept, because exam mode did not write it: " in said


def test_the_record_of_an_earlier_start_is_not_used(tool, active, config):
    """/run was emptied by a power cut; what is masked now was masked
    while the machine started."""
    switch_off_and_on(tool, active)
    masks = [mask(active, unit) for unit in tool.MASKED]
    tool.deactivate()
    assert all(path.is_symlink() for path in masks)
    assert not any("unmask" in line for line in active.commands)
    real_rmtree(active.masks)
    assert_everyday_machine(tool, active)


def test_every_start_of_the_machine_has_a_record_of_its_own(tool, active, config):
    """In the state file too: here the one under /run is lost after the
    machine went back into the exam by itself."""
    switch_off_and_on(tool, active)
    masked = mask(active)
    tool.SYSRQ.write_text("438")
    tool.run_for_a_unit("apply", types.SimpleNamespace())
    real_rmtree(tool.RUN)
    tool.deactivate()
    assert masked.is_symlink()
    masked.unlink()
    assert tool.SYSRQ.read_text() == "438"
    tool.SYSRQ.write_text("176")
    assert_everyday_machine(tool, active)


def test_a_kernel_that_does_not_name_its_start_has_no_copy_of_the_record(tool, ready, config):
    tool.BOOT_ID.unlink()
    start_exam_mode(tool, config, ready)
    assert tool.copy_in(tool.load_state()) is None
    tool.deactivate()
    assert_everyday_machine(tool, ready)


def no_space(state):
    raise OSError(28, "No space left on device")


def test_a_full_disk_neither_locks_the_machine_nor_forgets_what_is_undone(
    tool, active, monkeypatch, capsys
):
    monkeypatch.setattr(tool, "save_state", no_space)
    active.answers["systemctl isolate --no-block graphical"] = (1, "refused")
    with pytest.raises(tool.ExamModeError, match="refused"):
        tool.deactivate()
    assert "No space left" in capsys.readouterr().out
    own = administrators_own(tool, active)
    tool.SYSRQ.write_text("0")
    active.answers.clear()

    # Not even removed: the state file still says that every rule holds,
    # and the record that knows better must not go without it.
    with monkeypatch.context() as broken:
        real = tool.remove
        broken.setattr(tool, "remove", lambda path: (no_space if path == tool.STATE else real)(path))
        for _ in range(2):
            with pytest.raises(tool.ExamModeError, match="No space left"):
                tool.deactivate()
            assert own()

    tool.deactivate()
    assert own()
    assert tool.SYSRQ.read_text() == "0"
    assert not tool.STATE.exists()
    assert not tool.RUN.exists()


def fail_writes(tool, monkeypatch, names, error=None, at=0):
    """From the write number `at` on, these records cannot be written; or,
    with an error of its own, only that one write ends in it. Returns the
    writes that were tried."""
    real, paths, tried = tool.write_file, [getattr(tool, name) for name in names], []

    def write_file(path, *args, **kwargs):
        if path in paths:
            tried.append(path)
            if error is None and len(tried) > at:
                raise OSError(28, "No space left on device")
            if error is not None and len(tried) == at + 1:
                raise error
        return real(path, *args, **kwargs)

    monkeypatch.setattr(tool, "write_file", write_file)
    return tried


RECORDS = {"run": ["SAVED"], "state file": ["STATE"], "both": ["SAVED", "STATE"]}


@pytest.mark.parametrize("stage", ["the normal target", "remote access"])
@pytest.mark.parametrize("names", RECORDS.values(), ids=RECORDS)
def test_a_record_that_could_not_be_written_makes_nothing_undone_twice(
    tool, active, monkeypatch, names, stage
):
    """The rules are lifted, a later stage fails, and one of the records
    still says that everything is held."""
    active.answers[STAGES[stage]] = (1, "Transport endpoint is not connected")
    with monkeypatch.context() as full:
        fail_writes(tool, full, names)
        with pytest.raises(tool.ExamModeError, match="Transport endpoint"):
            tool.deactivate()
        own = administrators_own(tool, active)
        tool.SYSRQ.write_text("1")
        active.host.write_text("2")
        with pytest.raises(tool.ExamModeError, match="Transport endpoint"):
            tool.deactivate()
        assert own()
        assert tool.SYSRQ.read_text() == "1"
        assert active.host.read_text() == "2"

    active.answers.clear()
    for _ in range(2):
        tool.deactivate()
        assert own()
        assert tool.SYSRQ.read_text() == "1"
        assert active.host.read_text() == "2"
        assert not tool.STATE.exists()
        assert not tool.RUN.exists()


@pytest.mark.parametrize("name", ["SAVED", "STATE"])
def test_what_the_administrator_locks_afterwards_stays_locked(tool, active, monkeypatch, name):
    """With the values of exam mode itself, so that only the record that
    could be written tells whose they are."""
    active.answers["systemctl start"] = (1, "failed")
    with monkeypatch.context() as full:
        fail_writes(tool, full, [name])
        with pytest.raises(tool.ExamModeError, match="ssh.service"):
            tool.deactivate()
    locked = [tool.SYSRQ, active.host, active.stick / "authorized"]
    for switch in locked:
        assert switch.read_text() != "0"
        switch.write_text("0")
    active.answers.clear()
    for _ in range(2):
        tool.deactivate()
        assert [switch.read_text() for switch in locked] == ["0"] * 3


def test_what_is_changed_before_the_rules_come_back_is_what_was_before(
    tool, active, config, monkeypatch
):
    """The state file could not be written, so the timer goes on with the
    exam; what it says of the machine is from before the first time."""
    active.answers["systemctl isolate --no-block graphical"] = (1, "refused")
    with monkeypatch.context() as full:
        fail_writes(tool, full, RECORDS["state file"])
        with pytest.raises(tool.ExamModeError, match="refused"):
            tool.deactivate()
        tool.SYSRQ.write_text("1")
        active.screen.write_text("connected")
        active.other_screen.write_text("disconnected")
        tool.apply(config, tool.load_state())
        assert tool.SYSRQ.read_text() == "0"
    active.answers.clear()
    tool.deactivate()
    assert tool.SYSRQ.read_text() == "1"
    tool.SYSRQ.write_text("176")
    assert_everyday_machine(tool, active)


def administrators_where_free(tool, machine):
    """The administrator sets what exam mode does not hold any more."""
    new = []
    if not machine.masks.exists() or not list(machine.masks.iterdir()):
        new.append(mask(machine).is_symlink)
    if tool.SYSRQ.read_text() != "0":
        tool.SYSRQ.write_text("1")
        new.append(lambda: tool.SYSRQ.read_text() == "1")
    return new


def back_to_everyday(tool, machine, new):
    """Theirs is still there; and but for that all is as it was."""
    assert all(is_there() for is_there in new)
    if new:
        real_rmtree(machine.masks, ignore_errors=True)
        tool.SYSRQ.write_text("176")
    assert_everyday_machine(tool, machine)


@pytest.mark.parametrize("names", RECORDS.values(), ids=RECORDS)
def test_wherever_the_records_begin_to_differ_nothing_is_undone_twice(
    tool, ready, config, monkeypatch, names
):
    """Full from any single write on, one after the other."""
    at, finished = 0, False
    while not finished:
        start_exam_mode(tool, config, ready)
        ready.answers["systemctl start"] = (1, "failed")
        with monkeypatch.context() as full:
            tried = fail_writes(tool, full, names, at=at)
            with pytest.raises(tool.ExamModeError, match="ssh.service"):
                tool.deactivate()
            finished = len(tried) <= at
        new = administrators_where_free(tool, ready)
        assert len(new) == 2
        del ready.answers["systemctl start"]
        tool.deactivate()
        back_to_everyday(tool, ready, new)
        at += 1
    assert at > 5


def test_a_way_back_killed_at_any_write_undoes_nothing_twice(tool, ready, config, monkeypatch):
    """Something was undone and no record says so yet."""
    at, finished, interrupted = 0, False, 0
    while not finished:
        start_exam_mode(tool, config, ready)
        with monkeypatch.context() as broken:
            fail_writes(tool, broken, RECORDS["both"], Interrupted("write"), at)
            try:
                tool.deactivate()
                finished = True
            except Interrupted:
                interrupted += 1
        new = administrators_where_free(tool, ready)
        tool.deactivate()
        back_to_everyday(tool, ready, new)
        at += 1
    assert interrupted > 10


def test_rules_applied_until_any_write_are_undone(tool, ready, config, monkeypatch):
    """Killed, or no room, while exam mode begins or the timer puts the
    rules back."""
    for error in (None, Interrupted("write")):
        at, finished = 0, False
        while not finished:
            masked = mask(ready)
            ready.active |= {"graphical.target", "ssh.service"}
            ready.screen.write_text("connected")
            ready.other_screen.write_text("disconnected")
            tool.activate(config, SESSION, 2)
            with monkeypatch.context() as broken:
                tried = fail_writes(tool, broken, RECORDS["both"], error, at)
                with contextlib.suppress(OSError, Interrupted):
                    tool.apply(config, tool.load_state())
                finished = len(tried) <= at
            tool.deactivate()
            assert masked.is_symlink()
            masked.unlink()
            assert_everyday_machine(tool, ready)
            at += 1


def test_the_rules_need_no_room_when_nothing_is_new_in_the_record(
    tool, active, config, monkeypatch
):
    fail_writes(tool, monkeypatch, RECORDS["both"])
    tool.SYSRQ.write_text("1")
    tool.apply(config, tool.load_state())
    assert tool.SYSRQ.read_text() == "0"


def test_a_firewall_loaded_again_without_a_record_is_lifted(tool, active, config, monkeypatch):
    """The way back could note nothing at all and the exam screen is still
    there, so that the timer puts the rules back. The firewall comes before
    the record, and that still cannot be written."""
    active.answers["systemctl isolate --no-block graphical"] = (1, "refused")
    with monkeypatch.context() as full:
        fail_writes(tool, full, RECORDS["both"])
        with pytest.raises(tool.ExamModeError, match="refused"):
            tool.deactivate()
        with pytest.raises(tool.ExamModeError, match="held"):
            tool.verify_active(config)
    assert tool.MARK in active.firewall
    active.answers.clear()
    tool.deactivate()
    assert_everyday_machine(tool, active)


@pytest.mark.parametrize("newer", ["SAVED", "STATE"])
def test_what_one_record_lacks_is_undone(tool, active, newer):
    whole = tool.held_now(tool.load_state())
    less = {name: value for name, value in whole.items() if name not in ("masked", "usb")}
    if newer == "SAVED":
        tool.SAVED.write_text(json.dumps(less))
    else:
        tool.save_state({**tool.load_state(), "held": less})
    assert tool.held_now(tool.load_state()) == less
    # And with only one of them, that one counts.
    tool.SAVED.write_text("{")
    assert tool.held_now(tool.load_state()) == (whole if newer == "SAVED" else less)


@pytest.mark.parametrize("applied_again", [False, True])
def test_a_mask_made_anew_during_the_exam_is_the_administrators(
    tool, active, config, applied_again
):
    (active.masks / "ctrl-alt-del.target").unlink()
    masked = mask(active)
    if applied_again:
        tool.apply(config, tool.load_state())
    tool.deactivate()
    assert masked.is_symlink()
    masked.unlink()
    assert_everyday_machine(tool, active)


@pytest.mark.parametrize("room", [True, False])
def test_a_mask_that_exam_mode_made_again_is_undone(tool, active, config, monkeypatch, room):
    """It was taken away during the exam, and the timer put it back."""
    (active.masks / "ctrl-alt-del.target").unlink()
    with monkeypatch.context() as full:
        if not room:
            fail_writes(tool, full, RECORDS["both"], at=2)
        with contextlib.suppress(OSError):
            tool.apply(config, tool.load_state())
    assert (active.masks / "ctrl-alt-del.target").is_symlink()
    tool.deactivate()
    assert_everyday_machine(tool, active)


def test_a_service_that_was_started_again_is_not_started_twice(tool, ready, config):
    """Stopped by the administrator since, while another one still fails."""
    ready.active.add("cups.service")
    start_exam_mode(tool, config, ready)
    ready.answers["systemctl start ssh.service"] = (1, "failed")
    with pytest.raises(tool.ExamModeError, match="ssh.service"):
        tool.deactivate()
    assert "cups.service" in ready.active
    ready.active.discard("cups.service")
    ready.answers.clear()
    tool.deactivate()
    assert "cups.service" not in ready.active
    assert_everyday_machine(tool, ready)


def test_a_service_that_the_normal_target_brought_is_not_started(tool, ready, config):
    """Some refuse to be started by hand, also when they run."""
    ready.active.add("cups.service")
    start_exam_mode(tool, config, ready)

    def isolate(*command, **kwargs):
        result = ready.run(*command, **kwargs)
        if command[:2] == ("systemctl", "isolate"):
            ready.active.add("cups.service")
        return result

    tool.run = isolate
    ready.answers["systemctl start cups.service"] = (1, "Operation refused")
    tool.deactivate()
    assert_everyday_machine(tool, ready)


@pytest.mark.parametrize(
    "held", [{"masked": ["autovt@.service"]}, {"usb": {"hosts": 7}}, {"sysrq": 176}, []]
)
def test_a_record_of_another_shape_is_none(tool, held):
    assert not tool.is_a_record(held)


def test_a_usb_device_that_is_unplugged_meanwhile_is_no_failure(tool, active, monkeypatch):
    there = tool.usb_devices
    monkeypatch.setattr(tool, "usb_devices", lambda: [*there(), tool.USB / "1-9"])
    tool.deactivate()
    assert_everyday_machine(tool, active)


@pytest.mark.parametrize("copy", [True, False])
def test_a_record_that_cannot_be_read_just_now_is_kept(tool, active, monkeypatch, copy):
    """Damaged it is of no use; but this one may be read the next time.
    Until then the copy tells, if there is one."""
    if not copy:
        tool.STATE.unlink()
    with monkeypatch.context() as broken:
        real = Path.read_text

        def refused(path, *args, **kwargs):
            if path == tool.SAVED:
                raise OSError(5, "Input/output error")
            return real(path, *args, **kwargs)

        broken.setattr(Path, "read_text", refused)
        with pytest.raises(tool.ExamModeError, match="Input/output error"):
            tool.deactivate()
    assert len(list(active.masks.iterdir())) == (0 if copy else 2)
    tool.deactivate()
    assert not list(active.masks.iterdir())
    assert active.host.read_text() == "1"


def test_the_rule_file_is_known_by_the_record_when_the_profile_lost_its_own(tool, active):
    real_rmtree(tool.VAR)
    tool.deactivate()
    assert not tool.UDEV_RULES.exists()
    assert not list(active.masks.iterdir())
    assert not active.firewall
    assert not active.active & active.EXAM


def test_a_damaged_copy_of_the_record_does_not_spoil_the_state_file(tool, active):
    tool.save_state({**tool.load_state(), "held": {"usb": {"hosts": 7}}})
    tool.SAVED.unlink()
    tool.deactivate()
    # What the rest of it says is still used.
    assert active_default(tool) == "/lib/systemd/system/graphical.target"
    assert "ssh.service" in active.active
    assert not active.firewall
    assert not active.active & active.EXAM


@pytest.mark.parametrize(
    "names, command",
    [
        (["SAVED"], "systemctl isolate --no-block graphical.target"),
        (["STATE"], "systemctl isolate --no-block graphical.target"),
        (["SAVED"], "systemctl start ssh.service"),
        (["STATE"], "systemctl start ssh.service"),
        (["SAVED", "STATE"], "systemctl start ssh.service"),
    ],
)
def test_no_check_locks_a_machine_again_that_is_on_its_way_back(
    tool, active, config, monkeypatch, capsys, names, command
):
    """One may have been waiting while `deactivate` ran."""
    active.answers[command] = (1, "Transport endpoint is not connected")
    with monkeypatch.context() as full:
        fail_writes(tool, full, names)
        with pytest.raises(tool.ExamModeError, match="Transport endpoint"):
            tool.deactivate()
        own = administrators_own(tool, active)
        tool.SYSRQ.write_text("1")
        with pytest.raises(tool.ExamModeError, match="Transport endpoint"):
            tool.verify_active(config)
        with pytest.raises(tool.ExamModeError, match="the time of exam mode is over"):
            tool.run_for_a_unit("apply", None)
        assert tool.print_status() == 1
        assert "did not end completely" in capsys.readouterr().out
        with pytest.raises(tool.ExamModeError, match="did not end completely"):
            tool.activate(config, SESSION, 2)
        assert own()
        assert tool.SYSRQ.read_text() == "1"
    # Written down as soon as there is room.
    with pytest.raises(tool.ExamModeError, match="Transport endpoint"):
        tool.verify_active(config)
    assert tool.load_state()["ending"]
    active.answers.clear()
    tool.verify_active(config)
    assert own()
    assert tool.SYSRQ.read_text() == "1"
    assert not tool.STATE.exists()


def test_the_record_of_a_running_exam_is_whole(tool, active):
    assert json.loads(tool.SAVED.read_text()).keys() == tool.HELD
    assert not tool.is_ending(tool.load_state())


@pytest.mark.parametrize("lost", [True, False])
def test_an_exam_goes_on_without_a_record_under_run(tool, active, config, lost):
    if lost:
        real_rmtree(tool.RUN)
    else:
        tool.SAVED.write_text("{")
    tool.verify_active(config)
    assert tool.KIOSK_UNIT in active.active
    assert tool.find_condition()[0] == "on"


@pytest.mark.parametrize("command", ["nft -f", "systemctl unmask"])
def test_the_timer_goes_on_with_a_way_back_that_the_state_file_does_not_know_of(
    tool, active, config, command
):
    state = tool.load_state()
    active.answers[command] = (1, "busy")
    with pytest.raises(tool.ExamModeError, match="busy"):
        tool.deactivate()
    del active.answers[command]
    tool.save_state(state)
    tool.verify_active(config)
    assert_everyday_machine(tool, active)


def test_rules_that_were_applied_half_way_are_undone(tool, ready, config):
    """Killed at any command, one after the other, with every record and
    without the one of this start."""
    at, finished = 0, False
    while not finished:
        for harm in (lambda tool: None, lambda tool: real_rmtree(tool.RUN, ignore_errors=True)):
            ready.active = {"graphical.target", "ssh.service"}
            ready.screen.write_text("connected")
            ready.other_screen.write_text("disconnected")
            masked = mask(ready)
            tool.activate(config, SESSION, 2)
            ready.commands.clear()
            ready.interrupt_at = at
            try:
                tool.apply(config, tool.load_state())
                finished = True
            except Interrupted:
                pass
            ready.interrupt_at = None
            harm(tool)
            tool.deactivate()
            assert masked.is_symlink()
            masked.unlink()
            assert_everyday_machine(tool, ready)
        at += 1
    assert at > 5


def test_a_machine_that_cannot_be_looked_at_is_off_the_network_all_the_same(tool, ready, config):
    tool.activate(config, SESSION, 2)
    tool.SYSRQ.unlink()
    with pytest.raises(OSError, match="sysrq"):
        tool.apply(config, tool.load_state())
    assert tool.MARK in ready.firewall
    assert not list(ready.masks.glob("*"))


def test_status_and_deactivate_say_where_the_machine_stands(tool, ready, config, capsys):
    def status():
        capsys.readouterr()
        code = tool.print_status()
        return code, tool.find_condition()[0], capsys.readouterr().out

    code, condition, said = status()
    assert (code, condition) == (0, "never on")
    assert "exam mode is off (it has never been on)" in said

    start_exam_mode(tool, config, ready)
    code, condition, said = status()
    assert condition == "on"
    assert SESSION in said

    whole = tool.STATE.read_text()
    tool.STATE.write_text("{")
    code, condition, said = status()
    assert (code, condition) == (1, "damaged")
    assert "the record of exam mode is damaged: run 'deactivate'" in said

    tool.STATE.unlink()
    code, condition, said = status()
    assert (code, condition) == (1, "lost")
    assert "the record of exam mode is lost: run 'deactivate'" in said

    tool.STATE.write_text(whole)
    ready.answers["nft -f"] = (1, "busy")
    with pytest.raises(tool.ExamModeError):
        tool.deactivate()
    code, condition, said = status()
    assert (code, condition) == (1, "ending")
    assert "did not end completely" in said

    ready.answers.clear()
    tool.deactivate()
    code, condition, said = status()
    assert (code, condition) == (0, "ended")
    assert "exam mode is off (the last one ended completely)" in said


@pytest.mark.parametrize("command", ["systemctl is-active", "nft list"])
def test_a_machine_that_does_not_answer_is_not_called_normal(tool, ready, command):
    ready.answers[command] = (1, "Operation not permitted")
    with pytest.raises(tool.ExamModeError, match="not permitted"):
        tool.deactivate()


def test_what_is_left_of_an_exam_keeps_the_profile_installed(tool, machine, setup):
    """The program is what takes it away."""
    setup.install()
    tool.RUN.mkdir()
    for change in (tool.uninstall, setup.install):
        with pytest.raises(tool.ExamModeError, match="deactivate"):
            change()
    tool.deactivate()
    tool.uninstall()


# --- a kiosk that does not stop -------------------------------------------------------------


def test_a_kiosk_that_cannot_be_stopped_keeps_the_rules_and_loses_its_credential(tool, active):
    (tool.KIOSK_RUN / "pki").mkdir(parents=True)
    active.answers["systemctl stop linuxlab-exam-kiosk.service"] = (1, "Failed to stop")

    with pytest.raises(tool.ExamModeError, match="Failed to stop"):
        tool.deactivate()

    assert not (tool.KIOSK_RUN / "pki").exists()
    # An open browser on an open machine would be worse than a closed one.
    assert active.firewall
    assert active.host.read_text() == "0"
    assert tool.load_state()["session"] == SESSION
    # But a restart gets out of it.
    assert active_default(tool) == "/lib/systemd/system/graphical.target"

    active.answers.clear()
    tool.deactivate()
    assert_everyday_machine(tool, active)


def test_a_stop_that_only_says_it_worked_is_not_believed(tool, active):
    active.answers["systemctl stop linuxlab-exam-kiosk.service"] = (0, "")
    with pytest.raises(tool.ExamModeError, match="kiosk"):
        tool.deactivate()
    assert active.firewall
    assert tool.STATE.exists()


def test_what_the_kiosk_leaves_running_is_ended_before_the_rules_are_lifted(tool, active):
    active.outlives = active.stubborn = True
    with pytest.raises(tool.ExamModeError, match="process"):
        tool.deactivate()
    assert active.firewall
    assert tool.STATE.exists()

    active.stubborn = False
    active.active.add(tool.KIOSK_UNIT)
    active.commands.clear()
    tool.deactivate()
    assert_everyday_machine(tool, active)
    ended = active.commands.index("pkill -KILL -u linuxlab-kiosk")
    lifted = next(n for n, line in enumerate(active.commands) if line.startswith("nft -f"))
    assert ended < lifted


def test_a_credential_that_cannot_be_taken_away_is_not_passed_over(tool, active, monkeypatch):
    (tool.KIOSK_RUN / "pki").mkdir(parents=True)
    (tool.KIOSK_RUN / "pki" / "key4.db").write_text("key")
    with monkeypatch.context() as broken:
        broken.setattr(tool.shutil, "rmtree", refuse_tree("key4.db"))
        with pytest.raises(tool.ExamModeError, match="not permitted"):
            tool.deactivate()
    assert active.firewall
    tool.deactivate()
    assert_everyday_machine(tool, active)


def test_a_held_kiosk_that_does_not_stop_is_reported(tool, active, config, key):
    active.answers["nft list"] = (1, "")
    active.answers["systemctl stop linuxlab-exam-kiosk.service"] = (1, "Failed to stop")
    with pytest.raises(tool.ExamModeError, match="Failed to stop"):
        tool.verify_active(config)


def test_a_service_manager_that_does_not_answer_is_not_a_service_that_is_off(tool, active):
    active.answers["systemctl is-active"] = (1, "Failed to connect to bus")
    with pytest.raises(tool.ExamModeError, match="connect to bus"):
        tool.remote_problem()
    active.answers.clear()
    active.answers["loginctl list-sessions"] = (1, "Failed to connect to bus")
    with pytest.raises(tool.ExamModeError, match="connect to bus"):
        tool.remote_problem()


def test_an_activation_and_its_undoing_that_both_fail_are_both_reported(tool, ready, config):
    ready.answers["systemctl isolate --no-block linuxlab-exam.target"] = (1, "no such unit")
    ready.answers["udevadm"] = (1, "udev is broken")
    with pytest.raises(tool.ExamModeError) as failure:
        tool.activate(config, SESSION, 2)
    assert "no such unit" in str(failure.value)
    assert "udev is broken" in str(failure.value)
    ready.answers.clear()
    tool.deactivate()
    assert tool.load_state() is None


# --- the exit code --------------------------------------------------------------------------


def test_the_exit_code_is_kept_as_a_salted_hash(tool):
    stored = tool.hash_exit_code("phong-may-2026")
    assert "phong-may" not in json.dumps(stored)
    assert tool.exit_code_matches("phong-may-2026", stored)
    assert not tool.exit_code_matches("phong-may-2027", stored)
    assert stored != tool.hash_exit_code("phong-may-2026")
    with pytest.raises(tool.ExamModeError):
        tool.check_exit_code("123456789")


# --- installing and removing ----------------------------------------------------------------


def _snapshot(root):
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink() and path.name != "exit-code.json"
    }


def test_installing_twice_is_installing_once_and_uninstalling_leaves_nothing(
    tool, machine, tmp_path
):
    root = tmp_path / "root"
    policies = root / "etc/opt/chrome/policies/managed"
    policies.mkdir(parents=True)
    (tmp_path / "conf").write_text(f"{CONFIG}browser_policy_dir = {policies}\n")
    tool.write_file(root / "etc/pam.d/other", "kept")
    before = _snapshot(root)
    certificate = tmp_path / "root.crt"
    certificate.write_bytes(_certificate("x", ec.generate_private_key(ec.SECP256R1())))
    machine.answers["systemctl is-enabled NetworkManager.service"] = (0, "enabled\n")

    tool.install(tmp_path / "conf", certificate, "phong-may-2026")
    once = _snapshot(root)
    tool.install(tmp_path / "conf", certificate, None)

    assert _snapshot(root) == once
    assert tool.EXIT_HASH.stat().st_mode & 0o777 == 0o600
    assert "Wants=NetworkManager.service" in tool.NETWORK_DROP_IN.read_text()
    # Nothing starts by itself afterwards.
    assert not any(re.search(r"enable |start|isolate", line) for line in machine.commands)

    tool.uninstall()
    assert _snapshot(root) == before


@pytest.fixture
def setup(tool, machine, tmp_path):
    """What `install` is given, and the machine before it."""
    root = tmp_path / "root"
    policies = root / "etc/opt/chrome/policies/managed"
    (tmp_path / "conf").write_text(f"{CONFIG}browser_policy_dir = {policies}\n")
    certificate = tmp_path / "root.crt"
    certificate.write_bytes(_certificate("x", ec.generate_private_key(ec.SECP256R1())))

    def install():
        tool.install(tmp_path / "conf", certificate, "phong-may-2026")

    return types.SimpleNamespace(root=root, install=install)


def _everything(root):
    """Files with their content and mode, links and directories."""
    found = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            found[path] = path.readlink()
        elif path.is_file():
            found[path] = (path.stat().st_mode, path.read_bytes())
        else:
            found[path] = path.stat().st_mode
    return found


def _administrators_files(tool):
    """Things of the administrator beside the profile's, with names as
    close to it as can be."""
    for path in (
        tool.UNITS / "linuxlab-exam-room-monitor.service",
        tool.UNITS / "linuxlab-exam-kiosk.service.d" / "override.conf",
        tool.UNITS / "linuxlab-exam.target.d" / "override.conf",
        tool.ETC / "notes.txt",
        tool.ETC / "credential" / "other.key",
        tool.VAR / "inventory.csv",
        tool.XKB / "symbols" / "linuxlab-exam-room",
        tool.PAM.with_name("linuxlab-exam-kiosk2"),
    ):
        tool.write_file(path, f"the administrator's {path.name}", 0o640)
    (tool.UNITS / "linuxlab-exam-seat.service").symlink_to("/dev/null")
    (tool.XKB / "empty").mkdir()


def test_uninstalling_leaves_what_the_administrator_had_before(tool, machine, setup):
    _administrators_files(tool)
    before = _everything(setup.root)

    setup.install()
    tool.uninstall()

    assert _everything(setup.root) == before
    assert machine.users == set()


def test_uninstalling_leaves_what_the_administrator_added_afterwards(tool, machine, setup):
    def files():
        return {path: kept for path, kept in _everything(setup.root).items() if not path.is_dir()}

    before = files()
    setup.install()
    installed = files()
    _administrators_files(tool)
    added = {path: kept for path, kept in files().items() if path not in installed}
    assert len(added) == 9

    tool.uninstall()

    assert files() == {**before, **added}


def test_a_changed_file_of_the_profile_is_the_administrators_now(tool, machine, setup, capsys):
    setup.install()
    changed = tool.UNITS / "linuxlab-exam-keys.service"
    changed.write_text("rewritten by hand")

    with pytest.raises(tool.ExamModeError, match="linuxlab-exam-keys.service"):
        setup.install()
    assert changed.read_text() == "rewritten by hand"

    tool.uninstall()
    assert changed.read_text() == "rewritten by hand"
    assert str(changed) in capsys.readouterr().out
    assert not (tool.UNITS / "linuxlab-exam.target").exists()


CONFLICTS = {
    "a unit": lambda tool: tool.UNITS / "linuxlab-exam.target",
    "a masked unit": lambda tool: tool.UNITS / "linuxlab-exam-guard.service",
    "a dangling link": lambda tool: tool.UNITS / "linuxlab-exam-keys.service",
    "the program": lambda tool: tool.PROGRAM,
    "a drop-in": lambda tool: tool.DROP_IN,
    "a login stack": lambda tool: tool.PAM,
    "a keyboard map": lambda tool: tool.XKB / "symbols/linuxlab-exam",
    "a configuration": lambda tool: tool.CONFIG,
    "a key": lambda tool: tool.KEY,
    "a home": lambda tool: tool.KIOSK_HOME / "file",
}


@pytest.mark.parametrize("name", CONFLICTS)
def test_installing_over_something_that_is_not_the_profiles_changes_nothing(
    tool, machine, setup, name
):
    path = CONFLICTS[name](tool)
    if name in ("a masked unit", "a dangling link"):
        path.symlink_to("/dev/null" if name == "a masked unit" else "/nowhere")
    else:
        tool.write_file(path, "the administrator's")
    before = _everything(setup.root)

    with pytest.raises(tool.ExamModeError, match="nothing was changed") as refusal:
        setup.install()

    assert str(tool.KIOSK_HOME if name == "a home" else path) in str(refusal.value)
    assert _everything(setup.root) == before
    assert machine.users == set()


def test_an_account_of_that_name_is_neither_used_nor_removed(tool, machine, setup):
    machine.users.add("linuxlab-kiosk")
    before = _everything(setup.root)
    with pytest.raises(tool.ExamModeError, match="linuxlab-kiosk"):
        setup.install()
    with pytest.raises(tool.ExamModeError, match="not installed"):
        tool.install_certificate(setup.root)
    tool.uninstall()
    assert _everything(setup.root) == before
    assert machine.users == {"linuxlab-kiosk"}


def test_an_installation_without_a_record_is_named_and_left_alone(
    tool, machine, setup, capsys
):
    setup.install()
    tool.MANIFEST.unlink()
    before = _everything(setup.root)
    tool.uninstall()
    said = capsys.readouterr().out
    for path in (*tool.installed_files(), tool.DROP_IN, tool.CONFIG, tool.KIOSK_HOME):
        assert str(path) in said or path == tool.VAR / "udev.rules"
    assert _everything(setup.root) == before


def test_an_exit_code_that_is_too_short_changes_nothing(tool, machine, setup, tmp_path):
    before = _everything(setup.root)
    with pytest.raises(tool.ExamModeError, match="exit code"):
        tool.install(tmp_path / "conf", tmp_path / "root.crt", "short")
    assert _everything(setup.root) == before


def test_uninstalling_again_and_again_is_uninstalling_once(tool, machine, setup):
    before = _everything(setup.root)
    setup.install()
    for _ in range(3):
        tool.uninstall()
        assert _everything(setup.root) == before


@pytest.mark.parametrize("command", ["userdel", "systemctl daemon-reload"])
def test_an_uninstall_that_fails_can_be_run_again(tool, machine, setup, command):
    before = _everything(setup.root)
    setup.install()
    machine.answers[command] = (8, "user is currently used by process 1")
    with pytest.raises(tool.ExamModeError, match="currently used"):
        tool.uninstall()
    assert tool.PROGRAM.exists()  # It is needed for the next try.

    machine.answers.clear()
    tool.uninstall()
    assert _everything(setup.root) == before
    assert machine.users == set()


def test_an_interrupted_install_or_uninstall_can_be_finished_either_way(tool, machine, setup):
    before = _everything(setup.root)
    commands = ("useradd", "systemctl daemon-reload", "userdel")
    for change in (setup.install, tool.uninstall):
        for at in range(8):
            machine.interrupt_at = len(machine.commands) + at
            try:
                change()
            except Interrupted as stopped:
                assert str(stopped).startswith((*commands, "systemctl", "openssl"))
            machine.interrupt_at = None
            setup.install()
            tool.uninstall()
            assert _everything(setup.root) == before
            assert machine.users == set()


def test_an_interrupted_update_can_be_finished(tool, machine, setup, tmp_path, monkeypatch):
    before = _everything(setup.root)
    setup.install()
    conf = tmp_path / "conf"
    conf.write_text(conf.read_text().replace("policies/managed", "policies/other"))
    write_file = tool.write_file

    def interrupted(path, *args, **kwargs):
        if path == tool.DROP_IN:
            raise Interrupted
        write_file(path, *args, **kwargs)

    with monkeypatch.context() as broken:
        broken.setattr(tool, "write_file", interrupted)
        with pytest.raises(Interrupted):
            setup.install()
    # Still the earlier content, and still the profile's own.
    setup.install()
    assert "policies/other" in tool.DROP_IN.read_text()
    tool.uninstall()
    assert _everything(setup.root) == before


def test_a_machine_whose_exam_mode_is_not_recorded_is_not_uninstalled(tool, machine, setup):
    """Without the units a default target that names one of them would not
    start at all."""
    setup.install()
    tool.DEFAULT_TARGET.symlink_to(tool.UNITS / tool.TARGET)
    with pytest.raises(tool.ExamModeError, match="deactivate"):
        tool.uninstall()
    tool.deactivate()
    tool.uninstall()
    assert not tool.DEFAULT_TARGET.is_symlink()


def test_the_precheck_refuses_what_exam_mode_would_overwrite(tool, machine, config, monkeypatch):
    monkeypatch.setattr(tool, "node_problem", lambda config, session: "")
    assert "already" not in "\n".join(tool.precheck(config, SESSION))
    machine.firewall = OTHER_TABLE
    tool.DEFAULT_TARGET.write_text("not a link")
    problems = "\n".join(tool.precheck(config, SESSION))
    assert "table inet linuxlab_exam" in problems
    assert str(tool.DEFAULT_TARGET) in problems


def test_a_terminal_masked_by_the_administrator_stays_masked(tool, ready, config):
    tool.RUNTIME_MASKS.mkdir(parents=True, exist_ok=True)
    (tool.RUNTIME_MASKS / "ctrl-alt-del.target").symlink_to("/dev/null")
    tool.activate(config, SESSION, 2)
    tool.apply(config, tool.load_state())
    tool.deactivate()
    assert "systemctl unmask --runtime autovt@.service" in ready.commands


def test_a_workstation_in_exam_mode_is_neither_reinstalled_nor_uninstalled(tool, active, tmp_path):
    for change in (
        tool.uninstall,
        lambda: tool.install(tmp_path, tmp_path, None),
        lambda: tool.install_certificate(tmp_path),
    ):
        with pytest.raises(tool.ExamModeError, match="deactivate"):
            change()


# --- the files beside the tool --------------------------------------------------------------


def _unit(name):
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    text = (PROFILE / "systemd" / name).read_text()
    # systemd allows a key more than once: only sections with single keys
    # are read this way.
    parser.read_string(text)
    return text, parser


def test_every_file_of_the_profile_is_installed(tool):
    installed = {source for source, _ in tool.installed_files().values()}
    present = {path for path in PROFILE.rglob("*") if path.is_file() and path.suffix != ".pyc"}
    assert present - installed == {PROFILE / "exam-mode.conf.example"}


def test_the_target_stops_every_remote_access_service_the_tool_knows(tool):
    text, _ = _unit("linuxlab-exam.target")
    conflicts = " ".join(re.findall(r"^Conflicts=(.*)$", text, re.MULTILINE)).split()
    assert set(tool.REMOTE_UNITS) <= set(conflicts)
    assert "display-manager.service" in conflicts
    assert "AllowIsolate=yes" in text
    # If the rules cannot be applied, the way out is still there.
    assert "Requires=linuxlab-exam-guard" not in text


def test_the_kiosk_runs_unprivileged_and_only_behind_the_rules(tool):
    text, unit = _unit("linuxlab-exam-kiosk.service")
    assert unit["Service"]["User"] == tool.KIOSK_USER
    assert unit["Service"]["NoNewPrivileges"] == "yes"
    assert unit["Service"]["Restart"] == "always"
    assert unit["Service"]["ExecStartPre"] == f"+{tool.PROGRAM} prepare"
    assert "Requires=linuxlab-exam-guard.service" in text
    assert "XKB_DEFAULT_RULES=linuxlab-exam" in text


def test_nothing_of_the_profile_is_enabled_by_installing_it():
    for path in (PROFILE / "systemd").iterdir():
        assert "[Install]" not in path.read_text(), path.name


def test_the_keyboard_of_the_kiosk_has_no_keys_for_browser_shortcuts():
    symbols = (PROFILE / "xkb/symbols/linuxlab-exam").read_text()
    # Control_L, Super_L and Menu are what a client would act on.
    code = re.sub(r"//.*", "", symbols)
    for keysym in ("Control_L", "Control_R", "Alt_L", "Super_L", "Menu", "F1", "F4", "F12"):
        assert not re.search(rf"\b{keysym}\b", code), keysym
    assert not re.search(r"modifiers=\w*\+?Control", code)
    assert re.findall(r"XF86\w+", code) == ["XF86Switch_VT_8"]
