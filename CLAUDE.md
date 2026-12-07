# PO Update Automation — Project Context for Claude Code

This file is the entry point for Claude Code. Everything in this folder came out
of a planning/scoping session in Cowork — read this first, then pull in the
other docs as needed.

**Production NetSuite (account `1321665`) has been READ and has NEVER been
WRITTEN TO** (as of 2026-11-18; this replaces "nothing here has touched
production data", which stopped being true).
- **Read:** GET only, POs 1624, 1650, 1657, 1662, 1704, 1720, 1721 and 1725, to
  grade the tool against production and check staged proposals. 1624, 1662,
  1720, 1721 and 1725 are recorded in RUNBOOK §8 lesson 31, §11 and §12 item 4.
  1650, 1657 and 1704 are per Kiko, 2026-11-18.
- **Never written.** Every write so far went to Sandbox 2 (`1321665-sb2`): the
  Phase 1 write/verify/revert tests, the 2026-11-02 timing runs and the
  2026-11-09 rehearsal's 17 lines. **This is the half that matters at cutover:**
  the first production write will be the first one ever, and RUNBOOK §12
  governs it. Two things refuse it today. The production role's Purchase Order
  permission is View, as reported on 2026-10-21 and not re-read since. And
  `write_path` refuses production unless `PO_AGENT_ALLOW_PRODUCTION_WRITES`
  names the account, which `.env` does not set.

The 2026-08-04 planning session's NetSuite work used a temporary CFO-role
workaround in the Cowork chat, against the sandbox. The standalone build uses
the least-privilege role instead (see "Current blockers" below, item 1).

## What this project is

Paula (Straight Down's supply chain manager) enters POs into NetSuite when
they're placed. Vendors later send shipping update emails (packing slip Excel
+ shipping advice PDF) with the real final quantities and dates, once goods
actually ship. Today she manually re-enters that into NetSuite, at the PO
item-line level: **Quantity, Expected Receipt Date, Override Expected Receipt
Date, Updated Receipt Date**.

The goal: parse those vendor documents automatically, match them to the right
NetSuite PO lines, stage the proposed changes, and only write to NetSuite after
a human (Paula) approves. Ideally triggered by her forwarding/receiving the
vendor email, not by manually uploading files somewhere.

**Read `PO-Update-Automation-Architecture.md` in full before writing any code.**
It covers the two architecture options considered (Cowork-native vs. a
standalone Anthropic-API service), why the standalone service is recommended,
the component breakdown, data model, and — critically — a section of NetSuite
OAuth/role gotchas discovered the hard way this session (§6). Skipping that
section will likely mean re-deriving the same NetSuite auth problems.

**Read `PO-Update-Automation-Build-Plan.md`** for the phased build order,
timeline/cost estimates, and known risks. Build in that phase order — Phase 1
(NetSuite POC) confirms the last open piece of the write-path (that the actual
least-privilege "PO Update" role, not just CFO, can perform the sublist edits
already proven to work mechanically — see architecture doc §6) before
anything else depends on it.

## Files in this folder

| File | What it is |
|---|---|
| `CLAUDE.md` | This file |
| `PO-Update-Automation-Architecture.md` | System design, both architecture options, recommendation, data model, NetSuite integration notes |
| `PO-Update-Automation-Build-Plan.md` | Phases, timeline, cost estimate, risks |
| `Claude-Code-Kickoff-Prompts.md` | Ready-to-paste prompts for Claude Code, one per build phase — use these in order, don't skip ahead |
| `parse_packing_slip.py` | **Validated reference implementation** — parses the Inprotex-format packing slip Excel + shipping advice PDF. Every line it extracts was hand-checked against the vendor's own summary email (100% match). Reuse this logic; don't re-derive it from scratch. |
| `netsuite_client.py` | Stub NetSuite client — defines the interface (`get_purchase_order`, `update_po_line`) the rest of the pipeline codes against. Method bodies are mocked/`NotImplementedError` pending M2M NetSuite access — swap in real REST calls here. Docstring has the confirmed field names/types and the CFO-vs-least-privilege-role caveat — read it before implementing. |
| `matcher.py` | Diff/staging logic — matches parsed vendor lines to NetSuite PO lines and computes proposed changes. Matching uses exact-match fields confirmed live against sandbox (`custcol_sd_tmpl_style`, `custcol_product_color.refName`, `custcol_product_size.refName` with size normalization) — no longer a display-name substring heuristic. The three business-logic questions are all resolved (see above); quantities ACCUMULATE as of 2026-09-16, and `_accumulated_quantity` is the function to read before touching quantity behaviour. |
| `demo_matcher.py` | Proves `matcher.py` works: mocks NetSuite's current state using a real example from Paula (PO 1662/M120246/TID showing S=12,M=71 in NetSuite vs. the real shipment's S=9,M=50) and confirms the diff engine catches it. **Since 2026-11-09 that example is a reduction the engine flags rather than proposes** (never below ordered, RUNBOOK §4), so the demo shows two flagged lines and no proposals. Lines with no mock NetSuite data correctly come back `NEEDS_ATTENTION` instead of being silently dropped — preserve that behavior in the real implementation; a matching miss on live PO data should never fail silently. |
| `0626建躍空運成衣 (SD-219國外)Invoice_Packing.xlsx` | Real sample vendor packing slip |
| `Shipping Advice 6128990769 建躍.pdf` | Real sample shipping advice |
| `Proposed_PO_Updates_SD-219.xlsx` | Example of what the human review step should show — a flat, readable diff table. Not a required format, just a reference for what "good" looks like. |

**Important:** the `.py` files above are prototypes proven against one real
document, written in a chat session, not production code. Treat the *logic*
as validated; feel free to rewrite the *implementation* (error handling,
structure, tests, packaging) to whatever standard you'd normally build to.

## Current blockers (as of 2026-08-04)

1. **RESOLVED 2026-08-04 — kept for history:** the Cowork NetSuite sandbox
   connector was initially blocked because the account's pre-built "Claude
   AI" integration record is scoped to a proprietary "NetSuite AI Connector
   Service" permission that isn't assignable to normal custom roles (full
   diagnosis in architecture doc §6). This was worked around mid-session by
   assigning Kiko's NetSuite user the CFO role for Cowork-chat purposes only.
   **The bigger question this raised — whether the real least-privilege "PO
   Update" role could perform the same write, not just CFO — is now also
   resolved.** Claude Code built the M2M/JWT-authenticated client and ran the
   same write/verify/revert test under the actual "PO Update" role: it
   passed, all four fields, no field-level restrictions. Phase 1's core exit
   criterion is met (see build plan Phase 1 and architecture doc §6).
2. **For the standalone build (recommended path), don't reuse the CFO role,
   the interactive OAuth flow, or the "Claude AI" integration record.**
   Create a *new* NetSuite Integration record using the **OAuth 2.0 Client
   Credentials (Machine-to-Machine) grant**, scoped to `REST WEB SERVICES`,
   tied to a dedicated least-privilege role. This sidesteps the whole
   interactive-browser-login problem — see architecture doc §6 for the exact
   role permissions already worked out (`Transactions > Purchase Order`:
   Edit, `Lists > Items`: View, `Lists > Vendors`: View,
   `Setup > REST Web Services`: Full, `Setup > Log in using OAuth 2.0 Access
   Tokens`: confirmed required just for the role to be selectable in
   NetSuite's M2M setup screen at all). Note "Web Services Only Role" has
   *opposite* recommendations depending on grant type — unchecked for the
   interactive flow, likely checked (but unverified) for M2M — see
   architecture doc §6, don't copy the interactive-flow setting blindly.
3. ~~**Outlook/M365 connector only has access to Kiko's mailbox, not Paula's**~~
   **RESOLVED 2026-09-09/14, and the answer was neither option listed here.**
   Paula's inbox was explicitly rejected as the target: `Mail.Read` is
   mailbox-level, not folder-level, so pointing an app-only permission at her
   account would expose her whole inbox. A dedicated **`shipments@` shared
   mailbox** was created instead, with app-only `Mail.Read` scoped to it alone.
   Scoping is **observed**, not asserted — `scripts/probe_graph_auth.py` reads
   that mailbox and is refused (`403 ErrorAccessDenied`) on a second one. The
   intake service is built and has run against it (build plan Phase 2).
4. ~~**NEW 2026-08-04 — blocks Phase 2's PO matching:** the "PO Update" role
   cannot perform REST collection/search queries.~~ **RESOLVED 2026-08-12.**
   The missing permission was **`Reports > SuiteAnalytics Workbook`**,
   confirmed by bisect as the sole cause; it gates every collection `GET`,
   every `?q=` filter and all SuiteQL, while by-id `GET`/`PATCH` is ungated.
   `Edit` is the only level the permission offers. The role is now **seven**
   permissions, not the five listed in item 2 above —
   `NETSUITE-M2M-SETUP.md` Step 2 carries the current set and is the file to
   follow when building the production role. PO-number resolution ran end to
   end on live mail on 2026-09-14: 5 of 5, including a zero-padded
   `0001725`.

## Open technical questions (validate early, don't assume)

- ~~Does NetSuite's standard REST Record API support editing Purchase Order
  item-line sublist fields directly, or is a SuiteScript RESTlet required?~~
  **Resolved 2026-08-04**, live-tested against sandbox PO 8489541 (PO# 1662):
  yes, standard REST API supports it directly, no RESTlet needed. Confirmed
  writable fields: `quantity` (number), `expectedReceiptDate` (ISO date
  string), `custcol_override_expected_receipt` (boolean, custom field),
  `custcol_sd_updatedreceiptdate` (ISO date string, custom field). Update by
  targeting a line's `line` number inside `item.items[]`. See architecture
  doc §6 for the full test detail (write, verify, revert).
- ~~Is style-color-size one NetSuite Item record per SKU, or one Item with
  matrix variants?~~ **Resolved** — confirmed one child Item record per SKU
  (`matrixType: "CHILD"`), with `custcol_product_color` / `custcol_product_size`
  as reference fields (match on `refName`, e.g. `"TID"`, `"S"`) rather than by
  parsing the item display name.
- **New:** NetSuite's canonical size labels are `2X`/`3X`, not `XXL`/`XXXL`
  like Inprotex's packing slip uses. `matcher.py` now normalizes this
  (`SIZE_ALIASES`) — extend that mapping if other vendors use different size
  labels.
- ~~How many vendors send these updates, and how similar are their spreadsheet
  layouts to Inprotex's?~~ **Answered by Paula: every vendor's packing slip is
  a completely different layout.** This means the Claude-assisted extractor
  (architecture doc §4.1) is the *primary* parsing path, not a fallback —
  `parse_packing_slip.py` is a fast/free special case for Inprotex only, and
  should not be treated as a template to replicate per vendor.
- ~~Confirmed shipment volume~~ **Answered by Paula: 10–20 emails/week.**
  Polling every 15–30 minutes is sufficient — do not build a real-time Graph
  webhook subscription for v1, it's unneeded complexity at this volume.
- ~~**Three business-logic questions still need Paula's input before Phase 3**~~
  **ALL RESOLVED.** (1) Which vendor date maps to the receipt fields — none;
  Paula sets the date herself, enforced structurally (no
  `proposed_*_date` field exists). (2) Does a second shipment replace or add
  — **ADD**, ruled 2026-09-16; the code replaced until then and was losing
  units silently. (3) A PO line missing from a packing slip — "not shipped
  yet", never cancelled; no record is created at all.
  **Paula's remaining Phase 3 rulings, also 2026-09-16:** approval is per PO,
  partial write failures retry per failed line with no rollback, and Paula is
  the sole approver with no delegation. Every Phase 3 requirement is now
  consolidated in `PO-Update-Automation-Phase3-Requirements.md`.

## Working agreement (from the planning session)

- **Sandbox first, always.** Don't point anything at the production NetSuite
  account until it's proven in sandbox.
- **Human review before every NetSuite write, permanently** — not a
  training-wheels step to be removed later. This was an explicit, deliberate
  decision, not a default to revisit without checking back in.

---

<!-- ===================================================================
     Added 2026-09-14. Everything above this line was written 2026-08-04
     and parts of it are now out of date - see "Staleness warning" below.
     =================================================================== -->

## Staleness warning - read before trusting anything above

The sections above describe the project as of **2026-08-04**. Several
statements in them are no longer true, and Claude Code weights this file more
heavily than the code it can read. Known drift, last reviewed 2026-11-18:

- The file-table entry for `netsuite_client.py` calls it a "stub" whose
  "method bodies are mocked/`NotImplementedError`". It is not. It is a
  1,541-line client making real REST calls, with zero `NotImplementedError`
  remaining.
- The file table lists only the Phase 0 prototypes. The repo now also contains
  `ingest.py`, `schema.py`, `extraction_schema.py`, `claude_extractor.py`,
  `document_parsers.py`, `attachment_classifier.py`, `size_vocabulary.py`,
  `canonical.py`, `config.py`, `carton_backing.py`, `dialect_target.py` and
  `conftest.py` (the dual-dialect test harness), `scripts/` (read-only probes:
  `probe_graph_auth.py`, `read_po_line_states.py`,
  `estimate_pre_existing_receipts.py`), alembic migrations 0001-0019 (0019,
  of 2026-11-30, is head as of 2026-11-30: the `po_writes` table, the Approve
  rework's write-started marker and expiring per-PO claim, with its link from
  `write_attempts.po_write_id`; used since 2026-12-07 by the Approve rework below),
  and twelve test modules. Since 2026-12-07, `attachment_store.py` (attachment
  bytes in a local folder or an Azure Blob container, one key layout; see the
  gotcha) and `test_attachment_store.py`. Since Phase 2
  closed on 2026-09-14 it also has the mailbox intake:
  `graph_client.py` (a four-method Graph interface with a mock and a real
  client), `poller.py` (the polling job and the content-addressed attachment
  store) and `extract_pending.py` (the ingest -> extraction driver, a separate
  command by design). Since 2026-09-30, `review_app/`: the Phase 3 review UI
  v1 (local FastAPI, 127.0.0.1, no auth; from 2026-11-02 Approve wrote to
  NetSuite through `write_po_batch` while she waited; since 2026-12-07 Approve
  records an unclaimed write request and returns at once, and the result page
  polls `/po/{id}/status`). Since 2026-12-07, the write runs apart from the
  request: `write_requests.py` (the `po_writes` rules as SQL, every "now" the
  database's clock), `write_worker.py` (claim, write, renew, finish; the thread
  dispatcher; the sweeper) and `serve_review.py` (runs the review app WITH writes
  and the sweeper; `python -m review_app` alone has no dispatcher, so no Approve).
  Since 2026-11-02, `write_path.py` (`write_po_batch`: one PO's approved
  quantities in one PATCH, re-read before and after, refusals returned, an
  attempt row per line; `write_approved_quantity` is its per-line fallback) and
  `test_write_path.py` -- wired to the review app's Approve on 2026-11-02.
- ~~"Nothing here has touched production data"~~ **Corrected 2026-11-18** at the
  top of this file. Production has been read (eight POs, GET only; three of
  the reads are per Kiko with no repo record) and has never been written to.
- For what is built and what is not, read RUNBOOK §2 (rewritten 2026-11-18)
  before this file's older sections.

**Rule: when a change makes a statement in this file untrue, fix the statement
in the same turn.** A wrong line here costs more than a missing one, because
every future session inherits it and trusts it over the source.

## Commands

The project venv is at `.venv` (Windows layout - `.venv\Scripts\`).

```
# runtime deps
.venv\Scripts\python -m pip install -r requirements.txt

# verification tooling (pytest, ruff) - REQUIRED for the hooks to do anything
.venv\Scripts\python -m pip install -r requirements-dev.txt

# full suite
.venv\Scripts\python -m pytest -q

# one module / one test
.venv\Scripts\python -m pytest test_parsing.py -q
.venv\Scripts\python -m pytest test_parsing.py::test_routing -q

# lint one file
.venv\Scripts\python -m ruff check <file>.py

# re-baseline the known-failure ratchet (deliberate, not routine)
.venv\Scripts\python .claude\hooks\verify_stop.py --write-baseline
```

Git note: `.git` is a gitfile pointing at `C:/dev/po-agent.git`, deliberately
outside the OneDrive tree so OneDrive does not corrupt the object store. Git
commands work normally from the project root.

## Definition of done

A change is not finished until all five hold. Do not report success before
then.

1. The file compiles and `ruff check` is clean on what you touched.
2. `pytest -q` introduces no failure that was not already in
   `.claude/known-failures.txt`.
3. The `code-reviewer` subagent has reviewed the diff and its blocking
   findings are resolved.
4. Any statement in `CLAUDE.md`, `RUNBOOK.md` or the architecture doc that
   this change made untrue has been corrected.
5. **SQL Server, per the testing policy (RUNBOOK §7, "Testing policy", Kiko
   2026-11-09).** A change in one of its categories - schema, migration, raw
   SQL, a statement-building line in a database module, or the connection
   harness - has had its AFFECTED test modules run with `--mssql`. Other
   changes need SQLite only. The full `--mssql` suite runs once before a
   branch merges, never during development. **A change touching an INDEX, a
   CONSTRAINT or a VIEW is run IN BOTH DIRECTIONS** on SQL Server - upgrade
   AND downgrade, via `test_schema.py` - not only the direction that runs on
   the way in. See "Dual-dialect runs" below.

   The "both directions" half is not belt-and-braces: three of the eight
   failures on the first real SQL Server run were downgrade-only, and they had
   survived because SQLite's batch mode rebuilds tables and never issues the
   raw DDL a downgrade contains. The forward path passed on both engines the
   whole time. `test_migration_round_trip` does upgrade -> downgrade -> upgrade
   and catches the category; under `--mssql` it does it on the server.

The PostToolUse and Stop hooks in `.claude/settings.json` enforce 1 and 2
automatically. 3, 4 and 5 you invoke.

### Dual-dialect runs

SQLite is the fast loop and stays the default. Azure SQL is what this deploys
on, and **a schema change that has never run against the deployment dialect is
untested against the thing it will run on**, however green the suite is. That is
not hypothetical: four filtered unique indexes compiled to FULL unique indexes on
a non-SQLite dialect for four migrations, silently, because SQLAlchemy ignores
dialect kwargs it does not recognise (RUNBOOK section 8 lesson 22).

The server target is the **Azure SQL test database, `sqldb-po-agent-test`**,
connected as a **contained user of that database only** -- never the server
admin. Both are enforced: the harness refuses a database not named `*-test`,
and refuses to run connected as `dbo` (the server admin is `dbo` in every
database on the server, production's included). RUNBOOK section 8 lesson 25.

**When to run it is decided by the testing policy (RUNBOOK §7), not case by
case:** only the affected test modules for a change in one of its categories,
and the full suite once before a branch merges. It takes ~30 minutes in full.

```
set PO_AGENT_TEST_DB_URL=mssql+pyodbc://po_agent_test_runner:<URL-encoded pw>@sql-po-agent-prod.database.windows.net/sqldb-po-agent-test?driver=ODBC+Driver+18+for+SQL+Server
rem affected modules only (policy categories A-E)
.venv\Scripts\python -m pytest -q --mssql test_schema.py test_ingest.py
rem full suite: once, before merging a branch
.venv\Scripts\python -m pytest -q --mssql
```

`--mssql` also reads `PO_AGENT_TEST_DB_URL` from `.env` when it is set there.

**SUPERSEDED 2026-10-01: the local Docker route** (`docker-compose.test.yml`).
It named its database `po_agent_test` and logged in as `sa`, and both guards
now refuse both. Reviving it would take a `*-test` database name AND a
non-`sa` login mapped to a user in that database -- more setup than the Azure
test database it was a stand-in for. Left in the repo, marked, not deleted.

`--mssql` does not arrange the run; it *asserts* one. Without
`PO_AGENT_TEST_DB_URL` set it fails rather than quietly running on SQLite,
because the silent version reports the same green as a real run. Unset the
variable to go back to SQLite.

## Test suite status

There is a backlog of pre-existing failures recorded in
`.claude/known-failures.txt`. The Stop hook ignores those and blocks only on
**new** failures, so a long-standing red test cannot trap a session in a loop.

That file is a ratchet. Delete lines from it as you fix them. Never add a line
to it to get a turn to pass - if a change breaks a test, fix the change.

## Gotchas log

Append one line here every time a bug is fixed that a future session could
plausibly reintroduce. Write them as instructions with the failure attached,
not as history - a rule without its failure mode gets rationalised away.

- Choose the Excel reader by **file signature, not extension**. `xlrd>=2.0`
  reads `.xls` only and `openpyxl` reads `.xlsx` only; Tainan's packing list
  is a genuine `.xls` and is that PO's only size-level source.
- A line that cannot be matched returns `NEEDS_ATTENTION`. Never drop, skip,
  or default it - a silent matching miss loses real shipment quantities.
- Match on the exact-match custom fields (`custcol_sd_tmpl_style`,
  `custcol_product_color.refName`, `custcol_product_size.refName` with size
  normalisation). Display-name substring matching was tried and rejected; do
  not reintroduce it.
- The PO Update role can read a PO by internal id but cannot run REST
  collection/search queries. Do not work around a `400 USER_ERROR` by widening
  the role - raise it instead.
- Pass the vendor's FILENAME alongside the bytes. Attachments are stored
  content-addressed, so the path is a SHA-256 and carries no signal; handing it
  to the classifier silently disabled every filename rule, including the
  inspection-report ban. `display_names` exists for this.
- `ClaudeExtractor.last_usage` ACCUMULATES for the life of the instance and is
  never reset. Take a delta across the parse boundary (`usage_delta`); copying
  it wholesale reports the run's running total as one document's cost.
- `NetSuiteClient(cfg)` binds a config to `account_id` and yields a silent MOCK
  client with no data. It raises now, and `config` is keyword-only - use
  `NetSuiteClient(config=cfg)`.
- A flag that only satisfies a guard is a no-op. `--from-beginning` never set
  the window, so with a watermark present it read from the watermark and hid a
  message. Assert a flag's EFFECT, not that it is accepted.
- **Quantities ACCUMULATE, and the base is OUR record, not NetSuite's
  `quantity`.** A second slip adds to what this tool last wrote. Reading the
  base back off the line is an echo (§8 lesson 13) and compounds its own
  errors; the base comes from `proposed_changes` in `WRITTEN` state joined to
  a `write_attempts` row that settles it: SUCCESS, ALREADY_PRESENT (below), or
  CONFIRMED (the line already held the approved figure; nothing sent).
  NetSuite's value is a consistency check
  only — where it disagrees, propose nothing and flag with both numbers.
- **Never backfill `write_attempts` to quiet the PRE_EXISTING_RECEIPT wave.**
  Writing "we wrote N" for a quantity this tool did not write fabricates the
  base every later accumulation on that line is computed from - wrong forever,
  compounding, and indistinguishable from a real write afterwards.
- **SuiteQL's `transactionLine` has no `isopen`, and `isclosed = 'F'` is NOT a
  substitute.** It counts every settled line ever received against; it
  overstated one real count by 56x. Narrow with SuiteQL, then confirm through
  `POLine.is_open` - the field the matcher actually branches on.
- **Redact structurally, never by literal.** Never build a filter from a secret's
  value (`sed s/<the password>/.../`) - the filter itself carries the plaintext
  into the shell history and the log, and it silently stops matching the moment
  the value rotates, so it fails OPEN while looking filtered. Mask by shape
  instead (`dialect_target._redacted`), or print
  `make_url(...).render_as_string(hide_password=True)`. Also: never pass a
  credential to a parser you are not sure about - `urlparse(url).port` raises a
  ValueError that QUOTES the password. RUNBOOK section 8 lesson 23.
- **The test harness only points at a database whose name ends in `-test`,** and
  alembic reads a DIFFERENT variable (`PO_AGENT_DB_URL`) from the harness
  (`PO_AGENT_TEST_DB_URL`). The harness DROPS EVERY TABLE once per database-backed test (~85 times a run
  since `test_poller.py` and `test_review_app.py` joined it on 2026-10-12); one
  variable serving both roles is set correctly for at most one of them. It was
  once found naming the production database while the instruction said test.
  No override - rename the database. RUNBOOK section 8 lesson 25.
  **`PO_AGENT_DB_URL` is deliberately UNSET in `.env`** (2026-10-14), so nothing
  reaches a real database by default. With it unset, the review app refuses to
  start unless given `--db`, and Alembic falls back to `alembic.ini`'s local
  `sqlite:///po_agent.db`, which its own guard then refuses without
  `PO_AGENT_MIGRATE_CONFIRM=po_agent.db`. To migrate Azure SQL by hand, set
  it for that ONE command. It will need setting at deployment, in the hosting
  environment's configuration rather than in `.env`.
  **Alembic has the same rule one layer down** (`migrations/env.py`, 2026-10-01):
  a hand-run `alembic upgrade`/`downgrade` refuses any non-`*-test` database
  unless `PO_AGENT_MIGRATE_CONFIRM` equals THAT database's name for the run
  (`sqldb-po-agent`, `po_agent.db`, a run file's name). No generic force flag.
  Set it for ONE command and clear it: left in a shell it re-authorises later runs.
  **The harness also refuses to run as `dbo`** (`dialect_target._refuse_server_admin`):
  connect as a contained user of the test database, never the server admin, or
  `--mssql` stops at startup naming the login it found.
  Name throwaway migration files `*-test.db` or they are refused too.
- **A migration that alters a table any VIEW depends on must DROP those views
  first and recreate them after.** Documented since 0002 and forgotten anyway,
  three times; now enforced by
  `test_migrations_touching_a_viewed_table_do_the_view_dance` rather than by a
  note. Symptom if you skip it: `error in view v_review_lines: no such table`.
- **Do NOT write a migration by analogy to the previous one.** 0009's SQLite
  branch is correctly a no-op (SQLite cannot represent VARCHAR vs NVARCHAR);
  0010's was not (SQLite records and reflects a LENGTH). Write down the property
  you are claiming both cases share - if that sentence is hard to write, the
  analogy is doing more work than it can carry. RUNBOOK section 8 lesson 29.
- **Classify an attachment ONCE per ingest, and pass that result on - never
  call `classify_attachments` a second time downstream.** The content check is
  a model call and is not deterministic. Two calls in one ingest (one deciding
  what was recorded, one what was parsed) disagreed on PO 1624 on 2026-09-23:
  44 lines parsed from a workbook the database recorded as EXCLUDED, every one
  with a NULL `source_sha256`. `ingest_shipment` passes its classification into
  `parse_shipment_email(classification=...)`, and a verdict stored on the
  `attachments` row (migration 0011, marked by `classifier_prompt_hash`) is
  replayed, not re-asked. `IngestInvariantError` now refuses the NULL-source
  shape outright; `test_classification_is_decided_once_and_replayed` fails on
  the two-call code.
- **The file gate is per-size content, not document type.**
  `usable_as_shipment_data` = opens, not banned, `has_size_breakdown`. A type
  check there threw away PO 1624's only size-level sheets because the WORKBOOK
  was typed commercial invoice while the classifier's own rationale described
  the packing sheets. Do not reintroduce `doc_type == PACKING_LIST` at file
  level; the per-SHEET test (`SectionClassification.is_shipment_data`) keeps
  its type check deliberately, and is what stops an invoice sheet being read.
  Only the primary's lines are proposed - an admitted second workbook is a
  cross-check, never a second proposal set.
- **A quantity row is shipment data only if cartons in the same document back
  it** (Paula, 2026-09-23; `carton_backing.py`). PO 1624's slip printed a
  carton-backed row, an order row and a row of goods going LATER, and the tool
  proposed two of the three as this shipment. Never implement this by matching
  labels ("By Sea", "ORDER", "sub total") - the next vendor words it
  differently; the test is grid arithmetic. Three outcomes: BACKED (kept),
  UNBACKED (removed, named in a `NOT SHIPMENT DATA` warning), UNVERIFIABLE
  (PDF, no carton rows, row-less hint - KEPT and flagged, never dropped).
  A "weak" carton row (total + count, per-carton figure wrong) exists because
  511/533 has a vendor typo that strict-only turned into five dropped lines.
  **The weak test alone admits SUBTOTALS** - its "count" is any other integer
  on the row, never checked - so `_admit_weak` also requires (a) the row is
  not the sum of 2+ contiguous carton rows directly above it, and (b) on a
  sheet whose layout is carton arithmetic (strong rows the majority), every
  other member of its run is strong. Do not drop (a) to "simplify" (b): 511/533's
  subtotal R35 touches the R39 run, and (b) alone refuses R39 itself. Do not
  switch (b) to "sheet has any strong row": Inprotex has two strong rows by
  coincidence (C/NO. 5 x N.W. 10 = 50) and all 77 lines would go.
  **Do not "simplify" its header resolution to a label-count floor.**
  `size_header_rows` proposes data rows as headers (Inprotex carton #4 reads
  `4 | 7 | 9 | 10`); a numeric candidate is rejected because it is itself a
  carton row. Without that, 67 of Inprotex's 77 hand-verified lines were
  dropped; with a 4-label floor instead, 6 were.
- **A hidden worksheet is not part of the document** (Kiko, 2026-09-28).
  `SheetGrid.state` comes from openpyxl `sheet_state` / xlrd `visibility`, and
  `visible_grids` skips hidden and very-hidden sheets with a named note, in BOTH
  extraction paths (`extract_workbook`, `build_source_documents`). Tainan's PO
  1725 hides `REV`, its 8% plan; reading it proposed 56 lines for a 28-line PO.
  `REV` is NOT kept out by carton backing - it has its own 26 carton rows
  (same row numbers as `ACT`, 22 differ) summing to its own 860. The file-level
  classifier PREVIEW still reads hidden sheets, deliberately: changing that input
  would change what stored verdicts were asked about. That is also why a lone
  visible sheet is still CLASSIFIED when siblings were hidden (`siblings_hidden`):
  the file was admitted partly on content that is now skipped.
- **Per-sheet verdicts are stored and replayed, like file-level ones**
  (migration 0012, `attachments.sheet_verdicts_json`, keyed sha256 + sheet +
  model + prompt hash). Never call `classify_sections` for a sheet whose verdict
  is on record: it is the only thing keeping a COMMERCIAL INVOICE sheet out of
  the quantities. `ingest_shipment` passes a `SheetVerdicts` down to
  `_select_packing_sheets` and saves new ones even if the parse fails;
  `test_sheet_choice_is_decided_once_and_replayed` fails without the store.
- **Every removal is named on the SHIPMENT, and losing more than a third is an
  escalation.** `ParseResult.extracted_line_count` / `removed_lines` count them;
  `removal_escalation` heads `parse_warnings_json` and writes a
  `SHIPMENT_ROWS_LOST` audit event. A line with no PO number used to reach only
  `IngestReport.unpopulated` - in memory, never the record. A new removal path
  must append to `removed_lines` AND warn, or the escalation undercounts.
- **A cross-check compares only the primary's POs, keyed through
  `po_number_key`.** Canonical text alone made `PO0001624` and `1624` differ, so
  PO 1624's identical copy "DISAGREED on 14 keys"; comparing unrelated POs in the
  same email reported "DISAGREES on 102 keys". Both were noise that read as
  findings. A line with no PO (`''`) is never in scope.
- **The summary walk-up passes THROUGH a refused summary** (rule (a) in
  `_admit_weak`, 2026-09-28). Stopping at it let a total-of-subtotals count as a
  carton: the 1720/1721 carton PDF's `PO TOTAL` sits under its colour subtotal,
  and PO 1720's then "backed" the M650022 recap on its own. Measured before
  applying: 0 of 924 stored verdicts moved. Known residue: `G.TOTAL` there still
  counts - header rows separate it from PO 1720's block and the walk stops at
  non-candidate rows. **Harmless on this corpus, not in general: it bites when a
  recap row EQUALS the grand total** - a document whose whole shipment is one
  style/colour recap. `G.TOTAL` is then a one-row "carton run" summing to that
  recap, so the recap is BACKED by a total - even when the real carton rows
  above do NOT sum to it (a missing or mis-keyed carton). That is a false
  BACKED, and a line that should have been flagged is not.
- **Carton backing spans attachments, and only ever UPGRADES** (Kiko,
  2026-09-28; `check_lines(evidence=...)`). A recap its own document cannot check
  is BACKED if a run of cartons in ANOTHER selected attachment sums to it
  exactly - the 1720/1721 covering PDF by the carton-detail PDF, all 25 lines.
  Never let a failed cross-document search drop or downgrade a line (the same
  email carried other POs' workbooks); never pass an EXCLUDED attachment as
  evidence (an inspection report is not a data source); never count the
  primary's own bytes; never let a run cross a size header (PO 1720's last
  carton + PO 1721's first are neighbours in the carton list). PDFs are gridded
  by `pdf_carton_grid` from word positions, anchored on a LETTER size header -
  a numeric carton row like `17 10 2 4 16 1` otherwise reads as a header.
- **This tool writes NO receipt date, anywhere** (Kiko, 2026-11-02; superseding
  the 2026-09-30 "never over a human override" rule, which it makes total).
  Production PO 1624's UPS lines 29-44 carry `custcol_override_expected_receipt`
  and `custcol_sd_updatedreceiptdate = 2026-06-01`, set by hand.
  `netsuite_client.WRITABLE_LINE_FIELDS` is `("quantity",)` and
  `normalize_line_fields` refuses every date field by either spelling, so no
  caller can build a date write; `write_path._assert_quantity_only` is a second
  line of defence. Do not reintroduce a date path (`DateNotConfirmed`,
  `confirm_receipt_date`, `include_dates`, `HumanOverrideProtected` were removed,
  not parked) without a decision recorded first: it reopens the human-override
  problem and the untested `expectedReceiptDate`-alone write (RUNBOOK §12 item 1).
- **Grade the tool against PRODUCTION, read-only, never sandbox** (RUNBOOK §8
  lesson 31). Sandbox reads PO 1624 lines 5/6 as 44/44 and 22/22; production
  reads 44/52 and 22/23. The tool's 52 and 23 are right, and would have scored
  as false positives against the stale copy.
- **The review app reaches NetSuite through NOTHING** (narrowed to one
  function on 2026-11-02, and to none on 2026-12-07; the history follows). It was
  allowed, from 2026-11-02 to 2026-12-07 (RUNBOOK §11 Phase 4 decision 2): `from write_path import
  write_po_batch`, under that name, called without `client=`. Never
  `netsuite_client`, `matcher` or `ingest`, never `import write_path`, never a
  second name -- the per-line `write_approved_quantity` included, which is the
  batch's internal fallback. `test_review_app_never_imports_netsuite_client` pins
  the import, the call's keywords AND the function's signature, checks a fresh
  interpreter's `sys.modules`, and self-tests its scanner against eleven widenings.
  Widening any of that is a decision: change `PERMITTED_*` in the test on purpose,
  never delete the test to make room. **Since 2026-12-07 (the Approve rework,
  Deployment Plan §6.2) the package uses not even that one function,** and the
  scan permits it nothing from the write side, `write_worker` included: Approve
  records the verdicts and an UNCLAIMED write request in ONE transaction, hands the
  request to a `dispatch` callable that `create_app` is GIVEN, and returns the
  result page without waiting. The dispatcher (`write_worker.dispatch`, a thread)
  is wired in `serve_review.py`, outside the package. With no dispatcher, Approve
  and "send again" refuse before recording anything: never open a request nothing
  will run.
- **No test may reach live NetSuite through the review app.** The write's default
  client is built from `.env` -- the sandbox. `conftest.py` and `test_review_app.py`
  install a stand-in with no config, which the write path refuses before sending
  anything; a test that wants writes installs a fake with `World.netsuite` and
  `_World` restores the stand-in. Never remove that stand-in to "simplify". Tests
  get their writes from `test_review_app.inline_worker`: the REAL worker
  (`write_worker.run_request`), run inside the dispatch call through `guarded`.
- **A line with no attempt reads by its write request, never by itself alone**
  (2026-12-07, `review_app/data.write_results` and `write_status`). While a request
  runs or will be started again it is "being sent"; once it stopped at the cap,
  "not confirmed: the update stopped"; with a lost dispatch or no request, "not
  sent yet". Reading "no attempt row" as "not sent yet" is what made a running
  write look like one that never started -- the double-write the marker exists to
  prevent, because "send again" was offered for it. "Not started" never wears the
  look, wording or progress messages of "in progress", and
  `test_never_started_does_not_look_in_progress` pins that.
- **Every "now" in a claim rule is the DATABASE's clock, inside the statement**
  (Kiko, 2026-12-07; `write_requests.utc_now`: `SYSUTCDATETIME()` on SQL Server,
  `datetime('now')` on SQLite). Never compare two timestamps in Python for a
  claim, an expiry, the dispatch threshold or a finish -- not `datetime.utcnow()`,
  not the app's injectable `now`: workers on different instances disagree with
  each other, and all agree with the database. Never use `func.now()` /
  `CURRENT_TIMESTAMP` either: on SQL Server that is the server's LOCAL time.
  `test_write_worker.test_no_statement_carries_an_application_timestamp`
  compiles every statement for both engines and fails on a datetime parameter.
  Tests move time by setting stored timestamps to `utc_now(offset)`, never by an
  application clock. A new statement on `po_writes` belongs in `write_requests`.
- **Three claims in all, then FAILED -- never retried automatically** (Kiko,
  2026-12-07): the first claim plus two takeovers (`write_requests.MAX_CLAIMS`).
  The sweeper finishes a request expired at the cap FAILED and logs it at ERROR;
  the page says it was attempted three times, has stopped, and nothing more will
  happen automatically. Only a person's "send again" follows, and it opens a NEW
  request. A request at the cap whose last claim is still LIVE is left alone: its
  worker may still be writing.
- **Alembic's `env.py` disables every logger that already exists**
  (`logging.config.fileConfig`, whose default is `disable_existing_loggers=True`).
  So in one test run, after any migration test, a module's logger is silent: a
  test that asserts an ERROR was logged must re-enable the logger it captures
  (`test_write_worker.capture_errors`), or it fails for a reason that is not the
  code's. Three worker tests passed alone and failed in the full run until it did.
- **The write path sends `quantity` and nothing else** (2026-11-02). No date
  field, `expectedReceiptDate` included; `custcol_sd_fg_excluderepspark` never.
  `write_path._assert_quantity_only` raises before sending otherwise. It
  re-reads the line first and REFUSES (records `outcome='REFUSED'`, sends
  nothing) a line that is closed, not open, gone, or whose quantity no longer
  equals the proposal's `current_quantity`. A line already at the new value is
  never recorded SUCCESS -- that claims a write the tool cannot prove it made.
  It is **ALREADY_PRESENT** (Kiko, 2026-11-02; migration 0015) ONLY when an
  earlier attempt of the SAME proposal **failed after the request was sent**,
  with exactly that value (a timeout, a dropped link, a 204 the closing re-read
  disagreed with; never a 400, a permission refusal or a REFUSED row), and the
  line is still open (`write_path._proven_earlier_attempt`). "Sent" is decided by
  the CLIENT (`netsuite_client.request_was_sent`, 2026-11-04): a local error or a
  connection never made records `{}` as the payload and never qualifies -- it
  cannot be evidence our write landed. Do not record the intended payload on such
  a failure, and do not re-read and credit the line after one. That settles
  it: WRITTEN, and counted by the accumulation base. A matching value alone never
  does: no qualifying attempt on record means refused as "already shows". Do not
  widen the guard, and do not insert a `write_attempts` row to satisfy it.
- **"Is any line open?" must read `change_candidates` as well as the row.** A
  line with no chosen target (NEEDS_RESOLUTION) has `ns_line_is_open` NULL and
  its open candidates in `change_candidates` (Requirements §2). Reading the row
  alone parked a PO with two OPEN lines in "no action possible".
- **A verdict names a decision-maker, and nothing defaults one.** `review_app`
  will not start without `PO_AGENT_REVIEWER`; with no login, a default would
  put a real person's name on clicks they never made.
- **The write path must re-read each line and confirm it is still OPEN before
  writing** (Phase 4 item 10, 2026-09-30). The review app shows open state as
  of processing and nothing refreshes it, so a PO closed mid-queue stays in the
  queue looking approvable - by decision, not oversight. The write-time check is
  the guard; a refusal is a WRITE_FAILED whose message says the line was closed,
  in plain words. Do not "fix" the queue with a refresh job without revisiting that.
- **A medium-confidence flag is discharged only by proving EVERY field from the
  grid** (`carton_backing.prove_attribution`, 2026-10-01): a UNIQUE carton run
  behind the quantity, the inseam label directly above it, and the smallest
  proven group (run, subtotal block, size table, document) naming only the line's
  colour, style and PO. A cell names a colour/style only if the WHOLE normalised
  cell equals it: `BLACK/WHITE`, `BLACK WHITE` and `NAVY / BLACK` are other
  colours, and substring and whole-word matching both let them prove BLACK. Never read the extractor's note to decide what to prove,
  and never count two documents agreeing: PO 1720/1721's two PDFs share a
  print-once convention, so their 25-key agreement was one inference counted
  twice (RUNBOOK section 8 lesson 32). Anything short of all fields keeps the flag.
- **On a server target every `fresh_db()` is the SAME database, emptied.** Read
  what a test needs from an earlier engine BEFORE asking for the next one. Two
  replay tests copied "run 1's rows" after the second `fresh_db()` had dropped
  them; on SQLite (a database per call) they passed, on SQL Server they copied
  nothing and the failure read as "a stored verdict is not found" - a product
  bug that did not exist (2026-10-12). An earlier engine now raises
  `dialect_target.SupersededEngine` on a server.
- **A test gets its database from `dialect_target.fresh_engine()`, never from
  `create_engine`.** A test that builds its own engine leaves the dialect switch
  silently: `test_poller.py` and `test_review_app.py` did, and 29 of 177 tests
  were green under `--mssql` without reaching the server - hiding a review app
  whose every PO page failed on SQL Server. A genuine exception goes in
  `test_config.ENGINES_BUILT_OUTSIDE_THE_HARNESS` with its reason, or
  `test_no_test_builds_its_own_engine_unannounced` fails. A SQLite FILE (worker
  threads) is `fresh_engine(sqlite_file=...)`. RUNBOOK section 8 lesson 33.
- **Compare a Boolean column with `== True  # noqa: E712`, never `.is_(True)`.**
  That renders `IS 1`: fine on SQLite, `Incorrect syntax near '1'` on SQL
  Server. `test_no_boolean_is_comparison_in_queries` catches the literal
  `.is_(True)` / `.is_(False)` only - not `.is_(true())`, a variable, or raw SQL.
- **The harness retries OPENING a connection only** (`dialect_target._establish`:
  3 attempts, backoff, link/timeout SQLSTATEs only), and only on engines built
  by `dialect_target.connect()` - the migration tests' `sc.connect(url)` engines
  and the Alembic subprocess get no retry and no count. Do not widen it to
  statements: a retry inside a transaction can replay work. The count prints at
  the end of every `--mssql` run, zero included - read it.
  **`pool_pre_ping` is a different case, and its rule is conditional** (corrected
  2026-11-11; it was banned together with statement retries for the replay reason,
  which does not apply to it). It tests a pooled connection when it is checked
  out, before any statement runs, so it replays nothing. The risk is that
  SQLAlchemy replaces a dead connection SILENTLY, outside the harness's counter.
  A run could then report "0 connection retries" while connections were being
  swapped, turning a bad link into a green run. **It may be enabled only if its
  replacements are counted and printed alongside the connection-retry count**, at
  the end of every server run, zero included. Not before.
- **A whole TEST is re-run only when the link failed, at most twice, and never
  for an assertion** (`conftest.pytest_runtest_protocol`,
  `dialect_target.run_test_with_retries`; server targets only). Connection-class
  means SQLSTATE 08001/08S01/HYT00/HYT01 reached through `.orig` or an explicit
  `raise ... from` - `TargetUnreachable` counts only when THAT is its cause, so
  a refused login (28000) is not re-run. **Never follow `__context__`:**
  `except <link error>: assert ...` carries the link error as implicit context,
  and following it re-ran an assertion failure (caught in review, 2026-10-12).
  A top-level `AssertionError` or pytest outcome is never connection-class; a
  test that recorded a FALSE `check()` is not re-run even if the link then
  dropped. Safe only because every database-backed test STARTS by dropping and
  rebuilding the schema and every fixture is function-scoped - a module- or
  session-scoped fixture holding an engine would be carried into the re-run.
  The second summary line names every re-run test; a run with re-runs is not a
  clean run.
- **A line with receipts and no WRITTEN history is COMPARED with the slip, never
  added to it** (Kiko, 2026-10-21; `matcher._accumulated_quantity`). Ordered =
  received = slip is `NO_CHANGE` with basis `PRE_EXISTING_RECEIPT`, which the
  review app hides from the reviewer and from every verdict (`Line.no_action_needed`);
  anything else is `NEEDS_ATTENTION` with nothing proposed and the figures stated.
  An agreeing line is set aside even with a medium/low extraction-confidence flag -
  the flag stays in `attention_reason`/`needs_review` and shows on `/no-action` -
  but ONLY that flag yields; any other reason (carton backing, colour, closed...)
  keeps it in review (`test_agreeing_receipts_set_a_confidence_flag_aside_but_keep_it`).
  Never reintroduce a "confirm the total" prompt or any sentence offering slip +
  received. The comparison also runs for a line SEEN but never written: skipping it
  there let a re-run of the same email propose the slip's figure outright onto a
  received line (`test_the_receipt_rule_survives_a_second_sighting`). `ACCUMULATED`
  (lines this tool wrote) is untouched - Paula's 2026-09-16 ruling stands.
- **A write's recording failure is caught -- and SURFACED, never silent** (Kiko,
  2026-11-02). `write_path` catches a failure to write `write_attempts` so its
  caller still gets a per-line result. Being caught, it also has to be:
  - logged (CRITICAL when the write reached NetSuite, ERROR otherwise);
  - appended to the unrecorded-writes file (`config.unrecorded_writes_path`,
    outside the database, because the database is what just failed);
  - kept in `write_path.unrecorded_failures`.

  Every review app page shows a banner while the file lists a write that
  reached, or may have reached, NetSuite (`reached_netsuite` true or "unknown":
  a timeout after sending counts), because a write with no row is the worst
  outcome in this system. The catch once hid a dropped SQL Server link: a test failed as an
  "assertion" the harness would not re-run. So tests call the write functions
  through `test_write_path.guarded`, which re-raises a swallowed recording
  failure in the test's own call phase. Never call them directly from a test,
  and never narrow the catch back to a bare log line. Tests never touch the
  real file: conftest and test_write_path point it at a temp file.
- **The result page shows a WRITTEN line by the attempt that SETTLED it, not the
  newest attempt** (2026-11-04, `review_app/data.write_results`). A second tab or
  a script-less double submit races the first write; the loser re-reads, finds
  the new value and records REFUSED, and `write_path` rightly keeps the line
  WRITTEN. Taking the highest `attempt_no` showed that written line under
  "Refused", contradicting its state. Likewise a line given up with NO attempt
  row (refused before NetSuite was contacted) is "given up", not "not sent yet".
  `test_a_written_line_is_shown_by_the_attempt_that_wrote_it`,
  `test_a_line_given_up_before_it_was_ever_sent_says_so`.
- **A line already at its approved figure is CONFIRMED, never sent and never a
  write** (Kiko, 2026-11-04; migration 0016). If the re-read finds the line
  unchanged since the proposal AND equal to the approved figure (Decimal, so
  `5.0 == 5.000`), `write_path` records outcome CONFIRMED with `{}` and leaves it
  out of the PATCH. It used to send a same-value PATCH, record SUCCESS and show
  "5 → 5" under Written -- claiming a write that changed nothing. CONFIRMED
  settles the line (WRITTEN state) and `ingest._line_history` counts it as the
  base, like ALREADY_PRESENT; the result page shows it in its own group. The base
  it supplies is the APPROVED figure, confirmed on the line at write time -- not
  a claim that this tool wrote it. That is why it differs from the forbidden
  `write_attempts` backfill above: Paula approved that figure as this
  shipment's total, and the line was read holding it.
- **A refusal decided before NetSuite is contacted goes to `audit_log`
  (`QUANTITY_WRITE_NOT_SENT`), never to `write_attempts`, and never only to
  memory** (Kiko, 2026-11-04). No live connection, production writes off, a
  database precondition. A REFUSED attempt row would read "refused every time"
  and drop "send again" for a cause that is fixable; holding the reason in the
  app's memory lost it on restart, after which the line read "approved, but not
  sent yet". `review_app/data.write_results` reads it from the audit.
- **`NetSuiteAuthError` is classified PERMISSION -- unless an earlier try of the
  same request may have landed** (Kiko, 2026-11-04). A 401 whose token refresh
  then FAILS raises it; NetSuite applied nothing on that try, and as "OTHER" it
  read as "may have landed": eligible for ALREADY_PRESENT, and the batch re-read
  and could credit a value someone else typed. A 401 the refresh cured and that
  came back anyway was already a `NetSuitePermissionError`. **But a final error
  speaks for the LAST try only.** If an earlier try timed out or dropped after
  sending (`netsuite_client.request_may_have_applied`), it may have landed: the
  batch treats the request as unconfirmed (closing re-read decides) and
  `_error_kind` records TRANSIENT, never PERMISSION or VALIDATION. Classifying by
  the final error alone recorded "nothing was changed" for a write that had
  landed and stranded the line for good (caught in review, 2026-11-04).
- **Never propose a quantity below the line's ordered quantity, except the
  final-count case at the end of this entry** (Kiko, 2026-11-09;
  `matcher._never_below_ordered`, RUNBOOK §4). A first shipment's slip figure used
  to be proposed as-is. In the PO 1657 rehearsal that proposed 216→37, 315→111,
  250→128 and 360→200 from a slip covering 1,049 of 4,400 units. Written, the line
  is fully received and closed once the 37 arrive, and the rest of the order can
  never be added. Now it is NEEDS_ATTENTION with nothing proposed, and the reason
  gives both figures, the whole PO's coverage against what is STILL TO RECEIVE
  (ordered less received, on OPEN lines only - a line closed short expects
  nothing more - never the ordered total), and the exact figure to enter if
  she reduces it. Outside the final-count case, do not "fix" the flag back into
  a proposal, and do not move the rule into the review app (Phase 3 Requirements
  §8). The basis stays FIRST_SHIPMENT on purpose: a new value means a
  CHECK-constraint migration. A future line-picker for NEEDS_RESOLUTION /
  NEEDS_ASSIGNMENT must apply the same floor to the chosen line. Those rows still
  carry the raw slip figure.
  **One exception, the factory's final count** (Kiko, 2026-11-11, from Paula's
  answers of 2026-11-09; `matcher._final_count`, RUNBOOK §4). A first shipment on a
  never-seen line IS proposed below ordered, still flagged, when ALL THREE hold:
  - the slip covers the line's whole style/colour group: every OPEN line of it
    listed, and at least 95% of what the group still has to receive;
  - the line is short by at most 3 units AND 5% of its order;
  - no OTHER open line of the group is short beyond that same threshold
    (`_short_beyond_threshold`). Coverage is a total: 150 and 50 against two
    orders of 100 read as 100%, so without this an over-shipped size covers
    for a real shortfall. Do not drop it as "implied by the 95%": with no
    receipts, condition 3 implies the 95%, but the 95% never implies condition 3.

  Measure coverage on the GROUP, never the whole PO. Whole-PO coverage was
  specified first and the staged data refuted it: PO 1650 (16.5% of its PO) must
  propose and PO 1657 (23.8%) must flag, because factories ship complete styles,
  not a fraction of every style. Never extend it to a line seen on an earlier slip
  (its final figure is the sum of slips) or to the ACCUMULATED path. A slip row
  whose colour is AMBIGUOUS on the PO must list nothing and add no units: it once
  made a guessed colour's group read as covered (code review, 2026-11-11,
  `test_final_count_reduction`). A group with two slip rows for one size, or one
  row matching two open lines, is never covered. Do not loosen
  the thresholds without evidence. They translate Paula's unwritten judgement
  (RUNBOOK §6 item 32), so treat them as provisional.
- **A NetSuite line NUMBER identifies a line only together with its PO.**
  Line numbers restart at 1 on every PO. Migration 0004's
  `ux_proposed_changes_one_line_per_shipment` keyed on (shipment, line number),
  so any email with two resolved POs sharing a matched line number failed to
  ingest entirely (Inprotex SD-219, six POs, 2026-11-04). It is now
  `ux_proposed_changes_one_line_per_po` on (shipment_po_id, ns_line_id), from
  migration 0017. Never key, group or dedupe on `ns_line_id` without the PO
  beside it. A test of a multi-PO case must give two POs the SAME matched line
  number, or it cannot fail (`test_two_pos_in_one_email_may_share_a_line_number`).
  RUNBOOK §8 lesson 34.
- **Never put an idempotency key or any other generated UUID in the docs.**
  `test_no_credentials_in_tracked_files` matches every GUID-shaped string in a
  tracked file as a possible tenant or client id. A random write key is
  indistinguishable from one by shape, so the scan is right to refuse it. The
  2026-11-09 Sandbox 2 rehearsal record put both PATCH keys in a RUNBOOK table
  and failed the scan (caught before push, amended out). To audit a specific
  request, look it up in `write_attempts` (`idempotency_key`, shared by every
  line of one PATCH); that table is the record. In the docs, identify a
  request by PO, NetSuite internal id, lines and time. Leave the scan's
  pattern as it is, and add no file exception to quiet it.
- **An attachment Graph cannot return as a file makes the message UNPROCESSABLE:
  recorded, surfaced, never retried, never skipped** (2026-11-18, migration 0018).
  An item attachment (a forwarded email attached as an .eml/.msg) or a cloud
  link has no `contentBytes`. As a `poll_error`, it failed on every poll and held
  the watermark behind it forever. `graph_client.AttachmentNotFetchable` is the
  ONLY permanent case, and it is decided by the attachment's TYPE
  (`NON_FILE_ATTACHMENT_TYPES`), not by the missing bytes: a FILE attachment
  without bytes stays an ordinary, retried failure. Everything else stays a
  retried `poll_error` that holds the watermark: do not widen it to "any 4xx",
  "any GraphError" or "no contentBytes". Recording it twice writes nothing, and
  never un-clears a cleared message.
  The message stores none of its attachments, and `extract_pending` must
  exclude it explicitly. Without that filter it reached extraction with no paths
  and was retired as "a message with no attachments", which is a silent skip of a
  shipment (`test_an_unfetchable_attachment_is_recorded_not_retried` fails).
  Every review-app page shows it until `poller.py --resolve-unprocessable` clears
  it with a name and a note. Clearing keeps the reason. If recording it fails, it
  falls back to a `poll_error`, never to moving the watermark past a message
  nothing records.
- **`attachments.stored_uri` is a store KEY, never a path to open** (2026-12-07,
  `attachment_store`): `<sha[:2]>/<sha><suffix>`, the same in a folder and an Azure
  container. Read it only through a store: `get`, or `materialize` for parsers. Rows
  written before then hold absolute paths, and `LocalStore` reads those only inside
  its root. **The review app's store comes from `Settings` alone,** with
  `attachment_store` unset meaning exactly `blob_root`. Letting an unset value fall
  through to the environment silently replaced `--blob-root` with whatever
  `PO_AGENT_ATTACHMENT_STORE` held; the tests found it. `conftest` points that
  variable at an empty temp folder, so a test that forgets its store never reads
  real attachments.
- **A SAS URL is a secret: print it only through `attachment_store.redact_url`
  or `config.describe_unrecorded_target`, and free text through
  `config.redact_sas`.** That masks by the signature's SHAPE (`sig=`), never by its
  value (the redaction gotcha above). Do not attach `exc_info` to a log line whose
  exception may quote the URL: the traceback prints the message unredacted.
  `write_path._surface_unrecorded` logs the redacted message instead, for that
  reason. The same goes for PEM text (`NS_PRIVATE_KEY_PEM`, `GRAPH_CERT_PEM`): it
  never appears in a `repr`, and exactly one source per key is allowed.
- **`PO_AGENT_POLL_SINCE` applies ONLY when no watermark exists** (`poller.scheduled_poll`).
  `poll_once(since=...)` overrides the watermark on every run. So passing the
  setting unconditionally would re-read from the cutover moment every hour,
  silently, because dedup makes the re-read look clean. Test its effect, which is
  the window `list_messages` was asked for, never its acceptance. With neither a
  watermark nor the setting, nothing is read and an ERROR is logged. The poller's
  module body never reads `config` (a test enforces it): `scheduled_poll` takes the
  value as a REQUIRED argument.
- **Create the unrecorded-writes append blob CONDITIONALLY**
  (`match_condition=MatchConditions.IfMissing`, 2026-12-07). Without the condition
  Put Blob REPLACES an existing blob, so two instances racing their first entry
  wiped the winner's: the record of a write NetSuite took with no row, lost. The
  `except ResourceExistsError` beside it is only live because of the condition.
  `test_unrecorded_writes_as_an_append_blob`'s race check fails on the
  unconditional call, and its fake replaces like Azure does; do not "fix" the fake
  to refuse instead.
- <add the next one here>
