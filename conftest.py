"""
Pytest wiring for this project.

Why this file exists
--------------------
`test_parsing.py` was written as a standalone argparse script
(`python test_parsing.py --live`), not as a pytest module. Every one of its 45
test functions takes a `tmp: Path` argument, which its own `main()` supplies by
hand. Pytest has no fixture called `tmp` -- the builtin is `tmp_path` -- so when
pytest collected the file it errored all 45 tests at setup with
"fixture 'tmp' not found".

Those errors were invisible for a long time because nobody ran `pytest` on the
folder; the file was only ever run directly as a script. The result was 4,000+
lines that looked like a test suite, and were treated as one, while contributing
nothing to any automated check.

This file bridges the two: it supplies `tmp`, registers the `--live` flag the
script already understood, and skips the API-calling tests unless you ask for
them. `python test_parsing.py --live` still works exactly as before.
"""

from pathlib import Path

import pytest


def pytest_addoption(parser):
    parser.addoption(
        "--live",
        action="store_true",
        default=False,
        help="also run tests that make real Anthropic API calls (costs tokens)",
    )
    parser.addoption(
        "--mssql",
        action="store_true",
        default=False,
        help=(
            "require this run to be against SQL Server rather than SQLite. Reads the "
            "connection string from PO_AGENT_TEST_DB_URL and FAILS if it is unset -- "
            "see dialect_target"
        ),
    )


def _isolate_unrecorded_writes_file() -> None:
    """
    Point the unrecorded-writes file (config.UNRECORDED_WRITES_ENV) at a temp file
    for the whole session, unconditionally. Tests break recording on purpose, and
    an entry in the REAL file puts a banner on the review app saying a write
    reached NetSuite with no record -- a false alarm about production data. That
    happened once, on 2026-11-02, before this existed.
    """
    import os
    import tempfile

    from config import UNRECORDED_WRITES_ENV

    os.environ[UNRECORDED_WRITES_ENV] = str(
        Path(tempfile.mkdtemp(prefix="po-agent-test-")) / "unrecorded-writes.jsonl")

    # The same for the attachment store (attachment_store.STORE_ENV, 2026-12-07): a
    # test that forgets to pass its store falls back to this empty temp folder --
    # never to the real attachments beside the keys, and never to a container URL
    # a developer's shell happened to have set.
    from attachment_store import STORE_ENV

    os.environ[STORE_ENV] = tempfile.mkdtemp(prefix="po-agent-test-store-")


def _no_live_netsuite() -> None:
    """
    Make the write path's default client one it REFUSES, for the whole session.

    The write worker calls `write_po_batch` without a client unless a test passes
    one, which builds a live client from `.env` -- the sandbox. A test that
    approves, through the review app's dispatcher, must never write there. A stand-in with no config is refused by
    `write_path._account_refusal` before any request; a test that wants writes
    installs a fake NetSuite as `write_path._live` and puts this back after.
    """
    import write_path

    write_path._live = NO_LIVE_NETSUITE


#: The stand-in `write_path._live` for tests: no config, so every write is refused
#: before anything is sent. Tests restore it after installing a fake.
import types as _types  # noqa: E402

NO_LIVE_NETSUITE = _types.SimpleNamespace(config=None)


def pytest_configure(config):
    """
    `--mssql` asserts the dual-dialect run is real; it does not arrange one.

    The connection string lives in `PO_AGENT_TEST_DB_URL` and nowhere else, so no
    credential is ever written into this repo. The flag exists because the
    environment variable ALONE has a silent failure mode: forget to set it and the
    suite runs happily on SQLite and reports the same green, which is precisely
    the run you did not want (RUNBOOK section 8 lesson 18). Passing `--mssql` turns
    "I meant to test the production dialect" into something that can fail.
    """
    _isolate_unrecorded_writes_file()
    _no_live_netsuite()
    if not config.getoption("--mssql"):
        # Deliberately do NOT read `.env` here. The connection string lives there,
        # so loading it unconditionally would put PO_AGENT_TEST_DB_URL in the
        # environment of EVERY run and quietly move the default loop onto Azure --
        # ~85 schema teardowns over the network on every `pytest -q`. SQLite stays
        # the default precisely because a slow loop is a loop people stop running.
        return

    # `--mssql` is the explicit request, so now the file is read. Other entry
    # points call `config.load_env_file` themselves; pytest is the one caller that
    # never did, which made `--mssql` refuse a correctly-configured machine on the
    # grounds that the variable was "unset" when it had simply never been read.
    from config import load_env_file

    load_env_file(".env")

    import dialect_target as dt_target

    if dt_target.is_sqlite():
        raise pytest.UsageError(
            "--mssql was passed but PO_AGENT_TEST_DB_URL is unset or points at SQLite, "
            f"so this run would have used {dt_target.target_url()!r} and proved nothing "
            "about the deployment dialect.\n"
            "Set it first, e.g.\n"
            "  set PO_AGENT_TEST_DB_URL=mssql+pyodbc://po_agent_test_runner:<pw>"
            "@sql-po-agent-prod.database.windows.net/sqldb-po-agent-test"
            "?driver=ODBC+Driver+18+for+SQL+Server\n"
            "as a contained user of the test database -- never the server admin.\n"
            "See CLAUDE.md, 'Dual-dialect runs'."
        )
    # Fail here, once, rather than inside the first test that opens a connection --
    # and as a UsageError, so pytest prints the message instead of an INTERNALERROR
    # traceback that buries it.
    try:
        dt_target.connect().dispose()
    except (dt_target.TargetUnreachable, dt_target.RunningAsServerAdmin) as exc:
        # RunningAsServerAdmin: the suite refuses to run as dbo, naming who it found.
        raise pytest.UsageError(str(exc)) from exc


def pytest_report_header(config):
    """Name the target at the top of every run, so a green run is attributable."""
    import dialect_target as dt_target

    return dt_target.describe()


def pytest_terminal_summary(terminalreporter):
    """
    Say how many connection attempts were retried, on every server run.

    Printed when the count is zero too: a line that only appears when something
    went wrong is a line nobody notices the absence of.
    """
    import dialect_target as dt_target

    if not dt_target.is_sqlite():
        terminalreporter.write_line(dt_target.retry_summary())
        terminalreporter.write_line(dt_target.rerun_summary())


def pytest_runtest_protocol(item, nextitem):
    """
    On a server target, re-run a test that failed on the LINK -- from the start.

    Only connection-class failures (`pytest_runtest_makereport` below decides,
    and an assertion failure never qualifies), at most `TEST_RETRIES` times, and
    every re-run is counted and named in the terminal summary. Only the last
    attempt is reported, so a test is counted once. SQLite runs are untouched:
    there is no link to fail.
    """
    import dialect_target as dt_target

    if dt_target.is_sqlite():
        return None

    from _pytest.runner import runtestprotocol

    item.ihook.pytest_runtest_logstart(nodeid=item.nodeid, location=item.location)
    reports = dt_target.run_test_with_retries(
        item.nodeid, lambda: runtestprotocol(item, nextitem=nextitem, log=False))
    for report in reports:
        item.ihook.pytest_runtest_logreport(report=report)
    item.ihook.pytest_runtest_logfinish(nodeid=item.nodeid, location=item.location)
    return True


@pytest.fixture
def tmp(tmp_path: Path) -> Path:
    """Alias for pytest's tmp_path, matching test_parsing.py's parameter name."""
    return tmp_path


def pytest_collection_modifyitems(config, items):
    """Live tests hit the Anthropic API and cost money. Opt in explicitly."""
    if config.getoption("--live"):
        return
    skip_live = pytest.mark.skip(reason="live API test; pass --live to run")
    for item in items:
        if item.name.startswith("test_live"):
            item.add_marker(skip_live)


# ---------------------------------------------------------------------------
# The gate that makes a pytest run mean something
# ---------------------------------------------------------------------------
#
# WHY THIS EXISTS. Every suite here records assertions through a `check()` that
# appends to a module-level `_results` and PRINTS -- it never raises:
#
#     def check(ok, name, detail=""):
#         _results.append((bool(ok), name, detail))
#         print(f"  [{'PASS' if ok else 'FAIL'}] {name}" ...)
#
# Each script's `main()` is what reads `_results` and exits non-zero. Under
# pytest `main()` never runs, so a test function that records fifty failing
# checks still returns normally and pytest marks it passed. Before this fixture,
# `87 passed` meant "93 functions ran without raising" -- the 1,189 individual
# assertions could not fail a pytest run at all. A gate that cannot fail is
# worse than no gate: it manufactures confidence instead of withholding it
# (RUNBOOK section 8 lesson 18).
#
# WHY NOT FIX IT IN THE SUITES. Two rejected alternatives, both worse:
#
#   - Make `check()` raise. That would destroy the property that makes these
#     scripts worth running: they collect EVERY failure and report them
#     together. You want to see fifty failures at once, not the first one.
#   - Add an assert at the end of each test function. That is 93 chances to
#     forget, and the 94th test written next month would not have one. A gate
#     you have to remember to attach is a gate that eventually is not attached.
#
# An autouse fixture applies to every test in the session, including tests that
# do not exist yet, which is the only version of this that stays true.


@pytest.fixture(autouse=True)
def _enforce_check_results(request):
    """
    Bracket each test so only the checks IT ran can be held against it.

    Records where the module's `_results` stood at setup; the verdict itself is
    passed in `pytest_runtest_makereport` below. Modules with no `_results` are
    left entirely alone rather than erroring -- a future test file that does not
    use this pattern must not be broken by the fixture that exists to serve the
    ones that do.
    """
    results = getattr(request.module, "_results", None)
    if isinstance(results, list):
        request.node._check_start = len(results)
    yield


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """
    Turn recorded-but-unraised check failures into a real test FAILURE.

    **Why not simply fail in the fixture's teardown.** That was the first
    version, and it reports as `ERROR at teardown of test_x` while the test
    itself still counts in the `passed` tally -- `4 passed, 1 error`. The exit
    code is non-zero, so it is not silent, but the headline number says the test
    passed when it did not. Re-introducing a misleading green while removing one
    is not a fix. Judging at the end of the CALL phase, where `_results` is
    already fully populated, makes it an honest `1 failed`.
    """
    outcome = yield
    report = outcome.get_result()

    # Is this failure the link? Decided here because this is where the exception
    # is still in hand. Setup counts too: `fresh_engine()` is usually called in
    # the test body, but a fixture that opens a connection fails in setup.
    if report.when in ("setup", "call") and report.failed and call.excinfo is not None:
        import dialect_target as dt_target

        report.connection_failure = dt_target.is_connection_class(call.excinfo.value)

    if report.when != "call":
        return

    results = getattr(item.module, "_results", None)
    start = getattr(item, "_check_start", None)
    if not isinstance(results, list) or start is None:
        return

    # A test may clear `_results` itself (the live suites do when re-run in a
    # loop). If the list is shorter than where we started, the bracket is
    # meaningless -- inspect everything present rather than nothing.
    window = results[start:] if len(results) >= start else results
    failed = [entry for entry in window if not entry[0]]
    if not failed:
        return

    # A check of the test's own recorded FALSE: that is an assertion failure, and
    # an assertion failure is never retried -- even if the link dropped later in
    # the same test.
    report.connection_failure = False

    lines = [f"{len(failed)} of {len(window)} check(s) recorded FALSE in {item.name}:"]
    for entry in failed:
        name = entry[1] if len(entry) > 1 else "<unnamed>"
        detail = entry[2] if len(entry) > 2 else ""
        lines.append(f"  - {name}" + (f"  --  {detail}" if detail else ""))
    message = "\n".join(lines)

    if report.passed:
        report.outcome = "failed"
        report.longrepr = message
    elif report.failed:
        # The test also raised. Keep the traceback and append what was recorded.
        report.longrepr = f"{report.longrepr}\n\n{message}"
