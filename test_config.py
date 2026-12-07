"""
Configuration-loading tests, plus a repo-wide scan for leaked credentials.

Two halves, and the second is the one that earns its keep:

  1. `GraphConfig.from_env` fails correctly -- naming the missing variable,
     refusing to default `GRAPH_CLIENT`, catching a thumbprint that does not
     match its certificate, and never putting an identifier in `repr`.
  2. **Nothing credential-shaped is in a tracked file.** This repo has already
     had one incident of sensitive values being transcribed into a commit
     message while being removed from the working tree (RUNBOOK section 8
     lesson 14), so the scan is a standing check rather than a formality.

Runs entirely offline. Every test that manipulates the environment restores it,
including on failure, because a leaked variable would silently change the result
of a later test rather than failing it.

    python test_config.py
"""

from __future__ import annotations

import os
import re
import subprocess
import traceback
from contextlib import contextmanager
from pathlib import Path

import config
from config import ConfigError, GraphConfig

HERE = Path(__file__).resolve().parent
_results: list[tuple[bool, str, str]] = []

#: Every variable these tests touch. Saved and restored as a block, so a test
#: cannot leak one into the next.
_GRAPH_VARS = (
    "GRAPH_CLIENT",
    "GRAPH_TENANT_ID",
    "GRAPH_CLIENT_ID",
    "GRAPH_MAILBOX",
    "GRAPH_CERT_PATH",
    "GRAPH_CERT_PUBLIC_PATH",
    "GRAPH_CERT_THUMBPRINT",
)


def check(ok: bool, name: str, detail: str = "") -> bool:
    _results.append((bool(ok), name, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  --  {detail}" if detail else ""))
    return bool(ok)


def section(title: str) -> None:
    print()
    print(f"--- {title} " + "-" * max(0, 70 - len(title)))


def expect_config_error(fn, name: str, must_mention: tuple[str, ...] = ()) -> None:
    """A ConfigError whose MESSAGE names the thing that is wrong."""
    try:
        fn()
    except ConfigError as exc:
        message = str(exc)
        missing = [m for m in must_mention if m not in message]
        if missing:
            check(False, name, f"raised, but the message omits {missing}")
            return
        first = message.splitlines()[0]
        check(True, name, first[:88])
    except Exception as exc:  # noqa: BLE001
        check(False, name, f"raised {type(exc).__name__}, not ConfigError: {exc}")
    else:
        check(False, name, "did not raise")


@contextmanager
def env(**overrides):
    """
    Set exactly these GRAPH_* variables; unset every other one.

    Absolute rather than additive on purpose: a test for "GRAPH_TENANT_ID is
    missing" must not pass merely because the developer's own `.env` had not been
    loaded yet, nor fail because it had.
    """
    saved = {k: os.environ.get(k) for k in _GRAPH_VARS}
    try:
        for key in _GRAPH_VARS:
            os.environ.pop(key, None)
        for key, value in overrides.items():
            if value is not None:
                os.environ[key] = value
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


# The real certificate pair, used for the checks that need a genuine one. Read
# from `.env` rather than hardcoded -- the paths are machine-specific.
def _real_pair() -> tuple[str, str, str] | None:
    try:
        from dotenv import dotenv_values
    except ImportError:  # pragma: no cover
        return None
    values = dotenv_values(HERE / ".env") if (HERE / ".env").is_file() else {}
    key = values.get("GRAPH_CERT_PATH")
    cer = values.get("GRAPH_CERT_PUBLIC_PATH")
    thumb = values.get("GRAPH_CERT_THUMBPRINT")
    if key and cer and thumb and Path(key).is_file() and Path(cer).is_file():
        return key, cer, thumb
    return None


# ---------------------------------------------------------------------------


def test_graph_client_never_defaults() -> None:
    section("GRAPH_CLIENT has no default and never becomes 'real'")

    with env():  # nothing set at all
        expect_config_error(
            lambda: GraphConfig.from_env(dotenv_path=None),
            "GRAPH_CLIENT unset raises rather than defaulting",
            ("GRAPH_CLIENT", "mock", "real"),
        )
    with env(GRAPH_CLIENT=""):
        expect_config_error(
            lambda: GraphConfig.from_env(dotenv_path=None),
            "GRAPH_CLIENT='' raises rather than defaulting",
            ("GRAPH_CLIENT",),
        )
    with env(GRAPH_CLIENT="  "):
        expect_config_error(
            lambda: GraphConfig.from_env(dotenv_path=None),
            "GRAPH_CLIENT of whitespace raises",
            ("GRAPH_CLIENT",),
        )
    for bad in ("Real", "production", "live", "true", "1", "moc", "mock,real"):
        with env(GRAPH_CLIENT=bad):
            expect_config_error(
                lambda: GraphConfig.from_env(dotenv_path=None),
                f"GRAPH_CLIENT={bad!r} raises",
                ("GRAPH_CLIENT",),
            )

    # The property that matters most, stated as its own assertion: there is no
    # input for which an unusable value silently becomes the live client.
    with env(GRAPH_CLIENT="mock"):
        cfg = GraphConfig.from_env(dotenv_path=None)
    check(cfg.client_kind == "mock" and cfg.is_mock,
          "and the only way to get a client is to name it exactly", cfg.client_kind)
    with env(GRAPH_CLIENT="mock "):
        cfg = GraphConfig.from_env(dotenv_path=None)
    check(cfg.client_kind == "mock",
          "surrounding whitespace IS stripped -- invisible in an editor, not a typo")
    check(config.GRAPH_CLIENTS[0] == "mock",
          "'mock' is first in GRAPH_CLIENTS, so reading it never suggests 'real' is "
          "the fallback")


def test_mock_needs_no_credentials() -> None:
    section("mock mode loads with no credentials present")

    with env(GRAPH_CLIENT="mock"):
        cfg = GraphConfig.from_env(dotenv_path=None)
    check(cfg.is_mock, "mock loads with tenant, client, mailbox and cert all absent")
    check(cfg.tenant_id is None and cfg.client_id is None and cfg.mailbox is None,
          "and those stay None rather than becoming empty strings")
    check(cfg.cert_path is None and cfg.cert_thumbprint is None,
          "no certificate is required or read when none is configured")

    # This is the requirement that keeps development unblocked while IT is slow;
    # if it ever regresses, every offline run starts failing on a tenant id.
    check(True, "-> development is not blocked waiting on a tenant id")

    # Not required is NOT the same as ignored: present values are still read.
    with env(GRAPH_CLIENT="mock", GRAPH_TENANT_ID="t", GRAPH_CLIENT_ID="c",
             GRAPH_MAILBOX="m@example.com"):
        cfg = GraphConfig.from_env(dotenv_path=None)
    check(cfg.tenant_id == "t" and cfg.mailbox == "m@example.com",
          "mock still READS the identifiers when they are present -- so repr stays "
          "honest and switching to real changes the checks, not the inputs")


def test_real_requires_everything() -> None:
    section("real mode validates everything at load time")
    pair = _real_pair()
    if not pair:
        check(False, "the real certificate pair is available for this test",
              "GRAPH_CERT_PATH / _PUBLIC_PATH not readable; skipping the real-mode cases")
        return
    key, cer, thumb = pair
    base = dict(GRAPH_CLIENT="real", GRAPH_CERT_PATH=key,
                GRAPH_CERT_PUBLIC_PATH=cer, GRAPH_CERT_THUMBPRINT=thumb)

    for missing in ("GRAPH_TENANT_ID", "GRAPH_CLIENT_ID", "GRAPH_MAILBOX"):
        values = dict(base, GRAPH_TENANT_ID="t", GRAPH_CLIENT_ID="c",
                      GRAPH_MAILBOX="m@example.com")
        values[missing] = ""
        with env(**values):
            expect_config_error(
                lambda: GraphConfig.from_env(dotenv_path=None),
                f"real with empty {missing} raises, naming it",
                (missing, "GRAPH_CLIENT=real"),
            )

    with env(**dict(base, GRAPH_TENANT_ID="t", GRAPH_CLIENT_ID="c",
                    GRAPH_MAILBOX="m@example.com")):
        cfg = GraphConfig.from_env(dotenv_path=None)
    check(not cfg.is_mock and cfg.client_kind == "real", "real loads when complete")
    check(cfg.cert_not_after is not None,
          "and the certificate's notAfter is read at LOAD time, not first use",
          str(cfg.cert_not_after))


def test_certificate_validation() -> None:
    section("certificate: parses, thumbprint matches, and key/cert are a pair")
    pair = _real_pair()
    if not pair:
        check(False, "the real certificate pair is available for this test", "skipping")
        return
    key, cer, thumb = pair

    with env(GRAPH_CLIENT="mock", GRAPH_CERT_PATH=key,
             GRAPH_CERT_PUBLIC_PATH=cer, GRAPH_CERT_THUMBPRINT=thumb):
        cfg = GraphConfig.from_env(dotenv_path=None)
    check(cfg.cert_thumbprint == thumb.replace(":", "").upper(),
          "the real pair validates and the thumbprint is normalised to upper hex")

    # Thumbprint mismatch -- the stale-.env case.
    wrong = ("A" * 40) if not thumb.upper().startswith("A") else ("B" * 40)
    with env(GRAPH_CLIENT="mock", GRAPH_CERT_PATH=key,
             GRAPH_CERT_PUBLIC_PATH=cer, GRAPH_CERT_THUMBPRINT=wrong):
        expect_config_error(
            lambda: GraphConfig.from_env(dotenv_path=None),
            "a thumbprint that does not match the certificate raises",
            ("GRAPH_CERT_THUMBPRINT", "does not match"),
        )

    # Malformed thumbprint, caught before the comparison so the message is about
    # the format rather than about the wrong certificate.
    # NOTE: an EMPTY thumbprint is a *missing* variable, not a malformed one --
    # `_require` catches it first and says so, which is the right message. It is
    # asserted separately below rather than lumped in here.
    for bad in ("deadbeef", "not-hex-at-all-not-hex-at-all-not-hex-xx", "A" * 39):
        with env(GRAPH_CLIENT="mock", GRAPH_CERT_PATH=key,
                 GRAPH_CERT_PUBLIC_PATH=cer, GRAPH_CERT_THUMBPRINT=bad):
            expect_config_error(
                lambda: GraphConfig.from_env(dotenv_path=None),
                f"malformed thumbprint {bad[:14]!r} raises about the FORMAT",
                ("GRAPH_CERT_THUMBPRINT", "40 hex"),
            )

    with env(GRAPH_CLIENT="mock", GRAPH_CERT_PATH=key,
             GRAPH_CERT_PUBLIC_PATH=cer, GRAPH_CERT_THUMBPRINT=""):
        expect_config_error(
            lambda: GraphConfig.from_env(dotenv_path=None),
            "an EMPTY thumbprint raises about being UNSET, not about the format",
            ("GRAPH_CERT_THUMBPRINT", "is not set"),
        )

    # Colons and lowercase are what the portal renders; both must be accepted.
    colonised = ":".join(thumb[i:i + 2] for i in range(0, len(thumb), 2)).lower()
    with env(GRAPH_CLIENT="mock", GRAPH_CERT_PATH=key,
             GRAPH_CERT_PUBLIC_PATH=cer, GRAPH_CERT_THUMBPRINT=colonised):
        cfg = GraphConfig.from_env(dotenv_path=None)
    check(cfg.cert_thumbprint == thumb.upper(),
          "a colon-separated lowercase thumbprint is accepted and normalised")

    # The key path pointing at the CERTIFICATE -- an easy mistake, since the two
    # variables sit next to each other.
    with env(GRAPH_CLIENT="mock", GRAPH_CERT_PATH=cer,
             GRAPH_CERT_PUBLIC_PATH=cer, GRAPH_CERT_THUMBPRINT=thumb):
        expect_config_error(
            lambda: GraphConfig.from_env(dotenv_path=None),
            "GRAPH_CERT_PATH pointing at the certificate raises",
            ("GRAPH_CERT_PATH", "private key"),
        )

    # A missing file names the variable rather than the OS error.
    with env(GRAPH_CLIENT="mock", GRAPH_CERT_PATH="does_not_exist.key",
             GRAPH_CERT_PUBLIC_PATH=cer, GRAPH_CERT_THUMBPRINT=thumb):
        expect_config_error(
            lambda: GraphConfig.from_env(dotenv_path=None),
            "a missing key file names GRAPH_CERT_PATH",
            ("GRAPH_CERT_PATH", "not a readable file"),
        )
    with env(GRAPH_CLIENT="real", GRAPH_CERT_PATH=key, GRAPH_CERT_PUBLIC_PATH="",
             GRAPH_CERT_THUMBPRINT=thumb, GRAPH_TENANT_ID="t",
             GRAPH_CLIENT_ID="c", GRAPH_MAILBOX="m@example.com"):
        expect_config_error(
            lambda: GraphConfig.from_env(dotenv_path=None),
            "a missing GRAPH_CERT_PUBLIC_PATH names itself",
            ("GRAPH_CERT_PUBLIC_PATH",),
        )

    check(config.CERT_EXPIRY_WARN_DAYS == 60,
          "the expiry warning window is 60 days", str(config.CERT_EXPIRY_WARN_DAYS))

    # GRAPH_CERT_KEY_ID is documentation only -- the Entra keyId, recorded in
    # `.env` so rotation knows which credential entry to remove, and read by
    # nothing. An unread variable must not be able to fail a load, or it stops
    # being documentation and becomes a trap.
    with env(GRAPH_CLIENT="mock", GRAPH_CERT_PATH=key,
             GRAPH_CERT_PUBLIC_PATH=cer, GRAPH_CERT_THUMBPRINT=thumb):
        os.environ["GRAPH_CERT_KEY_ID"] = "not-a-guid-and-obviously-garbage"
        try:
            cfg = GraphConfig.from_env(dotenv_path=None)
        finally:
            os.environ.pop("GRAPH_CERT_KEY_ID", None)
    check(cfg.client_kind == "mock",
          "a garbage GRAPH_CERT_KEY_ID trips NO validation -- it is unread")
    check("GRAPH_CERT_KEY_ID" not in Path(config.__file__).read_text(encoding="utf-8"),
          "and config.py never mentions it, so it cannot start being read by accident")
    check(not any("key_id" in f for f in GraphConfig.__dataclass_fields__),
          "GraphConfig has no field for it either")


def test_repr_leaks_nothing() -> None:
    section("repr/str carry no identifiers and no key material")
    pair = _real_pair()
    key, cer, thumb = pair if pair else (None, None, None)

    values = dict(GRAPH_CLIENT="real", GRAPH_TENANT_ID="11111111-2222-3333-4444-555555555555",
                  GRAPH_CLIENT_ID="66666666-7777-8888-9999-000000000000",
                  GRAPH_MAILBOX="shipments@straightdown.com")
    if pair:
        values.update(GRAPH_CERT_PATH=key, GRAPH_CERT_PUBLIC_PATH=cer,
                      GRAPH_CERT_THUMBPRINT=thumb)
    with env(**values):
        cfg = GraphConfig.from_env(dotenv_path=None) if pair else GraphConfig(
            client_kind="real", tenant_id=values["GRAPH_TENANT_ID"],
            client_id=values["GRAPH_CLIENT_ID"], mailbox=values["GRAPH_MAILBOX"],
            cert_thumbprint=(thumb or "A" * 40))

    for rendered, label in ((repr(cfg), "repr"), (str(cfg), "str"),
                            (f"{cfg}", "f-string"), (f"{cfg!r}", "f-string !r")):
        leaked = [
            name for name, secret in (
                ("tenant id", values["GRAPH_TENANT_ID"]),
                ("client id", values["GRAPH_CLIENT_ID"]),
                ("mailbox", values["GRAPH_MAILBOX"]),
            ) if secret and secret in rendered
        ]
        check(not leaked, f"{label} leaks no identifier",
              f"LEAKED {leaked}" if leaked else "clean")

    if pair:
        check(thumb.upper() not in repr(cfg) and thumb.lower() not in repr(cfg),
              "and not the thumbprint either")
        key_material = Path(key).read_text(encoding="utf-8")
        body = "".join(
            l for l in key_material.splitlines() if "BEGIN" not in l and "END" not in l
        )[:40]
        check(body and body not in repr(cfg), "and no key material")

    check("<set>" in repr(cfg) or "<unset>" in repr(cfg),
          "presence is reported instead of the value", repr(cfg)[:70])
    # A dataclass-generated repr would dump every field, so assert the default
    # was actually replaced rather than merely overridden somewhere.
    check(GraphConfig.__repr__ is not object.__repr__,
          "and __repr__ is the custom one, not the dataclass default")


def test_one_dotenv_loader() -> None:
    section("one .env loading path, not two")
    import netsuite_client

    source = Path(netsuite_client.__file__).read_text(encoding="utf-8")
    check("load_env_file" in source,
          "netsuite_client uses config.load_env_file rather than its own load_dotenv")
    check(source.count("from dotenv import load_dotenv") == 0,
          "and no longer imports load_dotenv directly",
          f"{source.count('from dotenv import load_dotenv')} import(s)")

    # Only config.py may call load_dotenv. claude_extractor loads a DIFFERENT
    # file (~/.po-agent/.env, the Anthropic key, deliberately outside this
    # folder), so it is listed explicitly rather than silently allowed.
    allowed = {"config.py", "claude_extractor.py"}
    offenders = [
        p.name for p in HERE.glob("*.py")
        if p.name not in allowed
        and "load_dotenv" in p.read_text(encoding="utf-8")
        and not p.name.startswith("test_")
    ]
    check(not offenders, "no other module loads a .env itself",
          f"offenders: {offenders}" if offenders else "none")


def test_no_credentials_in_tracked_files() -> None:
    section("repo-wide: nothing credential-shaped in a tracked file")

    listing = subprocess.run(
        ["git", "ls-files", "-z"], cwd=HERE, capture_output=True, check=True,
    ).stdout.decode("utf-8", "replace")
    tracked = [HERE / n for n in listing.split("\0") if n]
    check(len(tracked) > 20, "read the tracked file list", f"{len(tracked)} file(s)")

    patterns = {
        "GUID (tenant/client id)": re.compile(
            r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
            r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"),
        "PEM header": re.compile(
            r"-----BEGIN (?:RSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY-----"),
        "PEM certificate": re.compile(r"-----BEGIN CERTIFICATE-----"),
        "client secret assignment": re.compile(
            r"(?i)\b(client_secret|GRAPH_CLIENT_SECRET)\s*[=:]\s*\S+"),
    }
    #: Placeholders and this test's own regexes are not findings. Kept narrow:
    #: an all-zero GUID is a documented example, a real one is not.
    ignorable = re.compile(
        r"00000000-0000-0000-0000-000000000000"
        r"|xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
        r"|<your-tenant-id>",
        re.I,
    )

    findings: list[str] = []
    for path in tracked:
        if path.name == Path(__file__).name:
            continue  # this file necessarily contains the patterns it searches for
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue  # binary corpus documents; scanned by their own tooling
        for label, pattern in patterns.items():
            for match in pattern.finditer(text):
                if ignorable.search(match.group(0)):
                    continue
                line = text[: match.start()].count("\n") + 1
                findings.append(f"{path.name}:{line} [{label}]")

    check(not findings, "no tracked file contains a GUID, a PEM block or a client secret",
          "; ".join(findings[:6]) if findings else f"{len(tracked)} file(s) scanned")

    # And the two files that must never be tracked, verified by git rather than
    # by reading .gitignore -- the distinction that caught a real problem before.
    for name in (".env", ".env.bak"):
        tracked_now = subprocess.run(
            ["git", "ls-files", "--error-unmatch", name],
            cwd=HERE, capture_output=True,
        ).returncode == 0
        ignored = subprocess.run(
            ["git", "check-ignore", "-q", name], cwd=HERE, capture_output=True,
        ).returncode == 0
        check(not tracked_now and ignored, f"{name} is ignored and untracked",
              f"tracked={tracked_now} ignored={ignored}")

    check((HERE / ".env.example").is_file(), ".env.example exists and is the contract")
    example = (HERE / ".env.example").read_text(encoding="utf-8")
    documented = set(re.findall(r"^\s*#?\s*([A-Z][A-Z0-9_]*)=", example, re.M))
    for name in _GRAPH_VARS + ("GRAPH_CERT_KEY_ID",
                               "NS_ACCOUNT_ID", "NS_CLIENT_ID", "NS_CERTIFICATE_ID",
                               "NS_PRIVATE_KEY_PATH", "NS_JWT_ALGORITHM",
                               "NS_PRIVATE_KEY_PASSPHRASE", "NS_HTTP_TIMEOUT"):
        check(name in documented, f".env.example documents {name}")
    for name in ("ANTHROPIC_API_KEY", "PO_AGENT_DB_URL"):
        check(name in example,
              f"and mentions {name}, which lives elsewhere -- the contract is complete")



def test_redaction_is_structural_and_fails_closed() -> None:
    section("a connection string is masked by SHAPE, and never leaks on a bad URL")
    from dialect_target import _redacted

    SECRET = "Pa55w0rd-nobody-should-see"

    cases = (
        ("a normal URL",
         f"mssql+pyodbc://user:{SECRET}@host/db?driver=ODBC+Driver+18+for+SQL+Server"),
        ("a TRUNCATED URL with no @ at all",
         f"mssql+pyodbc://user:{SECRET}"),
        ("an unencoded @ inside the password",
         f"mssql+pyodbc://user:{SECRET}@more@host/db"),
        ("no query string",
         f"mssql+pyodbc://user:{SECRET}@host/db"),
    )
    for label, url in cases:
        out = _redacted(url)
        check(SECRET not in out, f"{label}: the password does not survive", out[:70])
        check("***" in out, f"{label}: and something is visibly masked", out[:70])

    # The truncated case is the one that matters, and it is the one an earlier
    # version got wrong: finding no `@`, it returned the string untouched, so a
    # half-written .env line printed its password in full inside an error message
    # that looked redacted. A malformed URL is precisely when this gets called.
    truncated = _redacted(f"mssql+pyodbc://user:{SECRET}")
    check(truncated == "mssql+pyodbc://user:***",
          "a truncated credential is masked to the END rather than given up on",
          truncated)

    # Failing closed must not mean masking things that are not secrets -- an
    # over-eager masker gets switched off, which is its own failure mode.
    keeps = (
        ("a port is not a password", "mssql+pyodbc://host:1433/db"),
        ("sqlite has no credential", "sqlite://"),
        ("in-memory sqlite", "sqlite:///:memory:"),
    )
    for label, url in keeps:
        check(_redacted(url) == url, f"{label}: left alone", _redacted(url))

    # THE POINT, asserted rather than only written down: the masker must work on a
    # secret it has never been told. A filter built from a known value is stale the
    # moment that value rotates -- it stops matching the new secret while carrying
    # the old one into every log line. See RUNBOOK section 8 lesson 23.
    unseen = "a-totally-different-secret-99"
    out = _redacted(f"mssql+pyodbc://admin:{unseen}@elsewhere.example/db")
    check(unseen not in out,
          "a password this function has never seen is masked just the same", out)
    check("admin" in out and "elsewhere.example" in out,
          "while the non-secret parts stay legible, or the error is useless", out)


def test_harness_refuses_to_run_as_dbo() -> None:
    section("the harness will not run connected as dbo (a server-level owner)")
    import dialect_target as dt

    class FakeEngine:
        """Answers SELECT USER_NAME(), SUSER_SNAME() as the given identity."""

        def __init__(self, user, login):
            self.row, self.disposed = (user, login), False

        def connect(self):
            engine = self

            class Conn:
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

                def execute(self, _sql):
                    return type("R", (), {"one": lambda _s: engine.row})()

            return Conn()

        def dispose(self):
            self.disposed = True

    admin = FakeEngine("dbo", "poagentadmin")
    try:
        dt._refuse_server_admin(admin)
        check(False, "dbo is refused", "NOT REFUSED")
    except dt.RunningAsServerAdmin as exc:
        check("'poagentadmin'" in str(exc) and "'dbo'" in str(exc) and admin.disposed,
              "connected as dbo: refused, naming the login and user it found, engine "
              "disposed before anything is dropped", str(exc)[:90])
    for user in ("po_agent_test_runner", "DBO_lookalike"):
        try:
            dt._refuse_server_admin(FakeEngine(user, user))
            check(True, f"a contained user ({user!r}) is allowed")
        except dt.RunningAsServerAdmin:
            check(False, f"a contained user ({user!r}) is allowed", "REFUSED")
    try:
        dt._refuse_server_admin(FakeEngine("DBO", "x"))
        check(False, "the check is not fooled by case", "NOT REFUSED")
    except dt.RunningAsServerAdmin:
        check(True, "the check is not fooled by case ('DBO')")

    # The teardown itself checks, so an engine built WITHOUT connect() -- the
    # migration tests use sc.connect(url) -- is refused before anything drops.
    server = FakeEngine("dbo", "poagentadmin")
    server.dialect = type("D", (), {"name": "mssql"})()
    server.began = False

    def begin():
        server.began = True
        raise AssertionError("a transaction was opened on a dbo connection")

    server.begin = begin
    try:
        dt._drop_everything(server)
        check(False, "_drop_everything refuses a dbo engine", "NOT REFUSED")
    except dt.RunningAsServerAdmin:
        check(not server.began, "_drop_everything refuses a dbo engine before opening any "
              "transaction, whatever built the engine")


def test_a_superseded_engine_raises_instead_of_reading_another_tests_schema() -> None:
    section("an engine from an earlier fresh_engine() cannot be used after a later one")
    from sqlalchemy import create_engine, text

    import dialect_target as dt

    # The mechanism, on two throwaway engines: a server target cannot be assumed
    # here, and the refusal itself is not dialect-specific.
    old, other = create_engine("sqlite://"), create_engine("sqlite://")
    with old.connect() as conn:
        check(conn.execute(text("SELECT 1")).scalar() == 1, "an engine works until retired")
    dt._retire(old)
    try:
        with old.connect():
            pass
        check(False, "a retired engine refuses to connect", "NOT REFUSED")
    except dt.SupersededEngine as exc:
        check("BEFORE" in str(exc), "a retired engine refuses to connect, saying what to do "
              "instead", str(exc)[:60])
    with other.connect() as conn:
        check(conn.execute(text("SELECT 1")).scalar() == 1,
              "and only that engine -- a guard that refused every engine would pass the "
              "half above")


def test_connection_retry_is_bounded_narrow_and_counted() -> None:
    section("the harness retries OPENING a connection: bounded, narrow, and counted")
    import dialect_target as dt

    class Dbapi(Exception):
        """Shaped like a pyodbc error: args[0] is the SQLSTATE."""

    def opener(failures, state):
        calls = []

        def open_connection():
            calls.append(1)
            if len(calls) <= failures:
                raise Dbapi(state, "simulated")
            return "connection"

        return open_connection, calls

    saved = dt.connect_retries
    try:
        dt.connect_retries = 0
        slept: list = []
        open_connection, calls = opener(2, "08001")
        check(dt._establish(open_connection, sleep=slept.append) == "connection",
              "a link that fails twice and then opens yields the connection")
        check(len(calls) == 3 and slept == list(dt.CONNECT_BACKOFF_SECONDS),
              "after backing off between attempts", f"{len(calls)} call(s), slept {slept}")
        check(dt.connect_retries == 2 and "2 connection attempt(s) FAILED" in dt.retry_summary(),
              "and BOTH retries are counted and reported -- never absorbed",
              dt.retry_summary()[:60])

        dt.connect_retries = 0
        open_connection, calls = opener(99, "08S01")
        try:
            dt._establish(open_connection, sleep=slept.append)
            check(False, "a link that stays down fails", "NO ERROR")
        except Dbapi:
            check(len(calls) == dt.CONNECT_ATTEMPTS,
                  "a link that stays down fails after a bounded number of attempts",
                  f"{len(calls)} call(s)")

        for label, state in (("a REFUSED login", "28000"), ("a deadlock", "40001"),
                             ("a constraint violation", "23000")):
            dt.connect_retries = 0
            open_connection, calls = opener(99, state)
            try:
                dt._establish(open_connection, sleep=slept.append)
                check(False, f"{label} is not retried", "NO ERROR")
            except Dbapi:
                check(len(calls) == 1 and dt.connect_retries == 0,
                      f"{label} is raised at once, not retried", f"{len(calls)} call(s)")

        check(dt.retry_summary() == "database link: 0 connection retries",
              "zero is said out loud, so the line's absence is never the signal")
    finally:
        dt.connect_retries = saved

    # NEVER inside a transaction: a statement failing on an ESTABLISHED connection
    # must reach the test. Proven on a real engine wired the way `connect()` wires it.
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import OperationalError

    engine = create_engine("sqlite://")
    opened: list = []
    real = dt._establish
    dt._establish = lambda fn, sleep=None: (opened.append(1), real(fn, sleep))[1]
    try:
        dt._retry_connection_establishment(engine)
        with engine.connect() as conn:
            check(conn.execute(text("SELECT 1")).scalar() == 1 and len(opened) == 1,
                  "the engine's connections are opened THROUGH the retry", f"{len(opened)}")
            try:
                conn.execute(text("SELECT * FROM no_such_table"))
                check(False, "a failing statement still fails", "NO ERROR")
            except OperationalError:
                check(len(opened) == 1,
                      "a statement that fails on an open connection is NOT retried and "
                      "opens nothing new", f"{len(opened)} open(s)")
    finally:
        dt._establish = real
        engine.dispose()


def test_a_test_is_rerun_only_for_the_link_bounded_and_counted() -> None:
    section("a whole test is re-run only when the LINK failed: bounded, and counted")
    from types import SimpleNamespace

    from sqlalchemy.exc import IntegrityError, OperationalError

    import dialect_target as dt

    class Dbapi(Exception):
        """Shaped like a pyodbc error: args[0] is the SQLSTATE."""

    # --- what counts as the link ------------------------------------------
    dropped = OperationalError("DROP TABLE x", (), Dbapi("08S01", "link failure"))
    try:
        try:
            raise Dbapi("08001", "login timeout")
        except Dbapi as inner:
            raise RuntimeError("wrapped by a caller") from inner
    except RuntimeError as exc:
        chained = exc
    def raised(build):
        try:
            build()
        except BaseException as exc:  # noqa: BLE001 -- capturing it is the point
            return exc
        raise AssertionError("nothing raised")

    def unreachable_from(state):
        def build():
            try:
                raise Dbapi(state, "simulated")
            except Dbapi as inner:
                raise dt.TargetUnreachable("could not be reached") from inner
        return raised(build)

    def assert_while_handling():
        try:
            raise Dbapi("08S01", "link failure")
        except Dbapi:
            assert 9 == 50  # noqa: PT017 -- an assertion with the link as its CONTEXT

    def pytest_fail_while_handling():
        import pytest

        try:
            raise Dbapi("08S01", "link failure")
        except Dbapi:
            pytest.fail("the test's own verdict")

    def other_error_while_handling():
        try:
            raise Dbapi("08S01", "link failure")
        except Dbapi:
            raise KeyError("unrelated")  # noqa: B904 -- implicit context is the case

    for label, exc, expected in (
            ("a link failure mid-statement, as SQLAlchemy wraps it", dropped, True),
            ("TargetUnreachable caused by a login TIMEOUT", unreachable_from("HYT00"), True),
            ("TargetUnreachable caused by a REFUSED login", unreachable_from("28000"), False),
            ("TargetUnreachable with no cause at all", dt.TargetUnreachable("down"), False),
            ("a login timeout re-raised FROM by other code", chained, True),
            ("an assert raised WHILE HANDLING a link failure",
             raised(assert_while_handling), False),
            ("pytest.fail() raised while handling a link failure",
             raised(pytest_fail_while_handling), False),
            ("an unrelated error raised while handling one (implicit context only)",
             raised(other_error_while_handling), False),
            ("an AssertionError", AssertionError("9 != 50"), False),
            ("a constraint violation",
             IntegrityError("INSERT", (), Dbapi("23000", "duplicate key")), False),
            ("a syntax error", OperationalError("SELECT", (), Dbapi("42000", "near '1'")), False),
            ("a superseded engine", dt.SupersededEngine("stale"), False)):
        check(dt.is_connection_class(exc) is expected,
              f"{label} is {'' if expected else 'NOT '}connection-class")

    # --- the loop -----------------------------------------------------------
    link = [SimpleNamespace(connection_failure=True)]
    clean = [SimpleNamespace(connection_failure=False)]

    def runner(outcomes):
        runs = []

        def run_once():
            runs.append(1)
            return outcomes[min(len(runs), len(outcomes)) - 1]

        return run_once, runs

    saved = dt.test_retries, list(dt.retried_tests)
    try:
        dt.test_retries, dt.retried_tests[:] = 0, []
        check(dt.rerun_summary() == "database link: 0 tests re-run",
              "zero re-runs is said out loud")

        slept: list = []
        run_once, runs = runner([link, clean])
        got = dt.run_test_with_retries("t.py::a", run_once, sleep=slept.append)
        check(got is clean and len(runs) == 2,
              "a test that lost the link once is run again, from the start",
              f"{len(runs)} run(s)")

        run_once, runs = runner([link])
        got = dt.run_test_with_retries("t.py::b", run_once, sleep=slept.append)
        check(len(runs) == dt.TEST_RETRIES + 1 and got is link,
              "a test that keeps losing it is re-run at most twice, then FAILS",
              f"{len(runs)} run(s)")

        run_once, runs = runner([clean])
        dt.run_test_with_retries("t.py::c", run_once, sleep=slept.append)
        check(len(runs) == 1, "a test that did not fail on the link runs once", f"{len(runs)}")

        check(dt.test_retries == 3 and dt.retried_tests == ["t.py::a", "t.py::b", "t.py::b"],
              "every re-run is counted against the test that needed it",
              f"{dt.test_retries}: {dt.retried_tests}")
        summary = dt.rerun_summary()
        check("3 test re-run(s)" in summary and "t.py::a x1" in summary
              and "t.py::b x2" in summary and "not a clean run" in summary,
              "and the summary names them and says the run was not clean", summary[:70])
    finally:
        dt.test_retries, dt.retried_tests[:] = saved

    # --- the REAL hook, end to end ------------------------------------------
    # The fakes above prove the loop; this proves conftest is wired to it. A real
    # pytest run over a probe file, with the target NAMED as a server so the hook
    # is live. Nothing connects: no `--mssql`, and the probe builds no engine.
    import os
    import re
    import subprocess
    import sys
    import tempfile
    import textwrap

    probe = textwrap.dedent('''
        from sqlalchemy.exc import OperationalError

        import dialect_target as dt

        RUNS = {}
        _results = []


        class Dbapi(Exception):
            pass


        def _ran(name):
            RUNS[name] = RUNS.get(name, 0) + 1
            return RUNS[name]


        def _link():
            return OperationalError("DROP TABLE x", (), Dbapi("08S01", "simulated"))


        def test_a_link_fails_once_then_passes():
            if _ran("once") == 1:
                raise _link()


        def test_b_link_fails_every_time():
            _ran("always")
            raise _link()


        def test_c_assertion_failure():
            _ran("assert")
            assert 9 == 50


        def test_d_recorded_check_false_then_link_drops():
            _ran("check")
            _results.append((False, "a check of the test's own", "9 != 50"))
            raise _link()


        def test_e_assert_while_handling_a_link_failure():
            _ran("handled")
            try:
                raise _link()
            except OperationalError:
                assert 9 == 50


        def test_z_report():
            print("RUN COUNTS:", sorted(RUNS.items()))
    ''')
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "test_rerun_probe.py"
        path.write_text(probe, encoding="utf-8")
        env = dict(os.environ)
        env[dt.TARGET_ENV] = "mssql+pyodbc://u:p@nonexistent.invalid/probe-test?driver=X"
        out = subprocess.run(
            [sys.executable, "-m", "pytest", "-p", "conftest", "--rootdir", str(HERE),
             "-q", "-s", "-p", "no:cacheprovider", str(path)],
            cwd=HERE, env=env, capture_output=True, text=True, timeout=180).stdout

    counts = re.search(r"RUN COUNTS: (.*)", out)
    check(bool(counts) and counts.group(1).strip() == str(
        [("always", 3), ("assert", 1), ("check", 1), ("handled", 1), ("once", 2)]),
          "under real pytest: the link-only failures are re-run (once -> 2 runs, always -> "
          "3), and an assert, a failed check() and an assert-while-handling run ONCE",
          counts.group(1).strip() if counts else out[-300:])
    check("4 failed, 2 passed" in out,
          "each test is reported once, by its LAST attempt -- discarded attempts add "
          "nothing to the totals", (re.findall(r"\d+ failed.*", out) or [out[-200:]])[-1])
    check("database link: 3 test re-run(s)" in out
          and "test_a_link_fails_once_then_passes x1" in out
          and "test_b_link_fails_every_time x2" in out
          and "database link: 0 connection retries" in out,
          "and BOTH counts are printed at the end, the connect-level zero included")


def test_harness_refuses_a_non_disposable_database() -> None:
    section("the harness will only point at a database named disposable")
    import os

    import dialect_target as dt

    saved = os.environ.get(dt.TARGET_ENV)
    try:
        # It DROPS EVERY TABLE on its target once per test. The only thing between
        # it and a database that matters is the name it was handed -- so the name
        # has to say so. Near-miss of 2026-09-23: this variable pointed at the
        # production database while the instruction said the test one.
        refused = (
            ("the production database", "mssql+pyodbc://u:p@h/sqldb-po-agent?driver=X"),
            ("a sqlite FILE", "sqlite:///po_agent.db"),
            ("a name with no suffix", "mssql+pyodbc://u:p@h/anything?driver=X"),
            ("a name merely CONTAINING test", "mssql+pyodbc://u:p@h/test-sqldb?driver=X"),
        )
        for label, url in refused:
            os.environ[dt.TARGET_ENV] = url
            try:
                dt.connect()
            except dt.NotADisposableDatabase as exc:
                check(dt.TARGET_ENV in str(exc),
                      f"refuses {label}, naming the variable it read", str(exc)[:60])
            except Exception as exc:  # noqa: BLE001 -- anything else is a miss
                check(False, f"refuses {label}", f"raised {type(exc).__name__} instead")
            else:
                check(False, f"refuses {label}", "NOT REFUSED")

        # A guard that refuses everything would pass the half above and be useless.
        allowed = (
            ("the real test database", "mssql+pyodbc://u:p@h/sqldb-po-agent-test?driver=X"),
            ("sqlite in memory", "sqlite://"),
            ("a -test sqlite file", "sqlite:///po_agent-test.db"),
        )
        for label, url in allowed:
            try:
                dt._require_disposable(url)
                check(True, f"allows {label}")
            except dt.NotADisposableDatabase:
                check(False, f"allows {label}", "WRONGLY REFUSED")

        # The refusal must happen BEFORE connecting: reaching the network would
        # already have proved the credentials work against something ring-fenced.
        os.environ[dt.TARGET_ENV] = "mssql+pyodbc://u:p@nonexistent.invalid/sqldb-po-agent?driver=X"
        try:
            dt.connect()
        except dt.NotADisposableDatabase:
            check(True, "and refuses BEFORE attempting any connection")
        except dt.TargetUnreachable:
            check(False, "and refuses BEFORE attempting any connection",
                  "it tried to connect first")
    finally:
        if saved is None:
            os.environ.pop(dt.TARGET_ENV, None)
        else:
            os.environ[dt.TARGET_ENV] = saved


def test_no_unquoted_reserved_identifiers_in_handwritten_sql() -> None:
    section("hand-written SQL must not name a reserved word unquoted")
    import ast
    import pathlib as _pl
    import re as _re

    import schema as _sc
    from sqlalchemy.dialects import mssql, sqlite

    here = _pl.Path(__file__).resolve().parent
    mssql_rw = mssql.dialect().identifier_preparer.reserved_words
    sqlite_rw = sqlite.dialect().identifier_preparer.reserved_words

    # Checkable precisely because the identifier set is OURS and finite: every
    # table, column, index, constraint and view this schema declares. No SQL
    # parsing required, and no false positives from SELECT/FROM/WHERE, which are
    # reserved words that are legitimately keywords.
    idents = set()
    for tbl in _sc.metadata.tables.values():
        idents.add(tbl.name)
        idents.update(c.name for c in tbl.columns)
        idents.update(i.name for i in tbl.indexes)
        idents.update(k.name for k in tbl.constraints if k.name)
    for name, _ddl in _sc.VIEWS:
        idents.add(name)

    risky = {i for i in idents if i.lower() in mssql_rw or i.lower() in sqlite_rw}
    check(bool(risky), "the schema has at least one reserved identifier to check for",
          str(sorted(risky)))
    check("trigger" in risky,
          "'trigger' among them -- reserved in BOTH dialects", str(sorted(risky)))

    # WIDENED 2026-09-23. The first version scanned only `sa.text(...)` calls and
    # module-level SQL constants inside `migrations/`, plus `schema.VIEWS`. It
    # reported clean -- and the suite then failed on SQL Server with the SAME
    # error, from `test_schema.py`, which the scan never looked at. A detector
    # with an unmapped blind spot is worse than none: it converts "not checked"
    # into "checked and clean".
    #
    # COVERED NOW: every .py file in the project, every string literal that looks
    # like SQL, wherever it appears -- migrations, tests, application modules,
    # scripts -- plus `schema.VIEWS`.
    # STILL NOT COVERED, stated rather than left to be discovered:
    #   * SQL assembled at run time from variables (only literal text is visible
    #     to a static scan);
    #   * the interpolated parts of f-strings, whose literal segments ARE scanned;
    #   * SQL that never appears in this repository at all.
    sources = []
    for f in sorted(here.rglob("*.py")):
        if ".venv" in f.parts or "__pycache__" in f.parts:
            continue
        try:
            tree = ast.parse(f.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        rel = str(f.relative_to(here))
        for node in ast.walk(tree):
            lit = None
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                lit = node.value
            elif isinstance(node, ast.JoinedStr):
                lit = "".join(v.value for v in node.values
                              if isinstance(v, ast.Constant) and isinstance(v.value, str))
            if not lit:
                continue
            # Looks like SQL: contains a statement keyword as a whole word.
            if _re.search(r"\b(SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|DROP)\b",
                          lit, _re.I):
                sources.append((rel, lit))
    for name, ddl in _sc.VIEWS:
        sources.append((f"schema.VIEWS:{name}", ddl))

    check(len(sources) > 60, "found the hand-written SQL to scan",
          f"{len(sources)} fragments across the whole repo, not just migrations")

    hits = []
    for origin, sql in sources:
        for name in risky:
            # bare word: not [name], not "name", not a.name
            if _re.search(rf'(?<![\[\"\w.]){_re.escape(name)}(?![\]\"\w])', sql):
                hits.append(f"{origin}:{name}")
    check(not hits,
          "no reserved identifier appears unquoted in any hand-written SQL",
          str(hits) if hits else "clean")

    # WHY: migration 0004 wrote `INSERT INTO change_state_transitions (..., trigger,
    # ...)` as raw sa.text() and could not run on SQL Server at all -- "Incorrect
    # syntax near the keyword 'trigger'". It survived for weeks because SQLite's
    # parser accepts a keyword as a column name in an unambiguous position. Core
    # would have quoted it; dropping to raw SQL declined that service silently.
    check(True, "(RUNBOOK section 8: raw SQL declines every service the library provides)")


#: Every place a TEST builds a database engine without going through
#: `dialect_target.fresh_engine()`, and why that is right for it. A test that
#: builds its own engine has left the dialect switch, and nothing says so: until
#: 2026-10-12 `test_poller.py` and `test_review_app.py` did, and 29 of 177 tests
#: reported green under `--mssql` without reaching the server. The switch is
#: opt-in, so it can only list who opted in; this is the list of who opted OUT.
ENGINES_BUILT_OUTSIDE_THE_HARNESS = {
    ("test_config.py", "test_a_superseded_engine_raises_instead_of_reading_another_tests_schema"):
        "tests the retire mechanism itself, on throwaway engines; no schema, no dialect",
    ("test_config.py", "test_connection_retry_is_bounded_narrow_and_counted"):
        "tests the retry wiring itself, on a throwaway engine; no schema, no dialect",
    ("test_schema.py", "test_migration_seed_matches_schema"):
        "builds from dialect_target.migration_url(), so it DOES follow the switch (but "
        "gets no connection retry); Alembic must build the schema, which "
        "fresh_engine() would pre-empt",
    ("test_schema.py", "test_migration_round_trip"):
        "builds from dialect_target.migration_url(), so it DOES follow the switch (but "
        "gets no connection retry); Alembic must build the schema, which "
        "fresh_engine() would pre-empt",
    ("test_schema.py", "test_0018_downgrade_refuses_an_unprocessable_message"):
        "builds from dialect_target.migration_url(), so it DOES follow the switch (but "
        "gets no connection retry); it drives Alembic up and down, which needs a "
        "database Alembic built, not one fresh_engine() pre-empts",
    ("test_schema.py", "test_0019_downgrade_refuses_an_open_write"):
        "builds from dialect_target.migration_url(), so it DOES follow the switch (but "
        "gets no connection retry); it drives Alembic up and down, which needs a "
        "database Alembic built, not one fresh_engine() pre-empts",
}


def _project_sources():
    import ast
    import pathlib as _pl

    here = _pl.Path(__file__).resolve().parent
    for f in sorted(here.rglob("*.py")):
        if ".venv" in f.parts or "__pycache__" in f.parts:
            continue
        try:
            yield f.relative_to(here), ast.parse(f.read_text(encoding="utf-8"))
        except SyntaxError:
            continue


def test_no_test_builds_its_own_engine_unannounced() -> None:
    section("a test that leaves the dialect switch has to be on the list, with a reason")
    import ast

    found = set()
    for rel, tree in _project_sources():
        if not rel.name.startswith("test_") or len(rel.parts) != 1:
            continue
        # Helpers and classes too, not only `test_*` functions: the two files that
        # opted out did it in a `fresh_db()` helper and a fixture class.
        for func in (n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))):
            for node in ast.walk(func):
                if not isinstance(node, ast.Call):
                    continue
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
                owner = fn.value.id if (isinstance(fn, ast.Attribute)
                                        and isinstance(fn.value, ast.Name)) else ""
                if name == "create_engine" or (
                        name == "connect" and owner in ("sc", "_sc", "schema", "sqlite3")):
                    found.add((rel.name, func.name))

    unannounced = sorted(found - set(ENGINES_BUILT_OUTSIDE_THE_HARNESS))
    check(not unannounced,
          "every engine a test builds for itself is listed, with why it may skip the switch",
          str(unannounced) if unannounced else f"{len(found)} listed")
    stale = sorted(set(ENGINES_BUILT_OUTSIDE_THE_HARNESS) - found)
    check(not stale, "and the list names nothing that no longer does it", str(stale))
    check(len(found) >= 4, "the scan finds the cases known to exist -- it can fail",
          str(sorted(found)))


def test_no_boolean_is_comparison_in_queries() -> None:
    section("`.is_(True)` renders `IS 1`: valid on SQLite, a syntax error on SQL Server")
    import ast

    hits, calls = [], 0
    for rel, tree in _project_sources():
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("is_", "is_not", "isnot") and len(node.args) == 1):
                calls += 1
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, bool):
                    hits.append(f"{rel}:{node.lineno}")
    check(calls > 5, "the scan sees this project's `.is_()` / `.is_not()` calls", str(calls))
    # WHY: `review_app.data.load_po` filtered on `is_open.is_(True)`, and every PO
    # page raised "Incorrect syntax near '1'" on SQL Server. The rule was already
    # written down, as a comment in test_schema.py, and was reintroduced anyway.
    check(not hits, "none compares a column to True/False with IS -- use `== True`",
          str(hits) if hits else "clean")


def main() -> int:
    print("=" * 78)
    print("CONFIGURATION TESTS")
    print("=" * 78)
    REGISTERED = (
        test_graph_client_never_defaults,
        test_mock_needs_no_credentials,
        test_real_requires_everything,
        test_certificate_validation,
        test_repr_leaks_nothing,
        test_one_dotenv_loader,
        test_no_credentials_in_tracked_files,
        test_redaction_is_structural_and_fails_closed,
        test_harness_refuses_to_run_as_dbo,
        test_a_superseded_engine_raises_instead_of_reading_another_tests_schema,
        test_connection_retry_is_bounded_narrow_and_counted,
        test_a_test_is_rerun_only_for_the_link_bounded_and_counted,
        test_harness_refuses_a_non_disposable_database,
        test_no_unquoted_reserved_identifiers_in_handwritten_sql,
        test_no_test_builds_its_own_engine_unannounced,
        test_no_boolean_is_comparison_in_queries,
    )

    # A test registered twice runs twice and its checks are counted twice. That
    # is how this suite reported 115 for 105 distinct checks until a pytest run,
    # which collects each function once, disagreed with the script (RUNBOOK
    # section 8 lessons 18 and 19). Cheap to assert, so the class cannot recur.
    dupes = sorted({f.__name__ for f in REGISTERED if REGISTERED.count(f) > 1})
    check(not dupes, "no test is registered more than once", str(dupes or "none"))

    for fn in REGISTERED:
        try:
            fn()
        except Exception:  # noqa: BLE001
            print()
            traceback.print_exc()
            _results.append((False, f"{fn.__name__} crashed", ""))

    passed = sum(1 for ok, _n, _d in _results if ok)
    failed = [n for ok, n, _d in _results if not ok]
    print()
    print("=" * 78)
    print(f"{passed}/{len(_results)} checks passed")
    for name in failed:
        print(f"  FAILED: {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
