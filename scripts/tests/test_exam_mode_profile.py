"""Phase 2 backlog E19: the exam-mode profile of a workstation
(deploy/exam-mode/), as far as it can be tested without a workstation.

Every path of the tool points into a directory of the test, and every
command it would run is recorded instead of run, but for openssl. Nothing
here touches the machine the tests run on. What the profile does to a real
operating system was tried in a virtual machine:
docs/development/EXAM_MODE_PROFILE.md.
"""

import configparser
import datetime
import importlib.util
import json
import re
import subprocess
import types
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


def load():
    spec = importlib.util.spec_from_file_location(
        "linuxlab_exam_mode", PROFILE / "linuxlab_exam_mode.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Machine:
    """What the tool sees instead of a workstation: files in a directory,
    and commands that are written down. `answers` maps the beginning of a
    command line to (exit status, output)."""

    def __init__(self, root):
        self.root = root
        self.commands = []
        self.answers = {}
        self.real_run = None

    def run(self, *command, check=True, stdin=None):
        line = " ".join(str(part) for part in command)
        if command[0] == "openssl":
            return self.real_run(*command, check=check, stdin=stdin)
        self.commands.append(line if stdin is None else f"{line} << {stdin}")
        status, output = 0, ""
        if line.startswith("systemctl is-active"):
            status = 3
        for beginning, answer in self.answers.items():
            if line.startswith(beginning):
                status, output = answer
        if check and status:
            raise self.error(f"{command[0]} failed: {output}")
        return subprocess.CompletedProcess(command, status, output, "")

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
    (tmp_path / "root/run").mkdir(exist_ok=True)
    (tmp_path / "root/etc/systemd/system").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(tool.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(tool.os, "fchown", lambda *a: None)
    monkeypatch.setattr(tool.os, "chown", lambda *a: None)
    monkeypatch.setattr(
        tool.pwd, "getpwnam", lambda name: types.SimpleNamespace(pw_uid=999, pw_gid=999)
    )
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
    machine.answers["nft list"] = (0, "the table")
    machine.answers["systemctl is-enabled autovt"] = (1, "masked-runtime")
    machine.answers["systemctl is-enabled ctrl"] = (1, "masked-runtime")
    machine.answers["systemctl is-active --quiet ssh.service"] = (0, "")
    machine.answers["systemctl get-default"] = (0, "graphical.target")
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
            assert state["remote_units"] == ["ssh.service"]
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
    ready.answers.pop("systemctl is-active --quiet ssh.service")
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
    assert "systemctl start --no-block ssh.service" in active.commands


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
    active.answers["systemctl is-active --quiet xrdp.service"] = (0, "")
    assert "xrdp" in tool.remote_problem()
    del active.answers["systemctl is-active --quiet xrdp.service"]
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
