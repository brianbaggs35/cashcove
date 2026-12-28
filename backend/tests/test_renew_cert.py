"""scripts/renew-cert.sh, run for real against a stand-in docker, so no certificate is asked for.

The stand-in records every docker command. For certbot it writes the certificate the real one
would have, and for docker compose it answers for a Cashcove that may or may not be running.
"""

import json
import os
import pty
import re
import shutil
import stat
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "renew-cert.sh"

# A stand-in docker: what it does is set by files in the folder named by STAND_IN.
STAND_IN_DOCKER = """\
#!{python}
import json, os, pathlib, sys
stand_in = pathlib.Path(os.environ["STAND_IN"])
args = sys.argv[1:]
with (stand_in / "calls").open("a") as calls:
    calls.write(json.dumps(args) + "\\n")
if args[0] == "build":
    sys.exit(1 if (stand_in / "build-fails").exists() else 0)
elif args[:2] == ["image", "inspect"]:
    sys.exit(0 if (stand_in / "image").exists() else 1)
elif args[0] == "run":
    if (stand_in / "certbot-fails").exists():
        sys.exit(1)
    if "--dry-run" not in args:
        state = pathlib.Path(args[args.index("--volume") + 1].split(":")[0])
        live = state / "config" / "live" / args[args.index("--cert-name") + 1]
        live.mkdir(parents=True, exist_ok=True)
        certificate = (stand_in / "issues").read_text()
        (live / "fullchain.pem").write_text(certificate + " chain\\n")
        (live / "privkey.pem").write_text(certificate + " key\\n")
elif args[:2] == ["compose", "ps"]:
    if (stand_in / "serves").exists():
        print("0a1b2c")
elif args[:2] == ["compose", "exec"]:
    print((stand_in / "serves").read_text(), end="")
elif args[:2] == ["compose", "restart"]:
    (stand_in / "serves").write_text(pathlib.Path("certs/fullchain.pem").read_text())
"""


@dataclass
class Cashcove:
    """A copy of the parts of the repository the script uses, and the stand-in docker."""

    home: Path
    stand_in: Path

    def run(
        self, *args: str, env: dict[str, str] | None = None, stdin: int = subprocess.DEVNULL
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - runs the repository's own script
            [str(self.home / "scripts" / "renew-cert.sh"), *args],
            cwd=self.home.parent,
            stdin=stdin,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env={
                "PATH": f"{self.stand_in}{os.pathsep}{os.environ['PATH']}",
                "STAND_IN": str(self.stand_in),
                "IONOS_API_PREFIX": "prefix123",
                "IONOS_API_SECRET": "secret-456",
                **(env or {}),
            },
        )

    def calls(self, *start: str) -> list[list[str]]:
        log = self.stand_in / "calls"
        lines = log.read_text().splitlines() if log.exists() else []
        calls = [json.loads(line) for line in lines]
        return [call for call in calls if call[: len(start)] == list(start)]

    def certbot_args(self) -> list[str]:
        return self.calls("run")[-1]

    def installed(self, name: str) -> str:
        return (self.home / "certs" / name).read_text()

    def issues(self, certificate: str) -> None:
        (self.stand_in / "issues").write_text(certificate)

    def serving(self, certificate: str) -> None:
        (self.stand_in / "serves").write_text(certificate)

    def mode(self, path: str) -> int:
        return stat.S_IMODE((self.home / path).stat().st_mode)


@pytest.fixture
def cashcove(tmp_path: Path) -> Iterator[Cashcove]:
    home = tmp_path / "cashcove"
    (home / "scripts").mkdir(parents=True)
    (home / "certs").mkdir()
    shutil.copy(SCRIPT, home / "scripts" / "renew-cert.sh")
    (home / ".env").write_text('# Mine\nCASHCOVE_SERVER_NAME="Cash.Example.com"  # the app\n')
    stand_in = tmp_path / "stand-in"
    stand_in.mkdir()
    docker = stand_in / "docker"
    docker.write_text(STAND_IN_DOCKER.format(python=sys.executable))
    docker.chmod(0o755)
    cashcove = Cashcove(home, stand_in)
    cashcove.issues("first")
    cashcove.serving("self-signed\n")
    yield cashcove


def option(args: list[str], name: str) -> str:
    return args[args.index(name) + 1]


def test_gets_a_certificate_installs_it_and_restarts_cashcove(cashcove: Cashcove) -> None:
    result = cashcove.run()

    assert result.returncode == 0, result.stderr
    assert cashcove.installed("fullchain.pem") == "first chain\n"
    assert cashcove.installed("privkey.pem") == "first key\n"
    assert cashcove.mode("certs/privkey.pem") == 0o600
    assert cashcove.mode("certs/fullchain.pem") == 0o644
    assert cashcove.calls("compose", "restart") == [["compose", "restart", "cashcove"]]
    [build] = cashcove.calls("build")
    assert build[:4] == ["build", "--quiet", "--tag", "cashcove-certbot"]
    assert re.fullmatch(r"APK_REFRESH=\d{4}-\d{2}", option(build, "--build-arg"))
    assert build[-1] == "docker/certbot"


def test_asks_certbot_for_the_name_in_env_file(cashcove: Cashcove) -> None:
    cashcove.run()

    args = cashcove.certbot_args()
    assert option(args, "--domain") == "cash.example.com"
    assert option(args, "--cert-name") == "cash.example.com"
    assert option(args, "--authenticator") == "dns-ionos"
    assert option(args, "--dns-ionos-propagation-seconds") == "120"
    assert option(args, "--user") == f"{os.getuid()}:{os.getgid()}"
    assert option(args, "--volume") == f"{cashcove.home}/.letsencrypt:/letsencrypt"
    assert "--keep-until-expiring" in args
    assert "--register-unsafely-without-email" in args
    assert "--dry-run" not in args
    assert "--force-renewal" not in args
    assert "--server" not in args


def test_an_environment_variable_names_the_server_before_the_env_file(cashcove: Cashcove) -> None:
    cashcove.run(env={"CASHCOVE_SERVER_NAME": "money.example.org"})

    assert option(cashcove.certbot_args(), "--domain") == "money.example.org"


def test_passes_on_the_email_server_and_wait(cashcove: Cashcove) -> None:
    cashcove.run(
        "--force",
        env={
            "CASHCOVE_CERT_EMAIL": "you@example.com",
            "CASHCOVE_CERT_ACME_SERVER": "https://acme.example.com/dir",
            "CASHCOVE_CERT_DNS_WAIT": "600",
        },
    )

    args = cashcove.certbot_args()
    assert option(args, "--email") == "you@example.com"
    assert option(args, "--server") == "https://acme.example.com/dir"
    assert option(args, "--dns-ionos-propagation-seconds") == "600"
    assert "--force-renewal" in args
    assert "--register-unsafely-without-email" not in args


def test_leaves_cashcove_alone_when_it_already_serves_the_certificate(cashcove: Cashcove) -> None:
    cashcove.run()

    result = cashcove.run()

    assert result.returncode == 0, result.stderr
    assert "already the newest" in result.stdout
    assert len(cashcove.calls("compose", "restart")) == 1


def test_restarts_cashcove_if_an_earlier_restart_never_happened(cashcove: Cashcove) -> None:
    cashcove.run()
    cashcove.serving("self-signed\n")

    cashcove.run()

    assert len(cashcove.calls("compose", "restart")) == 2


def test_installs_a_renewed_certificate(cashcove: Cashcove) -> None:
    cashcove.run()
    cashcove.issues("renewed")

    cashcove.run()

    assert cashcove.installed("fullchain.pem") == "renewed chain\n"
    assert len(cashcove.calls("compose", "restart")) == 2


def test_does_not_restart_a_stopped_cashcove(cashcove: Cashcove) -> None:
    (cashcove.stand_in / "serves").unlink()

    result = cashcove.run()

    assert result.returncode == 0, result.stderr
    assert "isn't running" in result.stdout
    assert cashcove.calls("compose", "restart") == []
    assert cashcove.installed("fullchain.pem") == "first chain\n"


def test_a_dry_run_changes_nothing(cashcove: Cashcove) -> None:
    result = cashcove.run("--dry-run")

    assert result.returncode == 0, result.stderr
    assert "dry run passed" in result.stdout
    assert "--dry-run" in cashcove.certbot_args()
    assert not (cashcove.home / "certs" / "fullchain.pem").exists()
    assert cashcove.calls("compose") == []


def test_saves_the_key_for_the_next_run_readable_only_by_you(cashcove: Cashcove) -> None:
    cashcove.run()

    result = cashcove.run(env={"IONOS_API_PREFIX": "", "IONOS_API_SECRET": ""})

    assert result.returncode == 0, result.stderr
    assert (cashcove.home / ".letsencrypt" / "ionos.ini").read_text() == (
        "dns_ionos_prefix = prefix123\n"
        "dns_ionos_secret = secret-456\n"
        "dns_ionos_endpoint = https://api.hosting.ionos.com\n"
    )
    assert cashcove.mode(".letsencrypt/ionos.ini") == 0o600
    assert cashcove.mode(".letsencrypt") == 0o700


def test_asks_for_the_key_on_a_terminal(cashcove: Cashcove) -> None:
    keyboard, terminal = pty.openpty()
    try:
        os.write(keyboard, b"typed-prefix\ntyped-secret\n")
        result = cashcove.run(env={"IONOS_API_PREFIX": "", "IONOS_API_SECRET": ""}, stdin=terminal)
    finally:
        os.close(keyboard)
        os.close(terminal)

    assert result.returncode == 0, result.stderr
    saved = (cashcove.home / ".letsencrypt" / "ionos.ini").read_text()
    assert "dns_ionos_prefix = typed-prefix\ndns_ionos_secret = typed-secret\n" in saved


def test_without_a_terminal_a_missing_key_stops_before_certbot(cashcove: Cashcove) -> None:
    result = cashcove.run(env={"IONOS_API_PREFIX": "", "IONOS_API_SECRET": ""})

    assert result.returncode == 1
    assert "IONOS_API_PREFIX and IONOS_API_SECRET" in result.stderr
    assert cashcove.calls("run") == []


@pytest.mark.parametrize(
    ("prefix", "secret"),
    [
        pytest.param("prefix123", "", id="secret-missing"),
        pytest.param("", "secret-456", id="prefix-missing"),
        pytest.param("prefix123", "two words", id="space"),
        pytest.param("prefix123", "secret\ndns_ionos_endpoint = http://evil", id="new-line"),
    ],
)
def test_refuses_a_key_that_is_not_one(cashcove: Cashcove, prefix: str, secret: str) -> None:
    result = cashcove.run(env={"IONOS_API_PREFIX": prefix, "IONOS_API_SECRET": secret})

    assert result.returncode == 1
    assert "characters a key can't have" in result.stderr
    assert not (cashcove.home / ".letsencrypt" / "ionos.ini").exists()
    assert cashcove.calls() == []


@pytest.mark.parametrize(
    "name",
    ["localhost", "192.168.1.20", "cash example.com", "-bad.example.com", "cash.example.com;id"],
)
def test_refuses_a_name_that_cannot_be_certified(cashcove: Cashcove, name: str) -> None:
    result = cashcove.run(env={"CASHCOVE_SERVER_NAME": name})

    assert result.returncode == 1
    assert "isn't a domain name" in result.stderr
    assert cashcove.calls() == []


def test_needs_a_server_name(cashcove: Cashcove) -> None:
    (cashcove.home / ".env").unlink()

    result = cashcove.run()

    assert result.returncode == 1
    assert "set CASHCOVE_SERVER_NAME" in result.stderr


def test_says_where_to_look_when_certbot_fails(cashcove: Cashcove) -> None:
    (cashcove.stand_in / "certbot-fails").touch()

    result = cashcove.run()

    assert result.returncode == 1
    assert ".letsencrypt/logs/letsencrypt.log" in result.stderr
    assert not (cashcove.home / "certs" / "fullchain.pem").exists()
    assert cashcove.calls("compose") == []


def test_uses_the_image_from_before_if_the_new_one_does_not_build(cashcove: Cashcove) -> None:
    (cashcove.stand_in / "build-fails").touch()
    (cashcove.stand_in / "image").touch()

    result = cashcove.run()

    assert result.returncode == 0, result.stderr
    assert "the one from before is used" in result.stdout
    assert cashcove.installed("fullchain.pem") == "first chain\n"


def test_stops_if_there_is_no_image_at_all(cashcove: Cashcove) -> None:
    (cashcove.stand_in / "build-fails").touch()

    result = cashcove.run()

    assert result.returncode == 1
    assert "didn't build" in result.stderr
    assert cashcove.calls("run") == []


def test_shows_how_to_use_it(cashcove: Cashcove) -> None:
    result = cashcove.run("--help")

    assert result.returncode == 0
    assert "--dry-run" in result.stdout
    assert cashcove.calls() == []


def test_refuses_an_option_it_does_not_know(cashcove: Cashcove) -> None:
    result = cashcove.run("--delete-everything")

    assert result.returncode == 2
    assert "Usage:" in result.stderr
    assert cashcove.calls() == []
