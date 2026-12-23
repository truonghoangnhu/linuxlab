#!/usr/bin/env python3
"""LinuxLab exam mode for a lab workstation (Phase 2 backlog E19; ADR-020
points 1 and 6; requirement R31).

A deployment artifact outside the Django application: it is installed on
the workstation by its administrator, uses only what the operating system
already offers -- systemd, nftables, sysfs, udev, the cage compositor and
a managed browser -- and never talks to LinuxLab except through that
browser. Nothing of LinuxLab can start, stop or command it.

    install, request, credential    once per workstation
    precheck, activate              before a session
    status                          at any time
    deactivate                      after a session, or from the exit
                                    console (Ctrl+Alt+F8)
    uninstall                       take everything away again

apply, verify, prepare, usb-event, console and hold are called by the
systemd units and udev rules beside this file.

Every change to the running system is either kept under /run, so that a
reboot forgets it, or written to the state file first, so that
deactivate can undo it. Exam mode ends by itself at a set time: a machine
is never locked for good. docs/operator/exam-mode-kiosk.md is the
operator's guide; the limits of all this are stated there.
"""

import argparse
import configparser
import contextlib
import datetime
import fcntl
import getpass
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import pwd
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import uuid
from email.utils import parsedate_to_datetime
from pathlib import Path

# --- places ---------------------------------------------------------------------------------

SOURCE = Path(__file__).resolve().parent
PROGRAM = Path("/usr/local/sbin/linuxlab-exam-mode")
ETC = Path("/etc/linuxlab-exam")
CONFIG = ETC / "exam-mode.conf"
NODE_ROOT = ETC / "node-root.crt"
EXIT_HASH = ETC / "exit-code.json"
KEY = ETC / "credential" / "workstation.key"
CERTIFICATE = ETC / "credential" / "workstation.crt"
VAR = Path("/var/lib/linuxlab-exam")
STATE = VAR / "state.json"
POLICY = VAR / "policy" / "linuxlab-exam.json"
KIOSK_USER = "linuxlab-kiosk"
KIOSK_HOME = Path("/var/lib/linuxlab-exam-kiosk")
RUN = Path("/run/linuxlab-exam")
SAVED = RUN / "saved.json"
FIREWALL_SEEN = RUN / "firewall.txt"
KIOSK_RUN = Path("/run/linuxlab-exam-kiosk")
UNITS = Path("/etc/systemd/system")
DROP_IN = UNITS / "linuxlab-exam-kiosk.service.d" / "browser.conf"
NETWORK_DROP_IN = UNITS / "linuxlab-exam.target.d" / "network.conf"
PAM = Path("/etc/pam.d/linuxlab-exam-kiosk")
XKB = Path("/etc/xkb")
XKB_FILES = ("rules/linuxlab-exam", "symbols/linuxlab-exam")
UDEV_RULES = Path("/run/udev/rules.d/70-linuxlab-exam.rules")
DEFAULT_TARGET = UNITS / "default.target"
USB = Path("/sys/bus/usb/devices")
DRM = Path("/sys/class/drm")
SYSRQ = Path("/proc/sys/kernel/sysrq")
FOREGROUND = Path("/sys/class/tty/tty0/active")
MOUNTS = Path("/proc/self/mountinfo")
LOCK = Path("/run/linuxlab-exam.lock")

TARGET = "linuxlab-exam.target"
KIOSK_UNIT = "linuxlab-exam-kiosk.service"
VERIFY_UNIT = "linuxlab-exam-verify.service"
TABLE = "linuxlab_exam"

# Started from a keyboard or by logind when nothing should be: masked
# under /run while exam mode is active.
MASKED = ("autovt@.service", "ctrl-alt-del.target")

# Services by which someone elsewhere could see or steer this machine.
# The target stops everything it does not need; these are named so that
# nothing pulls them back in, and so that they are checked by name. The
# firewall is what holds for a program nobody thought of.
REMOTE_UNITS = (
    "ssh.socket",
    "ssh.service",
    "sshd.service",
    "xrdp.service",
    "xrdp-sesman.service",
    "gnome-remote-desktop.service",
    "x11vnc.service",
    "vncserver-x11-serviced.service",
    "teamviewerd.service",
    "anydesk.service",
    "rustdesk.service",
    "nxserver.service",
    "chrome-remote-desktop.service",
    "veyon.service",
    "cockpit.socket",
    "cockpit.service",
)
NETWORK_UNITS = (
    "NetworkManager.service",
    "systemd-networkd.service",
    "networking.service",
    "wpa_supplicant.service",
    "systemd-timesyncd.service",
    "chrony.service",
)

PROGRAMS = ("cage", "chvt", "nft", "openssl", "certutil", "pk12util", "systemctl", "udevadm", "loginctl")

_HID, _HUB, _STORAGE = 0x03, 0x09, 0x08


class ExamModeError(Exception):
    """What an administrator has to put right, as text."""


def run(*command, check=True, stdin=None):
    done = subprocess.run(
        [str(part) for part in command],
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )
    if check and done.returncode:
        raise ExamModeError(f"{command[0]} failed: {(done.stderr or done.stdout).strip()[:500]}")
    return done


@contextlib.contextmanager
def only_one():
    """One change to the workstation at a time: the timer must not put the
    rules back while an administrator takes them away."""
    with LOCK.open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def write_file(path, content, mode=0o644, owner=None):
    """Whole or not at all, also across a power cut."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode() if isinstance(content, str) else content
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
            if owner is not None:
                os.fchown(handle.fileno(), *owner)
            os.fsync(handle.fileno())
        Path(temporary).replace(path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def read_json(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise ExamModeError(f"cannot read {path}: {exc}") from exc


# --- configuration --------------------------------------------------------------------------


class Config:
    """/etc/linuxlab-exam/exam-mode.conf, checked."""

    def __init__(self, text):
        parser = configparser.ConfigParser(interpolation=None)
        try:
            parser.read_string(text)
            self.node_name = parser["node"]["name"].strip().lower()
            address = parser["node"]["address"].strip()
            self.label = parser["workstation"]["label"].strip().upper()
            mode = parser["exam-mode"] if parser.has_section("exam-mode") else {}
            self.browser = Path(mode.get("browser", "/opt/google/chrome/chrome").strip())
            self.policy_dir = Path(
                mode.get("browser_policy_dir", "/etc/opt/chrome/policies/managed").strip()
            )
            self.display = mode.get("display", "auto").strip()
            self.max_hours = int(mode.get("max_hours", "8"))
            allowed = mode.get("usb_allowed", "").lower().split()
            ntp = mode.get("ntp_servers", "").split()
        except (configparser.Error, KeyError, ValueError) as exc:
            raise ExamModeError(f"the configuration cannot be read: {exc}") from exc
        if not re.fullmatch(r"(?=.{1,253}$)[a-z0-9-]+(\.[a-z0-9-]+)*", self.node_name) or (
            re.fullmatch(r"[0-9.]+", self.node_name)
        ):
            raise ExamModeError(
                "[node] name must be the DNS name of the Node's HTTPS site, not an address"
            )
        try:
            self.node_address = ipaddress.ip_address(address)
            self.ntp_servers = [ipaddress.ip_address(server) for server in ntp]
        except ValueError as exc:
            raise ExamModeError(f"not an IP address: {exc}") from exc
        if not re.fullmatch(r"[A-Z0-9-]{1,20}", self.label):
            raise ExamModeError("[workstation] label must be 1 to 20 letters, digits or hyphens")
        if any(not re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{4}", device) for device in allowed):
            raise ExamModeError("usb_allowed must be a list of vendor:product, such as 046d:c52b")
        self.usb_allowed = frozenset(allowed)
        if not 1 <= self.max_hours <= 24:
            raise ExamModeError("max_hours must be from 1 to 24")
        if not re.fullmatch(r"auto|[A-Za-z]+(-[A-Z])?-\d+", self.display):
            raise ExamModeError("display must be auto or a connector, such as HDMI-A-1")
        if not self.browser.is_absolute() or not self.policy_dir.is_absolute():
            raise ExamModeError("browser and browser_policy_dir must be absolute paths")
        if re.search(r"[\s:%]", f"{self.browser}{self.policy_dir}"):
            raise ExamModeError("browser and browser_policy_dir must be plain paths")


def load_config():
    try:
        return Config(CONFIG.read_text())
    except OSError as exc:
        raise ExamModeError(f"exam mode is not installed: cannot read {CONFIG}") from exc


# --- network --------------------------------------------------------------------------------


def firewall_rules(config):
    """The nftables table of exam mode. A table of its own with a policy
    of drop: another firewall's accept does not lift it, and taking it
    away leaves that firewall as it was.

    Out: HTTPS to the Node, DHCP, and NTP to the servers named in the
    configuration, if any. In: the answers. No DNS: the browser is given
    the Node's address. A connection that was open before counts for
    nothing."""

    def family(address):
        return "ip" if address.version == 4 else "ip6"

    outgoing = [
        'oifname "lo" accept',
        f"{family(config.node_address)} daddr {config.node_address} tcp dport 443 accept",
        "udp sport 68 udp dport 67 accept",
    ]
    incoming = [
        'iifname "lo" accept',
        (
            f"{family(config.node_address)} saddr {config.node_address} tcp sport 443 "
            "ct state established accept"
        ),
        "udp sport 67 udp dport 68 accept",
    ]
    for server in config.ntp_servers:
        outgoing.append(f"{family(server)} daddr {server} udp dport 123 accept")
        incoming.append(
            f"{family(server)} saddr {server} udp sport 123 ct state established accept"
        )
    if any(address.version == 6 for address in (config.node_address, *config.ntp_servers)):
        neighbours = (
            "icmpv6 type { nd-neighbor-solicit, nd-neighbor-advert, nd-router-solicit, "
            "nd-router-advert } accept"
        )
        outgoing.append(neighbours)
        incoming.append(neighbours)

    def chain(name, rules):
        body = "".join(f"\t\t{rule}\n" for rule in rules)
        return (
            f"\tchain {name} {{\n"
            f"\t\ttype filter hook {name} priority -10; policy drop;\n{body}\t}}\n"
        )

    # Created, removed and created again in one transaction: whatever was
    # there before, afterwards there is exactly this.
    return (
        f"table inet {TABLE} {{}}\ndelete table inet {TABLE}\ntable inet {TABLE} {{\n"
        + chain("input", incoming)
        + chain("output", outgoing)
        + chain("forward", [])
        + "}\n"
    )


def apply_firewall(config):
    run("nft", "-f", "-", stdin=firewall_rules(config))
    RUN.mkdir(mode=0o700, exist_ok=True)
    write_file(FIREWALL_SEEN, run("nft", "list", "table", "inet", TABLE).stdout, 0o600)


def firewall_problem():
    listed = run("nft", "list", "table", "inet", TABLE, check=False)
    if listed.returncode:
        return "the exam firewall is not loaded"
    try:
        intact = listed.stdout == FIREWALL_SEEN.read_text()
    except OSError:
        intact = False
    return "" if intact else "the exam firewall was changed"


# --- USB ------------------------------------------------------------------------------------


def interface_classes(descriptors):
    """The interface classes in a device's raw descriptors, as the kernel
    shows them also for a device it has not authorized."""
    classes, at = set(), 0
    while at + 2 <= len(descriptors):
        length, kind = descriptors[at], descriptors[at + 1]
        if length < 2 or at + length > len(descriptors):
            return set()  # Not what a device should say: no class is known.
        if kind == 4 and length >= 9:
            classes.add(descriptors[at + 5])
        at += length
    return classes


def usb_is_allowed(identity, descriptors, allowed):
    """Input devices and hubs, and nothing that is also something else: a
    stick that calls itself a keyboard as well stays out. A device the
    school needs besides is named in usb_allowed -- but never one that
    stores data."""
    classes = interface_classes(descriptors)
    if not classes or _STORAGE in classes:
        return False
    return classes <= {_HID, _HUB} or identity in allowed


def usb_devices():
    if not USB.is_dir():
        return []
    return sorted(
        path for path in USB.iterdir() if re.fullmatch(r"\d+-\d+(\.\d+)*", path.name)
    )


def usb_hosts():
    return sorted(USB.glob("usb*/authorized_default")) if USB.is_dir() else []


def _usb_facts(path):
    identity = ":".join((path / name).read_text().strip() for name in ("idVendor", "idProduct"))
    return identity, (path / "descriptors").read_bytes()


def judge_usb(path, config):
    """Let one device in or keep it out. Returns True when it is in."""
    try:
        allowed = usb_is_allowed(*_usb_facts(path), config.usb_allowed)
        switch = path / "authorized"
        if (switch.read_text().strip() == "1") != allowed:
            switch.write_text("1" if allowed else "0")
    except FileNotFoundError:
        return False  # Pulled out in the meantime.
    return allowed


def usb_storage_in_use():
    """USB storage with something mounted from it, or built on it. Cutting
    it off would cost somebody data; a card reader without a card is cut
    off without asking."""
    mounted = {line.split()[2] for line in MOUNTS.read_text().splitlines()}
    found = []
    for path in usb_devices():
        with contextlib.suppress(FileNotFoundError):
            identity, descriptors = _usb_facts(path)
            if _STORAGE not in interface_classes(descriptors):
                continue
            for disk in path.glob("*:*/**/block/*"):
                volumes = [disk, *(part.parent for part in disk.glob("*/partition"))]
                if any(
                    (volume / "dev").read_text().strip() in mounted
                    or any((volume / "holders").iterdir())
                    for volume in volumes
                ):
                    found.append(f"{path.name} ({identity})")
    return found


def usb_problem(config):
    if any(switch.read_text().strip() != "0" for switch in usb_hosts()):
        return "a USB port lets devices in unasked"
    for path in usb_devices():
        with contextlib.suppress(FileNotFoundError):
            authorized = (path / "authorized").read_text().strip() == "1"
            if authorized and not usb_is_allowed(*_usb_facts(path), config.usb_allowed):
                return f"USB device {path.name} is in although it is not allowed"
    return ""


# --- displays -------------------------------------------------------------------------------


def connectors():
    """{name: path} of the display connectors, without the writeback
    ones, which are no display."""
    found = {}
    for path in sorted(DRM.glob("card*-*/status")) if DRM.is_dir() else []:
        name = path.parent.name.split("-", 1)[1]
        if not name.startswith("Writeback"):
            found[name] = path
    return found


def connected_displays():
    return [name for name, path in connectors().items() if path.read_text().strip() == "connected"]


def choose_display(config, remembered, connected):
    """The one connector exam mode uses."""
    for wanted in (config.display if config.display != "auto" else None, remembered):
        if wanted and wanted in connected:
            return wanted
    if config.display != "auto":
        raise ExamModeError(f"no display is connected to {config.display}")
    if len(connected) == 1:
        return connected[0]
    raise ExamModeError(
        "no display is connected"
        if not connected
        else f"more than one display is connected: {', '.join(connected)}"
    )


def apply_display(chosen):
    """Force every other connector off, connected or not: what is plugged
    in there later is not used."""
    for name, path in connectors().items():
        if name != chosen:
            path.write_text("off")


def display_problem(chosen):
    others = [name for name in connected_displays() if name != chosen]
    return f"another display is in use: {', '.join(others)}" if others else ""


# --- systemd --------------------------------------------------------------------------------


def is_active(unit):
    return run("systemctl", "is-active", "--quiet", unit, check=False).returncode == 0


def other_sessions():
    """[(id, user)] of login sessions of people, other than the kiosk's."""
    found = []
    for line in run("loginctl", "list-sessions", "--no-legend", check=False).stdout.splitlines():
        fields = line.split()
        if len(fields) >= 3 and fields[2] != KIOSK_USER:
            shown = run(
                "loginctl", "show-session", fields[0], "-p", "Class", "-p", "State", check=False
            ).stdout
            if "Class=user" in shown and "State=closing" not in shown:
                found.append((fields[0], fields[2]))
    return found


def login_prompts():
    """The units that ask for a login on a terminal. systemd keeps the
    first of them through a change of target."""
    listed = run(
        "systemctl", "list-units", "--plain", "--no-legend", "--state=active,activating",
        "*getty@*.service", "autovt@*.service", "console-getty.service",
    ).stdout  # fmt: skip
    return [line.split()[0] for line in listed.splitlines() if line.strip()]


def terminal_problem():
    """No login on another virtual terminal, no reboot from the keyboard."""
    for unit in MASKED:
        state = run("systemctl", "is-enabled", unit, check=False).stdout.strip()
        if state not in ("masked", "masked-runtime"):
            return f"{unit} is not masked"
    prompts = login_prompts()
    if prompts:
        return f"a login prompt is open: {', '.join(prompts)}"
    return "" if SYSRQ.read_text().strip() == "0" else "the SysRq keys work"


def remote_problem():
    running = [unit for unit in REMOTE_UNITS if is_active(unit)]
    if running:
        return f"a remote access service is running: {', '.join(running)}"
    people = other_sessions()
    if people:
        return f"somebody else is logged in: {', '.join(user for _, user in people)}"
    return ""


# --- the credential -------------------------------------------------------------------------


def credential_problem(config, now=None):
    if not KEY.is_file():
        return "no workstation key: run 'request'"
    if not CERTIFICATE.is_file():
        return "no workstation certificate: have the request signed on the Node, then run 'credential'"
    return certificate_problem(CERTIFICATE, config, now)


def certificate_problem(path, config, now=None):
    shown = run("openssl", "x509", "-in", path, "-noout", "-subject", "-enddate", "-pubkey", check=False)
    if shown.returncode:
        return f"{path} is not a certificate"
    if run("openssl", "pkey", "-in", KEY, "-pubout").stdout.strip() not in shown.stdout:
        return "the certificate was not made for the key of this workstation"
    subject = re.search(r"^subject=\s*CN\s*=\s*(\S+)$", shown.stdout, re.MULTILINE)
    if not subject or subject.group(1) != config.label:
        return f"the certificate is not that of workstation {config.label}"
    ends = re.search(r"^notAfter=(.+)$", shown.stdout, re.MULTILINE).group(1)
    ends = datetime.datetime.strptime(ends, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=datetime.UTC)
    if ends <= (now or datetime.datetime.now(datetime.UTC)):
        return f"the certificate ended on {ends.date().isoformat()}"
    return ""


# --- the browser ----------------------------------------------------------------------------


def certificate_issuer(path):
    shown = run("openssl", "x509", "-in", path, "-noout", "-issuer").stdout
    return re.search(r"CN\s*=\s*([^,\n]+)", shown).group(1).strip()


def browser_policy(config, issuer):
    """The managed policy of the kiosk browser. It is bound into the
    kiosk's own view of the file system only: the same browser in an
    everyday session is not affected."""
    site = f"https://{config.node_name}"
    return {
        # Nothing but the exam pages of this Node, and no way past a
        # certificate that is not the Node's.
        "URLBlocklist": ["*", "chrome://*", "chrome-untrusted://*", "view-source:*", "file://*"],
        "URLAllowlist": [f"{site}/exam/"],
        "SSLErrorOverrideAllowed": False,
        "AutoSelectCertificateForUrls": [
            json.dumps({"pattern": site, "filter": {"ISSUER": {"CN": issuer}}})
        ],
        "ProxySettings": {"ProxyMode": "direct"},
        "DnsOverHttpsMode": "off",
        "QuicAllowed": False,
        # No way to files, devices or other programs.
        "AllowFileSelectionDialogs": False,
        "DownloadRestrictions": 3,
        "PrintingEnabled": False,
        "ExternalProtocolDialogShowAlwaysOpenCheckbox": False,
        "DefaultFileSystemReadGuardSetting": 2,
        "DefaultFileSystemWriteGuardSetting": 2,
        "DefaultSerialGuardSetting": 2,
        "DefaultWebBluetoothGuardSetting": 2,
        "DefaultWebHidGuardSetting": 2,
        "DefaultWebUsbGuardSetting": 2,
        "DefaultGeolocationSetting": 2,
        "DefaultNotificationsSetting": 2,
        "DefaultPopupsSetting": 2,
        "AudioCaptureAllowed": False,
        "VideoCaptureAllowed": False,
        "ScreenCaptureAllowed": False,
        # No tools beside the page.
        "DeveloperToolsAvailability": 2,
        "ExtensionInstallBlocklist": ["*"],
        "IncognitoModeAvailability": 1,
        "BrowserAddPersonEnabled": False,
        "BrowserGuestModeEnabled": False,
        "BrowserSignin": 0,
        "SyncDisabled": True,
        "EditBookmarksEnabled": False,
        "TaskManagerEndProcessEnabled": False,
        "AllowDinosaurEasterEgg": False,
        "DefaultSearchProviderEnabled": False,
        "SearchSuggestEnabled": False,
        "TranslateEnabled": False,
        "SpellcheckEnabled": False,
        "GenAiDefaultSettings": 2,
        "LensOverlaySettings": 1,
        "PasswordManagerEnabled": False,
        "AutofillAddressEnabled": False,
        "AutofillCreditCardEnabled": False,
        # Quiet without Internet.
        "BackgroundModeEnabled": False,
        "ComponentUpdatesEnabled": False,
        "MetricsReportingEnabled": False,
        "NetworkPredictionOptions": 2,
        "SafeBrowsingProtectionLevel": 0,
        "PromotionalTabsEnabled": False,
    }


def start_url(config, session):
    return f"https://{config.node_name}/exam/{session}/check-in/"


def browser_command(config, session):
    address = config.node_address
    literal = f"[{address}]" if address.version == 6 else str(address)
    return [
        str(config.browser),
        "--kiosk",
        "--ozone-platform=wayland",
        "--no-first-run",
        "--no-default-browser-check",
        "--hide-crash-restore-bubble",
        "--disable-pinch",
        "--overscroll-history-navigation=0",
        "--password-store=basic",
        f"--user-data-dir={KIOSK_HOME / 'browser'}",
        # No DNS in exam mode: the Node's name has one address, and no
        # other name has any.
        f"--host-resolver-rules=MAP {config.node_name} {literal}, MAP * ~NOTFOUND",
        start_url(config, session),
    ]


# --- state ----------------------------------------------------------------------------------


def load_state():
    """The persistent state of an activation, or None."""
    return read_json(STATE)


def save_state(state):
    write_file(STATE, json.dumps(state, indent=1) + "\n", 0o600)


def is_expired(state, now=None):
    if state.get("ending"):
        return True  # Told to end already; it did not work entirely.
    now = now or datetime.datetime.now(datetime.UTC)
    begins = datetime.datetime.fromisoformat(state["activated_at"])
    ends = datetime.datetime.fromisoformat(state["expires_at"])
    # A clock set back to long before the activation would otherwise keep
    # the machine locked.
    return now >= ends or now < begins - datetime.timedelta(days=1)


# --- precheck -------------------------------------------------------------------------------


def ask_node(config, session):
    """GET the check-in page as the kiosk will: the Node's name, its
    fixed address, its own root certificate, this machine's credential.
    Returns (status, the Node's time or None)."""
    context = ssl.create_default_context(cafile=str(NODE_ROOT))
    context.load_cert_chain(str(CERTIFICATE), str(KEY))
    raw = socket.create_connection((str(config.node_address), 443), timeout=10)
    with context.wrap_socket(raw, server_hostname=config.node_name) as tls:
        connection = http.client.HTTPSConnection(config.node_name, timeout=10)
        connection.sock = tls
        connection.request("GET", f"/exam/{session}/check-in/", headers={"Connection": "close"})
        response = connection.getresponse()
        response.read()
        date = response.getheader("Date")
    return response.status, parsedate_to_datetime(date) if date else None


def node_problem(config, session):
    try:
        status, node_time = ask_node(config, session)
    except (OSError, http.client.HTTPException) as exc:
        return f"the Node does not answer over HTTPS as expected: {exc}"
    if status == 404:
        return "the Node does not hold this session: check the session id, and that it is unlocked"
    if status != 200:
        return f"the Node refuses this workstation (HTTP {status}): see the check-in page for why"
    if node_time is not None:
        apart = abs((datetime.datetime.now(datetime.UTC) - node_time).total_seconds())
        if apart > 120:
            return f"the clock of this workstation is {int(apart)} seconds away from the Node's"
    return ""


def precheck(config, session, *, close_sessions=False):
    """Everything that would make exam mode fail or cost somebody their
    work, before anything is changed. Returns the list of problems."""
    problems = [f"{name} is not installed" for name in PROGRAMS if not shutil.which(name)]
    if problems:
        return problems
    if not config.browser.is_file():
        problems.append(f"the browser {config.browser} is not installed")
    elif "/snap/" in f"{config.browser.resolve()}/":
        problems.append("a browser from a snap is not supported: it cannot see the kiosk's policy")
    problem = credential_problem(config)
    if problem:
        problems.append(problem)
    else:
        problem = node_problem(config, session)
        if problem:
            problems.append(problem)
    if not EXIT_HASH.is_file():
        problems.append("no exit code is set: run 'install' again")
    storage = usb_storage_in_use()
    if storage:
        problems.append(f"USB storage is in use, eject it first: {', '.join(storage)}")
    if is_active("usbguard.service"):
        problems.append("usbguard is running: two programs cannot both decide about USB devices")
    connected = connected_displays()
    if config.display != "auto" and config.display not in connected:
        problems.append(f"no display is connected to {config.display}")
    if len(connected) != 1:
        problems.append(f"exactly one display must be connected, found: {', '.join(connected) or 'none'}")
    if not close_sessions:
        people = sorted({user for _, user in other_sessions()})
        if people:
            problems.append(
                f"still logged in: {', '.join(people)}. Save all work, then add --close-sessions"
            )
    return problems


# --- turning it on --------------------------------------------------------------------------


def activate(config, session, hours, *, close_sessions=False):
    if load_state() is not None:
        raise ExamModeError("exam mode is active already: see 'status'")
    if not 1 <= hours <= config.max_hours:
        raise ExamModeError(f"--hours must be from 1 to {config.max_hours}")
    problems = precheck(config, session, close_sessions=close_sessions)
    if problems:
        raise ExamModeError("nothing was changed:\n  - " + "\n  - ".join(problems))
    write_file(
        POLICY, json.dumps(browser_policy(config, certificate_issuer(CERTIFICATE)), indent=1)
    )
    now = datetime.datetime.now(datetime.UTC)
    # Written before the first change, with what it takes to go back.
    save_state(
        {
            "session": session,
            "activated_at": now.isoformat(),
            "expires_at": (now + datetime.timedelta(hours=hours)).isoformat(),
            "display": connected_displays()[0],
            "default_target": os.readlink(DEFAULT_TARGET) if DEFAULT_TARGET.is_symlink() else None,
            "remote_units": [unit for unit in REMOTE_UNITS if is_active(unit)],
        }
    )
    try:
        point_default_target(str(UNITS / TARGET))
        run("systemctl", "daemon-reload")
        # Not waited for: this very terminal may be part of what ends.
        run("systemctl", "isolate", "--no-block", TARGET)
    except (ExamModeError, OSError):
        deactivate()
        raise


def point_default_target(link):
    temporary = DEFAULT_TARGET.with_name(".default.target.linuxlab")
    temporary.unlink(missing_ok=True)
    if link is None:
        DEFAULT_TARGET.unlink(missing_ok=True)
        return
    temporary.symlink_to(link)
    temporary.replace(DEFAULT_TARGET)


def remember_once():
    """What this boot looked like before exam mode touched it. Under
    /run: after a reboot the kernel starts from its defaults again."""
    if SAVED.exists():
        return
    RUN.mkdir(mode=0o700, exist_ok=True)
    kept_out = []
    for path in usb_devices():
        with contextlib.suppress(FileNotFoundError):
            if (path / "authorized").read_text().strip() == "0":
                kept_out.append(path.name)
    saved = {
        "sysrq": SYSRQ.read_text().strip(),
        "usb_hosts": {str(path): path.read_text().strip() for path in usb_hosts()},
        "usb_kept_out": kept_out,
    }
    write_file(SAVED, json.dumps(saved), 0o600)


def apply(config, state):
    """Bring the running system under the exam rules. Safe to repeat.
    The firewall comes first: whatever fails after it, the machine is off
    the network."""
    RUN.mkdir(mode=0o700, exist_ok=True)
    apply_firewall(config)
    remember_once()
    SYSRQ.write_text("0")
    for switch in usb_hosts():
        switch.write_text("0")
    for path in usb_devices():
        judge_usb(path, config)
    write_file(UDEV_RULES, (VAR / "udev.rules").read_text())
    run("udevadm", "control", "--reload")
    run("systemctl", "mask", "--runtime", *MASKED)
    for unit in login_prompts():
        run("systemctl", "stop", unit)
    for unit in REMOTE_UNITS:
        if is_active(unit):
            run("systemctl", "stop", unit)
    for session, _ in other_sessions():
        run("loginctl", "terminate-session", session, check=False)
    # Last: right after power-on the graphics driver may not be there yet,
    # and then the timer comes back to this.
    apply_display(choose_display(config, state.get("display"), connected_displays()))


# --- checking -------------------------------------------------------------------------------


def state_problems(config, state):
    """Every rule of exam mode that does not hold right now."""
    checks = {
        "network": firewall_problem,
        "usb": lambda: usb_problem(config),
        "display": lambda: display_problem(
            choose_display(config, state.get("display"), connected_displays())
        ),
        "remote access": remote_problem,
        "terminals": terminal_problem,
        "credential": lambda: credential_problem(config),
        "start after power loss": lambda: (
            ""
            if DEFAULT_TARGET.is_symlink() and os.readlink(DEFAULT_TARGET).endswith(TARGET)
            else "the machine would not start in exam mode"
        ),
    }
    problems = {}
    for name, check in checks.items():
        try:
            problem = check()
        except (ExamModeError, OSError) as exc:
            problem = f"could not be checked: {exc}"
        if problem:
            problems[name] = problem
    return problems


def enforce(config, state):
    """Put right what can be put right; returns what is still wrong."""
    problems = state_problems(config, state)
    if problems:
        print(f"exam mode: {problems}; applying the rules again", flush=True)
        with contextlib.suppress(ExamModeError, OSError):
            apply(config, state)
        problems = state_problems(config, state)
    return problems


def verify_active(config):
    """One look by the timer or after a display was plugged in. While a
    rule does not hold there is no kiosk, and so no credential."""
    state = load_state()
    if state is None:
        return
    if is_expired(state):
        print("exam mode: its time is over", flush=True)
        deactivate()
        return
    problems = enforce(config, state)
    if problems:
        run("systemctl", "stop", KIOSK_UNIT, check=False)
        hold(problems)
        raise ExamModeError(f"the kiosk is held: {problems}")
    if not is_active(TARGET):
        # A service it conflicts with was started, and is stopped by this.
        run("systemctl", "start", "--no-block", TARGET, check=False)
    if not is_active(KIOSK_UNIT):
        run("systemctl", "start", "--no-block", KIOSK_UNIT, check=False)
    elif not browser_runs(config) and kiosk_age() > 60:
        print("exam mode: the kiosk shows no browser; starting it again", flush=True)
        run("systemctl", "restart", "--no-block", KIOSK_UNIT, check=False)


def browser_runs(config):
    return run("pgrep", "-u", KIOSK_USER, "-f", f"^{config.browser} ", check=False).returncode == 0


def kiosk_age():
    shown = run("systemctl", "show", "-P", "ActiveEnterTimestampMonotonic", KIOSK_UNIT).stdout
    return time.monotonic() - int(shown) / 1_000_000


def hold(problems):
    """Say on the kiosk's own screen why there is no page. Plain ASCII:
    the font of a bare console may not have Vietnamese letters."""
    text = "\n".join(f"  - {name}: {problem}" for name, problem in problems.items())
    with contextlib.suppress(OSError):
        Path("/dev/tty7").write_text(
            "\033c\n\n  MAY DANG TAM KHOA. Em hay ngoi tai cho va bao giam thi.\n"
            f"  Cau tra loi da luu van con tren may chu.\n\n{text}\n"
        )


def show_kiosk_terminal():
    # Not from under somebody typing the exit code.
    if FOREGROUND.read_text().strip() not in ("tty7", "tty8"):
        run("chvt", "7")


# --- the kiosk's own files ------------------------------------------------------------------


def prepare(config, state):
    """Run as root right before every start of the kiosk: only now, with
    every rule holding, does the browser get this machine's credential --
    in a certificate store under /run that the unit takes away when it
    stops."""
    problems = enforce(config, state)
    show_kiosk_terminal()
    if problems:
        hold(problems)
        raise ExamModeError(f"no kiosk: {problems}")
    account = pwd.getpwnam(KIOSK_USER)
    owner = (account.pw_uid, account.pw_gid)
    store = KIOSK_RUN / "pki" / "nssdb"
    shutil.rmtree(KIOSK_RUN / "pki", ignore_errors=True)
    store.mkdir(parents=True, mode=0o700)
    database = f"sql:{store}"
    run("certutil", "-N", "-d", database, "--empty-password")
    run("certutil", "-A", "-d", database, "-n", "linuxlab-node", "-t", "C,,", "-i", NODE_ROOT)
    bundle, password = RUN / "bundle.p12", RUN / "bundle.password"
    try:
        write_file(password, secrets.token_hex(16), 0o600)
        run(
            "openssl", "pkcs12", "-export", "-inkey", KEY, "-in", CERTIFICATE,
            "-name", "linuxlab-kiosk", "-passout", f"file:{password}", "-out", bundle,
        )  # fmt: skip
        run("pk12util", "-i", bundle, "-d", database, "-w", password, "-K", "")
    finally:
        bundle.unlink(missing_ok=True)
        password.unlink(missing_ok=True)
    home_link = KIOSK_HOME / ".pki"
    if home_link.is_symlink() or home_link.is_file():
        home_link.unlink()
    elif home_link.is_dir():
        shutil.rmtree(home_link)
    home_link.symlink_to(KIOSK_RUN / "pki")
    command = browser_command(config, state["session"])
    script = "exec " + " ".join(f"'{part}'" for part in command) + "\n"
    write_file(KIOSK_RUN / "browser", script, 0o400, owner)
    for path in (KIOSK_RUN / "pki", store, *store.iterdir()):
        os.chown(path, *owner)
    os.chown(KIOSK_HOME, *owner)


# --- turning it off -------------------------------------------------------------------------


def deactivate():
    """Undo everything, in an order in which a failure half-way leaves a
    usable machine: first that it starts normally, last the network.
    Every step is tried; the state is forgotten only when all worked, so
    that it can be run again. Returns nothing; ExamModeError names the
    steps that failed."""
    state = load_state()
    saved = read_json(SAVED) or {}
    failed = []

    def step(name, action):
        try:
            action()
        except (ExamModeError, OSError) as exc:
            failed.append(f"{name}: {exc}")

    if state is not None:
        # From here on the timer finishes this, should it fail, instead of
        # putting the rules back.
        step("state", lambda: save_state({**state, "ending": True}))
        step("default target", lambda: point_default_target(state["default_target"]))
    step("kiosk", lambda: run("systemctl", "stop", KIOSK_UNIT, check=False))
    step("credential in use", lambda: shutil.rmtree(KIOSK_RUN / "pki", ignore_errors=True))
    step("udev rules", lambda: UDEV_RULES.unlink(missing_ok=True))
    step("udev", lambda: run("udevadm", "control", "--reload"))
    step("masked units", lambda: run("systemctl", "unmask", "--runtime", *MASKED))
    if "sysrq" in saved:
        step("sysrq", lambda: SYSRQ.write_text(saved["sysrq"]))
    for path, value in saved.get("usb_hosts", {}).items():
        if Path(path).exists():
            step(path, lambda path=path, value=value: Path(path).write_text(value))
    if saved:
        for path in usb_devices():
            if path.name not in saved["usb_kept_out"]:
                step(path.name, lambda path=path: release_usb(path))
        for name, path in connectors().items():
            step(name, lambda path=path: path.write_text("detect"))
    step("firewall", remove_firewall)
    if failed:
        raise ExamModeError(
            "not everything could be restored; run 'deactivate' again:\n  - " + "\n  - ".join(failed)
        )
    shutil.rmtree(RUN, ignore_errors=True)
    if state is None:
        return
    STATE.unlink(missing_ok=True)
    run("systemctl", "daemon-reload")
    run("systemctl", "reset-failed", "linuxlab-exam*", check=False)
    normal = run("systemctl", "get-default").stdout.strip()
    run("systemctl", "isolate", "--no-block", normal)
    for unit in state["remote_units"]:
        run("systemctl", "start", "--no-block", unit, check=False)


def release_usb(path):
    switch = path / "authorized"
    with contextlib.suppress(FileNotFoundError):
        if switch.read_text().strip() == "0":
            switch.write_text("1")


def remove_firewall():
    run("nft", "-f", "-", stdin=f"table inet {TABLE} {{}}\ndelete table inet {TABLE}\n")


# --- the exit console -----------------------------------------------------------------------


def hash_exit_code(code, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(code.encode(), salt=salt, n=2**14, r=8, p=1)
    return {"salt": salt.hex(), "scrypt": digest.hex()}


def exit_code_matches(code, stored):
    given = hash_exit_code(code, bytes.fromhex(stored["salt"]))["scrypt"]
    return hmac.compare_digest(given, stored["scrypt"])


def check_exit_code(code):
    if len(code) < 10:
        raise ExamModeError("the exit code must have at least 10 characters")
    return code


def console():
    """The one thing on another virtual terminal (Ctrl+Alt+F8): it takes
    the exit code and nothing else."""
    wait = 1
    while True:
        print("\033c\n  LinuxLab: exam mode / che do thi.   Ctrl+Alt+F7: back / quay lai.\n")
        try:
            code = getpass.getpass("  Exit code / ma thoat (administrator): ")
        except (EOFError, KeyboardInterrupt):
            continue
        if code and exit_code_matches(code, read_json(EXIT_HASH)):
            print("\n  Restoring the workstation...")
            # In a unit of its own: this console is among what ends.
            run(
                "systemd-run", "--collect", "--unit=linuxlab-exam-exit",
                "--property=IgnoreOnIsolate=yes", PROGRAM, "deactivate",
            )  # fmt: skip
            time.sleep(60)
            continue
        if code:
            print(f"exam mode: wrong exit code, next try in {wait} s", file=sys.stderr, flush=True)
            time.sleep(wait)
            wait = min(wait * 2, 60)


# --- installing -----------------------------------------------------------------------------


def installed_files():
    """{target: (source, mode)} of what 'install' puts on the machine."""
    files = {PROGRAM: (SOURCE / "linuxlab_exam_mode.py", 0o755)}
    for unit in sorted((SOURCE / "systemd").iterdir()):
        files[UNITS / unit.name] = (unit, 0o644)
    files[PAM] = (SOURCE / "pam" / "linuxlab-exam-kiosk", 0o644)
    for name in XKB_FILES:
        files[XKB / name] = (SOURCE / "xkb" / name, 0o644)
    files[VAR / "udev.rules"] = (SOURCE / "udev" / "70-linuxlab-exam.rules", 0o644)
    return files


def refuse_while_active():
    if load_state() is not None:
        raise ExamModeError("exam mode is active: run 'deactivate' first")


def is_enabled(unit):
    return run("systemctl", "is-enabled", unit, check=False).stdout.strip() == "enabled"


def install(config_file, node_root, exit_code):
    """Safe to repeat: the same input leaves the same machine. The
    workstation goes on as before; nothing starts and nothing is locked."""
    refuse_while_active()
    text = config_file.read_text()
    config = Config(text)
    if run("openssl", "x509", "-in", node_root, "-noout", check=False).returncode:
        raise ExamModeError(f"{node_root} is not a certificate")
    for directory, mode in ((ETC, 0o755), (KEY.parent, 0o700), (VAR, 0o755)):
        directory.mkdir(parents=True, exist_ok=True)
        directory.chmod(mode)
    write_file(CONFIG, text)
    write_file(NODE_ROOT, node_root.read_bytes())
    if exit_code is not None:
        write_file(EXIT_HASH, json.dumps(hash_exit_code(check_exit_code(exit_code))), 0o600)
    for target, (source, mode) in installed_files().items():
        write_file(target, source.read_bytes(), mode)
    try:
        pwd.getpwnam(KIOSK_USER)
    except KeyError:
        run(
            "useradd", "--system", "--user-group", "--shell", "/usr/sbin/nologin",
            "--home-dir", KIOSK_HOME, "--no-create-home", KIOSK_USER,
        )  # fmt: skip
    account = pwd.getpwnam(KIOSK_USER)
    KIOSK_HOME.mkdir(mode=0o700, exist_ok=True)
    os.chown(KIOSK_HOME, account.pw_uid, account.pw_gid)
    config.policy_dir.mkdir(parents=True, exist_ok=True)
    write_file(DROP_IN, f"[Service]\nBindReadOnlyPaths={POLICY.parent}:{config.policy_dir}\n")
    # What gives this machine its network today does so in exam mode too.
    wanted = "".join(f"Wants={unit}\n" for unit in NETWORK_UNITS if is_enabled(unit))
    write_file(NETWORK_DROP_IN, f"[Unit]\n{wanted}")
    run("systemctl", "daemon-reload")


def request(output):
    """Draw this workstation's key, once, and write a request for its
    certificate. The key stays here."""
    config = load_config()
    if not KEY.is_file():
        made = run("openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256")
        write_file(KEY, made.stdout, 0o600)
    csr = run("openssl", "req", "-new", "-key", KEY, "-subj", f"/CN={config.label}").stdout
    target = output / f"{config.label}.csr" if output.is_dir() else output
    write_file(target, csr)
    return target


def install_certificate(path):
    refuse_while_active()
    config = load_config()
    if not KEY.is_file():
        raise ExamModeError("this workstation has no key yet: run 'request' first")
    problem = certificate_problem(path, config)
    if problem:
        raise ExamModeError(problem)
    write_file(CERTIFICATE, path.read_bytes())


def uninstall():
    """Take away what 'install' brought and nothing else. The browser and
    the packages stay."""
    refuse_while_active()
    for target in installed_files_on_disk():
        target.unlink(missing_ok=True)
    for drop_in in (DROP_IN, NETWORK_DROP_IN):
        drop_in.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            drop_in.parent.rmdir()
    for directory in (ETC, VAR, KIOSK_HOME):
        shutil.rmtree(directory, ignore_errors=True)
    run("userdel", KIOSK_USER, check=False)
    run("systemctl", "daemon-reload")


def installed_files_on_disk():
    # By name, not by asking SOURCE: the program may run from its
    # installed place, where the originals are not beside it.
    units = [path for path in UNITS.glob("linuxlab-exam*") if path.is_file()]
    return [PROGRAM, PAM, *(XKB / name for name in XKB_FILES), *units]


# --- the command line -----------------------------------------------------------------------


def print_status():
    config = load_config()
    state = load_state()
    if state is None:
        print(f"{config.label}: exam mode is off")
        problem = credential_problem(config)
        print(f"credential: {problem or 'OK'}")
        return 0
    print(f"{config.label}: exam mode is on for session {state['session']}")
    print(f"ends by itself at {state['expires_at']}")
    problems = state_problems(config, state)
    if not is_active(KIOSK_UNIT):
        problems["kiosk"] = "the kiosk is not running"
    elif not browser_runs(config):
        problems["kiosk"] = "the kiosk shows no browser"
    for name, problem in problems.items():
        print(f"NOT OK  {name}: {problem}")
    if not problems:
        print("OK: every rule holds")
    return 1 if problems else 0


def session_id(text):
    try:
        return str(uuid.UUID(text))
    except ValueError:
        raise argparse.ArgumentTypeError("the session id is a UUID") from None


def parse_arguments(arguments):
    parser = argparse.ArgumentParser(prog="linuxlab-exam-mode", description="LinuxLab exam mode")
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("status", "deactivate", "uninstall", "apply", "verify", "prepare", "console"):
        actions.add_parser(name)
    action = actions.add_parser("install")
    action.add_argument("--config", type=Path, required=True)
    action.add_argument("--node-root-certificate", type=Path, required=True)
    action.add_argument("--exit-code-file", type=Path, help="instead of asking for the exit code")
    action.add_argument("--keep-exit-code", action="store_true")
    action = actions.add_parser("request")
    action.add_argument("--output", type=Path, required=True)
    action = actions.add_parser("credential")
    action.add_argument("certificate", type=Path)
    for name in ("precheck", "activate"):
        action = actions.add_parser(name)
        action.add_argument("--session", type=session_id, required=True)
        action.add_argument("--close-sessions", action="store_true")
        if name == "activate":
            action.add_argument("--hours", type=int, default=4)
    action = actions.add_parser("usb-event")
    action.add_argument("device")
    return parser.parse_args(arguments)


def ask_exit_code(options):
    if options.keep_exit_code and EXIT_HASH.is_file():
        return None
    if options.exit_code_file:
        return options.exit_code_file.read_text().strip()
    code = getpass.getpass("Exit code for this room (at least 10 characters): ")
    if code != getpass.getpass("Again: "):
        raise ExamModeError("the two are not the same")
    return code


def main(arguments=None):
    options = parse_arguments(arguments)
    action = options.action
    if os.geteuid() != 0:
        raise ExamModeError("run this as root (sudo)")
    if action == "status":
        return print_status()
    if action == "console":
        console()
    with only_one():
        return change(action, options)


def change(action, options):
    if action == "install":
        install(options.config, options.node_root_certificate, ask_exit_code(options))
        print("installed; the workstation works as before. Next: 'request'")
    elif action == "request":
        print(f"written: {request(options.output)}. Have it signed on the Node.")
    elif action == "credential":
        install_certificate(options.certificate)
        print("the credential is installed")
    elif action == "uninstall":
        uninstall()
        print("removed. Revoke this workstation's credential on the Node.")
    elif action == "deactivate":
        deactivate()
        print("exam mode is off")
    elif action == "precheck":
        problems = precheck(load_config(), options.session, close_sessions=options.close_sessions)
        if problems:
            raise ExamModeError("not ready:\n  - " + "\n  - ".join(problems))
        print("OK: ready for exam mode")
    elif action == "activate":
        activate(load_config(), options.session, options.hours, close_sessions=options.close_sessions)
        print("entering exam mode")
    elif action == "verify":
        verify_active(load_config())
    else:
        run_for_a_unit(action, options)
    return 0


def run_for_a_unit(action, options):
    """apply, prepare and usb-event: only while exam mode is active."""
    state = load_state()
    if state is None:
        raise ExamModeError("exam mode is not active")
    config = load_config()
    if action == "usb-event":
        path = USB / Path(options.device).name
        print(f"USB device {path.name}: {'in' if judge_usb(path, config) else 'kept out'}")
    elif is_expired(state):
        # Switched on again after its time: back to normal, not to an
        # exam. Not from here: the unit calling this is stopped on the way.
        run("systemctl", "start", "--no-block", VERIFY_UNIT)
        raise ExamModeError("the time of exam mode is over")
    elif action == "apply":
        apply(config, state)
    else:
        prepare(config, state)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ExamModeError as problem:
        print(f"linuxlab-exam-mode: {problem}", file=sys.stderr)
        sys.exit(1)
