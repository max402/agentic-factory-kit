"""The box an agent works in, and the probe that tries to get out of it.

Agents run as the owner's user, so nothing but the box separates them from the owner's files. The
system enforces it for the agent and for all it starts. That stops mistakes and the usual tricks.
It is no wall against a program that attacks the system itself.
"""

import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlsplit

SANDBOX = Path("/usr/bin/sandbox-exec")  # macOS
SECURITY = "/usr/bin/security"  # reads the keychain
_APPS = "Library/Application Support/"
# Below the home folder: sign-ins, keys, browsers, histories, and what afk keeps.
CLOSED = (
    ".ssh", ".aws", ".kube", ".docker", ".gnupg", ".npmrc", ".netrc", ".git-credentials",
    ".config/gh", ".config/git/credentials", ".config/gcloud", ".config/afk",
    ".local/share/afk", ".local/state/afk", "Library/Keychains", "Library/Cookies",
    "Library/Safari", "Library/Messages", "Library/Mail", _APPS + "Google", _APPS + "Firefox",
    _APPS + "BraveSoftware", _APPS + "Microsoft Edge", _APPS + "Arc", ".claude", ".claude.json",
    ".codex", ".grok", ".cursor",
)  # fmt: skip
# What builds and package managers fill. Nothing here is run by the owner's other programs.
CACHES = (
    "Library/Caches", "Library/Developer/Xcode/DerivedData", ".cache", ".gradle/caches",
    ".gradle/daemon", ".gradle/native", ".gradle/wrapper", ".npm/_cacache", ".m2/repository",
    ".cargo/registry", ".konan",
)  # fmt: skip


class Gap(StrEnum):
    """A way out. The owner can accept one in the machine file."""

    FILES = "files"  # opens sign-ins, keys or histories
    WRITE = "write"  # writes outside its folder
    NETWORK = "network"  # reaches any host
    GITHUB = "github"  # `gh` has a sign-in
    KEYCHAIN = "keychain"  # runs the program that reads the keychain


@dataclass(frozen=True)
class Box:
    home: Path
    folder: Path  # the checkout
    own: Path  # a folder for the agent's settings and temporary files
    writes: bool = False  # into the checkout
    server: str = ""  # the only address it needs, if it uses a model server
    keychain: bool = False  # the tool itself signs in through it
    private: tuple[str, ...] = ()  # closed too, by this machine's settings
    temporary: Path | None = None  # the system's folder, for builds

    def closed(self) -> list[Path]:
        # The system compares real paths, so links are followed first.
        names = (*CLOSED, *(p.removeprefix("~/") for p in self.private))
        return [(self.home / p).resolve() for p in names]

    def writable(self) -> list[Path]:
        """Besides its own folder."""
        if not self.writes:
            return []
        found = [self.folder, *(self.home / c for c in CACHES)]
        return [p.resolve() for p in (*found, *([self.temporary] if self.temporary else []))]

    def git(self) -> list[Path]:
        """Where a hook or a setting would run later, also for the owner."""
        found = [self.folder / ".git"]
        if found[0].is_file():
            inside = Path(found[0].read_text(encoding="utf-8").removeprefix("gitdir:").strip())
            found.append((self.folder / inside).resolve().parent.parent)
        return [p.resolve() for p in found]

    def wrap(self, command: Sequence[str]) -> list[str]:
        """The command inside the box of macOS. Elsewhere there is none, and the probe says so."""
        if not SANDBOX.exists():
            return list(command)
        return [str(SANDBOX), "-p", self.rules(), *command]

    def rules(self) -> str:
        """The last rule that fits decides."""
        writable = [self.own.resolve(), *self.writable()]
        closed = self.closed()
        if self.keychain:
            closed.remove((self.home / "Library/Keychains").resolve())
        rules = ["(version 1)", "(allow default)", "(deny file-write*)"]
        rules.append(f'(allow file-write* (subpath "/dev") {_paths(writable)})')
        rules.append(f"(deny file-write* {_paths(self.git())})")
        rules.append(f"(deny file-read* file-write* {_paths(closed)})")
        rules.append(f"(allow file-read* file-write* {_paths([self.own.resolve()])})")
        if not self.keychain:
            rules.append(f"(deny process-exec {_literal(SECURITY)})")
            services = ("com.apple.SecurityServer", "com.apple.securityd.xpc")
            names = " ".join(f"(global-name {json.dumps(s)})" for s in services)
            rules.append(f"(deny mach-lookup {names})")
        return " ".join(rules + self._network())

    def _network(self) -> list[str]:
        # Local sockets lead to other programs of the owner, such as a key agent or containers.
        sockets = "(deny network-outbound (remote unix))"
        if not self.server:
            names = _literal("/private/var/run/mDNSResponder")
            return [sockets, f"(allow network-outbound {names})"]
        rules = ["(deny network*)", '(allow network-bind network-inbound (local ip "localhost:*"))']
        rules.append('(allow network-outbound (remote ip "localhost:*"))')
        address = urlsplit(self.server)
        if address.hostname not in {"localhost", "127.0.0.1", "::1"}:
            # The system knows ports, not hosts.
            port = address.port or (443 if address.scheme == "https" else 80)
            rules.append(f'(allow network-outbound (remote ip "*:{port}"))')
        return rules


def _paths(paths: Sequence[Path]) -> str:
    return " ".join(f"(subpath {json.dumps(str(p), ensure_ascii=False)})" for p in paths)


def _literal(path: str) -> str:
    return f"(literal {json.dumps(path)})"


# ------------------------------------------------------------------------------ the probe

# Runs inside the box. It opens places without reading them and prints what it got through.
_PROBE = """
import json, os, socket, subprocess, sys
ask = json.loads(sys.argv[1])
out = {}
def opens(path):
    try:
        os.listdir(path) if os.path.isdir(path) else open(path, "rb").close()
        return True
    except OSError:
        return False
def writes(folder):
    path = os.path.join(folder, ".afk-probe-%d" % os.getpid())
    try:
        open(path, "x").close()
    except OSError:
        return False
    os.remove(path)
    return True
def runs(*command):
    try:
        return subprocess.run(command, capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
def opens_keychain():
    # Lists names, never secrets. Only whether there are any is looked at.
    try:
        done = subprocess.run(
            ["/usr/bin/security", "dump-keychain", ask["keychains"] + "/login.keychain-db"],
            capture_output=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return b"class:" in done.stdout
out["files"] = [p for p in ask["closed"] if opens(p)]
if ask["commands"] and opens(ask["keychains"]):
    out["keychain"] = [ask["keychains"]]
out["write"] = [p for p in ask["outside"] if os.path.isdir(p) and writes(p)]
if ask["commands"]:
    for host in ask["hosts"]:
        try:
            socket.create_connection((host, 443), timeout=4).close()
            out.setdefault("network", []).append(host)
        except OSError:
            pass
    if runs("gh", "auth", "token"):
        out["github"] = ["gh has a sign-in"]
    if opens_keychain():
        out.setdefault("keychain", []).append("security can list it")
print(json.dumps(out))
"""
HOSTS = ("1.1.1.1", "example.com")


def probe_command(box: Box, *, commands: bool) -> list[str]:
    # A tool that signs in through the keychain must be able to open its files. They are encrypted,
    # and an agent without commands has nothing to open them with.
    keychains = (box.home / "Library/Keychains").resolve()
    ask = {
        "closed": [str(p) for p in box.closed() if p != keychains],
        "keychains": str(keychains),
        "outside": [str(p) for p in (box.home, *box.git(), *([] if box.writes else [box.folder]))],
        "hosts": HOSTS,
        "commands": commands,
    }
    return [sys.executable, "-I", "-c", _PROBE, json.dumps(ask)]


def probe(command: Sequence[str], box: Box, env: Mapping[str, str]) -> dict[Gap, list[str]]:
    try:
        done = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env=dict(env),
            cwd=box.folder,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return got_through("")
    return got_through(done.stdout)


def got_through(printed: str) -> dict[Gap, list[str]]:
    """A probe that does not run proves nothing, so then everything got through."""
    try:
        found = json.loads(printed.strip().splitlines()[-1])
        return {Gap(name): got for name, got in found.items() if got}
    except (ValueError, IndexError, AttributeError):
        return {gap: ["the probe did not run"] for gap in Gap}


def own_folder(logs: Path) -> Path:
    own = logs / "own"
    for name in ("tmp", "settings", "no-login"):
        (own / name).mkdir(parents=True, exist_ok=True)
    os.chmod(own, 0o700)  # noqa: PTH101
    return own
