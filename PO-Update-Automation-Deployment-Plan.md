# PO Update Automation — Deployment Plan (hosting)

**Status:** PLAN ONLY (2026-11-18; spike results, the measured HTTP limit and the long-Approve decision added 2026-11-30; CHECK item 12 answered for warm instances, how the write is triggered, and the rehearsal database (decision 6) decided, 2026-12-07). **Built:** the five portability items in §2 (2026-12-07, behind settings). **Provisioned but not configured (Kiko, 2026-12-07):** `log-po-agent-prod`, the storage account, `kv-po-agent-prod` and `func-po-agent-prod`, in `PO-Agent-Prod`. Nothing else here is built or provisioned. The one exception is the throwaway §9 step 1 spike app, `func-po-agent-spike`. Its SQL probe is finished, and the test database password was removed from its settings on 2026-11-30. Its HTTP-limit measurement is finished too (§6.2), and so is its background-work measurement (§10, CHECK item 12). It is kept for the open spike questions in §9 step 1: Easy Auth on Flex, a timer beside the HTTP app, and temporary storage. Delete it once those are answered. It covers moving the PO Agent from hand-started commands on Kiko's laptop to an Azure Function App. Read `RUNBOOK.md` §2 (what is built), §11 ("Not started: production cutover") and §12 (the cutover checklist) first: this plan serves them, and does not replace them.

**Target shape (given):** one Azure Function App on the **Flex Consumption** plan, hosting:
- the **poller**, plus the extraction that follows it, on a **timer trigger**;
- the **review app**, served over HTTP behind **Microsoft Entra sign-in**, restricted to named users.

**Why do this at all.** RUNBOOK §12 item 8: today `verdict_by` is whatever `PO_AGENT_REVIEWER` was set to when the app started. So nothing anywhere shows who approved a change, and item 7's recommendation rests entirely on fixing that. **A sign-in that puts the reviewer's own identity into `verdict_by` is the main point of hosting** (§4 below). Running unattended is the second.

**Where it goes, and with what rights (confirmed 2026-11-18, Kiko):**
- **Location:** resource group **`PO-Agent-Prod`**, subscription **`SLR-Pipeline-Production`**, region **West US 2**. The production database `sqldb-po-agent` and its server `sql-po-agent-prod` are already there (RUNBOOK §5).
- **Kiko holds Contributor on the resource group.** That covers creating and configuring every resource this plan needs inside `PO-Agent-Prod`. It does **not** cover:
  - assigning RBAC roles (no `Microsoft.Authorization/roleAssignments/write`);
  - anything in Entra ID;
  - anything at subscription scope.
- **So the plan avoids role assignments.** Revised 2026-11-18. It previously assumed the Function App's managed identity reached SQL, storage and Key Vault through role assignments, in §1, §2.5, §3, §3.4, §5 and §9. Now:
  - **Azure SQL:** a contained database user, with its connection string in Function App configuration;
  - **Storage:** connection strings and container-scoped SAS;
  - **Key Vault:** the vault-access-policy model, which Contributor can configure.
- **Everything that still needs more than Contributor** is gathered in §10 as **one request to IT**.

**How to read the flags.** Every point that cannot be settled from the repo is marked **CHECK IN PORTAL**, or **DECISION (Kiko)** where it is a choice rather than a fact. Section 10 gathers them all. Platform facts were checked against Microsoft Learn on 2026-11-18 (sources at the end). Platform behaviour changes, so re-check anything marked from the docs before relying on it.

---

## 1. The target, in one picture

```
            shipments@ (Exchange Online)                    NetSuite (Sandbox 2, then production)
                     │ Graph, app-only Mail.Read                 ▲ M2M certificate, PO Update role
                     ▼                                           │
 ┌──────────────── Function App (Flex Consumption, Linux, Python) ┼───────────────────────────┐
 │  timer: poll_and_extract  ── poller.poll_once ─► extract_pending ─► ingest ─► matcher ────┤
 │  http:  review app (FastAPI via AsgiFunctionApp) ── Approve ─► write_path.write_po_batch ──┘
 │         ▲ Easy Auth (Microsoft Entra), only assigned users reach it                          │
 └─────────┼──────────────────────────────┬─────────────────────────┬─────────────────────────┘
           │ browser (Paula)             │ SQL login (KV)          │ key / SAS (KV)  
           │                             ▼                         ▼
           │                  Azure SQL sqldb-po-agent     Storage account: attachments container,
           │                  (system of record)           unrecorded-writes append blob, host storage
           │                                               Key Vault: private keys, API key, CSRF key
           └──────── Application Insights (logs, the CRITICAL unrecorded-write line, alerts)
```

---

## 2. What has to change in the code

**Built 2026-12-07 (branch `portability`), locally and behind settings.** Five of the items below are done. The local command-line paths still work unchanged.
- **Attachment storage (§2.3).** `attachment_store.py` provides one interface over a local folder (`LocalStore`) or an Azure Blob container (`AzureBlobStore`, reached by a container SAS URL). Both use the same `<sha[:2]>/<sha><suffix>` layout. `PO_AGENT_ATTACHMENT_STORE` names the store.
  - `attachments.stored_uri` records that store-relative key from now on. Rows written earlier, holding absolute paths, still read through `LocalStore`.
  - The poller writes keys.
  - `extract_pending` fetches each message's files after `--limit` is applied, into a per-run temporary folder deleted at the end. A missing blob fails that message only.
  - The review app's `/source/` reads through the store, verifies the SHA-256 and serves exactly those bytes. That closes the check-then-serve race in §2.2.
  - With no store configured and no local default given, the setting refuses rather than fall back to a home directory.
- **Certificates from settings (§2.3).** `NS_PRIVATE_KEY_PEM`, `GRAPH_CERT_PEM` and `GRAPH_CERT_PUBLIC_PEM` are alternatives to the three file paths.
  - Exactly one source per item; both, or neither, is refused.
  - The Graph pair-and-thumbprint validation runs unchanged on the text.
  - A value whose newlines were stored as `\n` is accepted.
  - The text never appears in a `repr`.
- **The unrecorded-writes record as an append blob (§5).** `PO_AGENT_UNRECORDED_WRITES` may be an https append-blob URL with a SAS. `write_path` appends through `config.append_unrecorded_write`, and the review app's banner reads through `config.read_unrecorded_writes`.
  - The blob is created on first use, and unparseable lines are kept.
  - A record that can't be read shows as an entry, so the banner still appears.
  - The SAS is masked by its shape (`sig=`) in every log line and on the page.
- **`PO_AGENT_POLL_SINCE` (§2.4).** It is read by `config.poll_since_setting`, and `poller.scheduled_poll` (the timer's entry point) and `poller.main` act on it.
  - It applies only when no watermark exists; with a watermark it is ignored, as tested by the window actually read.
  - With no watermark and no setting, nothing is read and an ERROR is logged.
- **A per-user CSRF token (§2.2).** The token is an HMAC of the reviewer's identity under `PO_AGENT_CSRF_KEY`, at least 32 characters, so it holds across instances and restarts.
  - With no key set, the app uses a per-process random key, which is local only.
  - "Hosted" is inferred from an https attachment store or record: either one without a key refuses to start. A hosted instance on a mounted path (Azure Files) would not be recognised, so hosting must use the https store and record, as §2.3 and §5 specify, or set `PO_AGENT_CSRF_KEY` regardless.
  - The identity is the configured reviewer until Easy Auth lands (§4.3).

**Not built:** `function_app.py`, Easy Auth and the identity in §4, the pool settings in §2.5, the `print`-to-log changes in §2.4, and the banner-clearing decision.

The library code (`poller.poll_once`, `extract_pending.extract_pending`, `ingest`, `matcher`, `write_path`, `review_app.app.create_app`) is already shaped as functions with explicit inputs. Most of the work is a thin hosting layer, plus removing the assumptions listed below. **The local command-line paths stay working throughout:** development, tests and the run databases keep using them (§8).

### 2.1 Entry points

- **New `function_app.py` at the repo root.** It is the composition root, and neither `review_app/` nor the pipeline modules import it.
  - It builds the review app's FastAPI instance from hosting settings and serves it with `func.AsgiFunctionApp(app=..., http_auth_level=func.AuthLevel.ANONYMOUS)`. Anonymous at the function-key level, because the browser cannot send a function key. Access control is Easy Auth's job (§4).
  - It registers the timer function on that same app object. `AsgiFunctionApp` is a `FunctionApp`, so it should take a `@app.timer_trigger` too. **Verify in the first spike (§9).** Still open after the 2026-11-30 spike, which did not test it.
- **Timer function `poll_and_extract`.** It calls `poller.poll_once(engine, graph_client, mailbox, store, ...)` and then `extract_pending.extract_pending(engine, limit=..., client=NetSuiteClient(config=...))`, with what is now `main()`'s argument handling turned into settings.
  - It never calls `poller.main()` or `extract_pending.main()`: those parse a command line, `print`, and return exit codes.
- **`host.json`:**
  - `functionTimeout` (§6);
  - `extensions.http.routePrefix` set to `""`, because the review app's routes are `/`, `/po/...`, `/source/...` and FastAPI under Functions expects an empty prefix;
  - logging levels, so the `write_path` CRITICAL line reaches Application Insights.
- **`requirements.txt`:**
  - add `azure-functions`, `azure-storage-blob` and `azure-identity`;
  - **move `pyodbc` from `requirements-dev.txt` into it.** It is a runtime dependency the moment the app talks to Azure SQL. Today it is installed only for the test harness.
  - `uvicorn` stays, for the local review app; it is unused in hosting.
- **The import rule is unchanged.** `test_review_app_never_imports_netsuite_client` pins what the `review_app` package may import. `function_app.py` imports both sides by design, and lives outside that package so the rule still holds.

### 2.2 How the review app is served

- **One Function App, HTTP routed into FastAPI.** Templates are rendered server-side, and the CSS is inline in `base.html`, so there are no static files to serve.
- **The CSRF token is per process today, and breaks under scale-out.**
  - `create_app` mints `secrets.token_urlsafe(32)` at start-up and checks every POST against it (`review_app/app.py`).
  - On Flex, a page served by one instance can be posted to another, and a restart invalidates every open page.
  - **Change:** derive the token as an HMAC of the signed-in user's object id under a key held in Key Vault (`PO_AGENT_CSRF_KEY`, new). It is then stable across instances and restarts, and bound to the person.
  - **Built 2026-12-07, half of it:** the token is the HMAC of `identity(request)` under `PO_AGENT_CSRF_KEY`, so it survives instances and restarts. Until Easy Auth lands (§4.3), `identity` returns the configured reviewer, so the token is bound to that configured name, not yet to a signed-in person. Swapping `identity` for the Easy Auth object id is the remaining change, and every attribution (verdicts, write requests, give-up, the token) already reads that one function. An app with an https store or record and no key refuses to start.
  - The alternative, capping the HTTP group at one instance, is allowed (the lowest maximum is 1). But Microsoft warns that HTTP apps capped below 40 throttle under load. It is not needed if the token is fixed.
- **Remove the 127.0.0.1-only guard in hosting, and keep it locally.** `review_app/__main__.py` binds to loopback because "no auth exists". In hosting that reason is replaced by §4. **The hosted app must refuse to serve any request unless identity mode is on** (§4.4).
- **Cold starts.** With zero always-ready instances, the first page after an idle spell starts an instance, and one Q&A thread reports intermittent 503s on the Entra sign-in callback on Flex. **DECISION (Kiko):** one always-ready instance for the HTTP group (a small standing cost), or accept a slow first page. Recommendation: start at zero, and add one if the sign-in 503s appear.
- **Two concurrent writers for the first time.** The timer ingests while Paula approves. The existing guards already cover this: the page fingerprint is re-checked at decision time, and `write_path` re-reads every line before writing.
- **`resolve_source`'s own docstring flags its check-then-serve race** ("revisit if the route is ever reachable from more than one process"). §2.3 closes it: the bytes are downloaded, then hashed, then served.

### 2.3 Everything that assumes a local filesystem

| Where | Assumption today | Change |
|---|---|---|
| `poller.BlobStore`, `DEFAULT_STORE` | Attachments written under `%USERPROFILE%\.po-agent\attachments`, as `<sha[:2]>/<sha><suffix>` | A store interface with two implementations: the existing local directory, and an **Azure Blob container** using the same name layout. Hosting uses the container. |
| `attachments.stored_uri` | Holds an **absolute Windows path** (for example `C:\Users\...\de\de23....pdf`) | Store a **store-relative key** (`<sha[:2]>/<sha><suffix>`) from now on, resolved through the store. Local reads still accept the absolute paths in existing run databases. The production database starts empty, so there is nothing to migrate there. |
| `extract_pending` → `ingest_shipment(paths=...)` | Parsers open files by path | Download each attachment to a per-run temporary directory and pass those paths. `display_names` already carries the vendor's filename, so nothing depends on the path's name. Delete the temporary files when the run ends. |
| `review_app` `/source/{change_id}` | Serves a file under `--blob-root` | Read the blob through the store, **verify its SHA-256 against `source_sha256`, then stream it**. |
| `config.unrecorded_writes_path()` | `~/.po-agent/unrecorded-writes.jsonl` | An append blob (§5). |
| `NetSuiteConfig.from_env`, and its consumer | `NS_PRIVATE_KEY_PATH` must be an existing file. `NetSuiteConfig.private_key_path` is a `Path`, and the client reads it with `read_bytes()` when it signs | Also accept the key's PEM text from a setting (`NS_PRIVATE_KEY_PEM`, new) filled by a Key Vault reference. Exactly one of the two may be set, and setting both is refused. **The dataclass field and the signing code change too**, not only `from_env`, and the existing tests that build configs from paths must still pass. |
| `GraphConfig.from_env`, and its consumer | `GRAPH_CERT_PATH` and `GRAPH_CERT_PUBLIC_PATH` must be files, and the pair is validated. `GraphConfig.cert_path` and `cert_public_path` are `Path`s, and `graph_client` reads both with `read_text()` when it acquires a token | Accept `GRAPH_CERT_PEM` (private, from Key Vault) and `GRAPH_CERT_PUBLIC_PEM` (public), with the **same pair-and-thumbprint validation**. That validation is what found a missing certificate before (`graph_client.py` docstring), and it must not be lost. **The fields and the token code change too**, not only `from_env`. |
| Home-directory defaults: `poller.DEFAULT_STORE`, `config.unrecorded_writes_path`, the review app's `--blob-root`, `claude_extractor.SECRETS_ENV_PATH` and its `ANTHROPIC_CONFIG_DIR` fallback | `%USERPROFILE%` (`DEFAULT_STORE`, through `expandvars`) and `Path.home()`. On Linux, `%USERPROFILE%` does not expand, and `DEFAULT_STORE` becomes a literal relative path | Hosting sets every one of these explicitly, and **the default store must never be constructed on the Function App**. Make the hosting settings loader refuse to start rather than fall back to a home-directory default. These are environment reads too (`USERPROFILE`, `HOME`), even though no `os.environ` call names them. |
| `claude_extractor._load_secrets_env` | Reads `~/.po-agent/.env` on import | No change. It is a silent no-op when the file is absent. In hosting `ANTHROPIC_API_KEY` comes from app settings. |
| `config.load_env_file(".env")` | Reads `.env` from the working directory | No change: absent in hosting, so a no-op. **No `.env` file may be deployed.** Add it to the deployment's exclusions (§9). |

**The writable local disk on Flex is temporary, and nothing durable may live on it.** Everything in the "Change" column above is durable elsewhere. Only the per-run download directory uses local temporary storage. **CHECK IN PORTAL:** the temporary storage size on the instance memory size chosen. For scale, all seven test emails together were about 10 MB fetched (RUNBOOK §6 item 29).

### 2.4 Everything that assumes a terminal

- **The cold-start refusal in `poller.main`.** It prints a menu (`--since` / `--from-beginning` / `--dry-run`) and returns 2. In hosting:
  - the first run reads `PO_AGENT_POLL_SINCE` (new, an ISO timestamp);
  - with no watermark and no such setting, it **logs an ERROR and does nothing**, which is fail-closed, and the alert in §9 picks it up;
  - it never defaults to the whole mailbox (§8.4: the mailbox holds seven test messages and Paula's 91 unprocessable forwards).
- **`print` summaries** (`PollReport.summary()`, `ExtractionReport.summary()`) become `logger.info`.
- **`logging.basicConfig`** is called only inside the `main()` functions, so the Functions host's logging is not disturbed. Keep it that way.
- **The review app's start-up line, "Reviewing as …"** does not apply in hosting. The page header's "Reviewing as" comes from `settings.reviewer` today, and comes from the request instead (§4.3).
- **`PO_AGENT_REVIEWER` refusing to start** is replaced in hosting by §4.4.
- **Two banners that only the operator can clear, and hosting removes the way to clear them.** Both have the same shape: a banner the approver sees on every page, an action only the operator can take, and no hosted way to take it. **One decision covers both (decision 10).**
  - **The unrecorded-writes banner** (RUNBOOK §9, §11 decision 2).
    - It shows while the unrecorded-writes record lists a write that reached, or may have reached, NetSuite with no `write_attempts` row.
    - Clearing it means the operator checks each listed line in NetSuite, then archives the file. In hosting the file becomes an append blob (§5), and "archive" becomes a copy-then-reset done by hand in the storage account.
    - **It also carries an instruction for the approver:** "Don't approve those POs again until Kiko has checked them." So, unlike the other banner, it cannot be wholly addressed away from her.
  - **The unprocessable-message banner** (migration 0018; RUNBOOK §6 item 33 and §9).
    - It shows an email whose attachment cannot be read as a file until someone runs `poller.py --resolve-unprocessable <id> --by <name> --note <text>` against the database.
    - It says "Kiko clears this message once that's done", so it is implicitly addressed to the operator. Its only instruction for the approver is to ask the sender for the files again.
  - **What breaks once hosted, for both.**
    - **The operator's action needs hand-run access to production.** The unprocessable banner needs a workstation writing to `sqldb-po-agent`. The unrecorded-writes banner needs someone resetting a blob in the storage account. The only hand-run access this plan provides for is migrations (§8.2).
    - **The person who sees the banners is the approver, Paula, not the operator.** They sit on every page she uses, and most of what they ask is not hers to do.
    - **Neither clear records an authenticated identity.** `--by` is a typed label, like `PO_AGENT_REVIEWER`, and archiving a file records nobody. That is fine for an operator at a terminal, but it is the item 8 problem again if it becomes the hosted path.
  - **DECISION (Kiko), before hosting. Choose one, for both banners:**
    - **(A) Move each clear action into the review app, behind the sign-in.** It records the signed-in identity in the same way, and with the same fail-closed rules, as a verdict (§4.3-§4.4), and requires a reason.
      - **Unprocessable message:** a button that writes the existing `MESSAGE_UNPROCESSABLE_RESOLVED` audit event and sets `unprocessable_resolved_at`.
      - **Unrecorded writes:** a "reconciled" action per entry. It must not edit or delete the record. Instead it appends a reconciliation line to the same append blob, naming the entry, the signed-in person and their reason. The banner then shows entries with no such line. Archiving stops being a manual blob operation.
      - **Who may clear is part of this.** Neither clear changes NetSuite, so neither need be limited to `PO_AGENT_APPROVERS`. But the production approver list is Paula alone (§4.2), so an operator not on it could not clear either, unless a separate list exists. This is the same shape as the view-only question in §4.2: answer them together.
    - **(B) Address each banner explicitly, so the approver knows what is hers and what is not.**
      - **Unprocessable message:** addressed to the operator. It says plainly that this is for Kiko, that nothing on the page is affected, and that she need not act beyond asking for the files again.
      - **Unrecorded writes:** split. The approver part ("don't approve these POs again") stays addressed to her. The rest is marked as the operator's.
      - Clearing stays an operator action for both. Each then needs a sanctioned, recorded way to reach production (the database for one, the storage account for the other), written into the RUNBOOK.
      - The operator also needs to learn the banners are showing without being in the app. That is the CRITICAL unrecorded-write log line and the poller's ERROR line, picked up by the §9 alerts.
  - **Recommendation: (A).** The banners are shown in the app, so the actions that clear them belong there. A signed-in identity is a better record than a typed name or an archived file. And it keeps production free of hand-run writes outside migrations.
  - Either way, **neither banner may ever be cleared by anything that is not a person's recorded decision.** No timeout and no auto-expiry: for the unprocessable banner that is the silent skip migration 0018 exists to prevent, and for the unrecorded-writes banner it is a write NetSuite holds that nothing records.

### 2.5 Database connections in a long-lived worker

- `schema.connect(url)` is a bare `create_engine(url)`. Its docstring claims it switches on SQLite's foreign keys, but the body does not. Whoever adds a hosting engine factory should not rely on that docstring. A Function App worker holds that engine for hours between timer runs and page views, and Azure SQL closes idle connections. The first query after an idle spell would then fail on a dead pooled connection.
- **Change:** the hosting engine gets `pool_recycle` (well under the server's idle cutoff) and `pool_pre_ping=True`.
- **This collides with a CLAUDE.md rule:** `pool_pre_ping` may be enabled only if its silent replacements are counted and printed beside the connection-retry count. That rule was written for the **test harness**, where an uncounted replacement can turn a bad link into a green run. In hosting the same principle applies to logs:
  - attach a pool event listener that counts and logs each replacement;
  - leave the harness's engines untouched.
- **DECISION (Kiko):** confirm that this reading of the rule is acceptable before it is built.
- **Authentication:**
  - **Production uses a contained database user with a password,** the same pattern as the test database's `po_agent_test_runner`. Its connection string goes in Function App configuration as `PO_AGENT_DB_URL`, through a Key Vault reference (§3).
    - *Changed 2026-11-18:* this said to use the Function App's managed identity (an Entra user created from the external provider, with `Authentication=ActiveDirectoryMsi`). That needs the SQL server to have an Entra admin set, which is an Entra and RBAC-adjacent step beyond Contributor. A contained SQL user needs neither.
  - **The production database needs its own contained user.** Contained users belong to one database, and the repo records one only in the test database (RUNBOOK §8 lesson 25). **Never point production at the test user.**
    - **The rehearsal database, `sqldb-po-agent-rehearsal` (decision 6), needs its own too,** created the same way and with the same data-only rights. Never reuse the production user or the test runner there: a user that works in two databases is how one connection string ends up reaching the wrong one.
    - It is created by connecting as the server admin login (`poagentadmin`, RUNBOOK §8 lesson 25). That is a SQL-level action, not an Azure permission, so it needs nothing from IT.
    - **CHECK:** that the admin credential is to hand. Lesson 25 records it was once in `.env`, which now holds only the test runner's. A Contributor can also reset the server admin password in the portal.
    - **CHECK:** whether a contained user already exists in `sqldb-po-agent`.
  - **Give it data rights only** (`db_datareader` and `db_datawriter`), not DDL.
    - Migrations are run by hand as a separate login with DDL rights (§8). The server admin works for that, but a dedicated contained user with `db_ddladmin` is the tidier choice.
    - The harness's "never as `dbo`" refusal stays the rule for tests (CLAUDE.md).
  - **The password is a secret to rotate.** It lives only in Key Vault, and changing it means updating the vault and nothing else.

### 2.6 Python version and the ODBC driver

- **The local venv is Python 3.14.6.**
  - Microsoft Learn currently lists Python 3.10-3.14 as GA on Flex Consumption, with 3.15 in preview.
  - A mid-2026 Q&A thread reported remote builds failing for 3.14 on Flex.
  - **CHECK IN PORTAL:** `az functionapp list-flexconsumption-runtimes --location westus2 --runtime python`. West US 2 is where `sqldb-po-agent` is (RUNBOOK §5, confirmed 2026-11-18).
  - **Answered for 3.14 by the spike, 2026-11-30:** `func-po-agent-spike` (Flex, West US 2, Python 3.14) built remotely with `func azure functionapp publish --build remote`, `pyodbc` 5.3.0 included. It ran **Python 3.14.10 on Ubuntu 24.04.5**. The 3.14 build failure reported in the Q&A thread did not occur on this one build. The local venv is 3.14.6: same minor version, different patch.
  - Pick the highest GA version that builds there. Run the **full suite on that exact version** before deploying, on SQLite and once on `--mssql` (RUNBOOK §7).
- **The ODBC driver:**
  - Microsoft pairs Python 3.11+ with **ODBC Driver 18**.
  - Whether the driver is **preinstalled on the Linux Flex image is contradicted between sources**, and Flex does not run custom containers. **Observed once by the spike, 2026-11-30 (Python 3.14, West US 2): ODBC Driver 18 was preinstalled and registered.** Treat that as one observation until the hosted rehearsal confirms it (§9 step 5).
    - `/etc/odbcinst.ini` registers `ODBC Driver 18 for SQL Server` at `/opt/microsoft/msodbcsql18/lib64/libmsodbcsql-18.7.so.1.1`. A second library, 18.6, is also on disk. `pyodbc.drivers()` lists only Driver 18.
    - An HTTP-triggered function opened a connection to `sqldb-po-agent-test` in 0.14 s as the contained user `po_agent_test_runner` (not `dbo`). It used an ODBC connection string from app settings, with `Encrypt=yes` and `TrustServerCertificate=no`, and `SELECT 1` returned 1. The driver reported **18.07.0001**, the same version as the workstation's Windows driver, which the `--mssql` runs use.
    - The firewall was not changed for it. The connection must have come in through the existing `AllowAllWindowsAzureIps` rule (§10, CHECK item 5). That is inferred, not read from a log: the only other rule admits a single workstation address.
    - **What it does not prove:**
      - that the image keeps the driver. Microsoft updates the image. Re-confirm at the hosted rehearsal (§9 step 5), and pin nothing to the 18.7 file name;
      - that the production path works. Neither the production contained user nor `sqldb-po-agent` was used. The same server-level firewall rule covers both databases, so the network path should be the same, but that is untested.
  - If Driver 18 is ever absent, the fallback is a different SQL Server driver package, and that needs its own dual-dialect run (RUNBOOK §7, category E). Not needed today.

---

## 3. Configuration: every value, and where it goes

**Rules:**
- No values in this document, the repo or any log.
- Secrets go in **Key Vault**, reached from app settings by Key Vault references.
  - The reference is resolved by the Function App's system-assigned identity. Enabling that identity is within Contributor.
  - It is granted read access by a **vault access policy**, not an RBAC role: the access-policy model is configured on the vault itself, which Contributor can do. Choose **"Vault access policy"** as the permission model when creating the vault. Newer vaults default to Azure RBAC, which would need a role assignment.
  - **CHECK:** that no Azure Policy in `SLR-Pipeline-Production` requires the RBAC model.
  - **Fallback if it does:** keep secrets as plain app settings. They are encrypted at rest, but readable by anyone with Contributor on the resource group, and there is no audit of reads.
- Non-secret identifiers are plain app settings.
- **No `.env` file is deployed.** The code's `.env` loading is a harmless no-op only while the file is absent.
- GUID-shaped values (tenant, client and object ids) go only in app settings, **never in tracked files**. `test_no_credentials_in_tracked_files` refuses them, rightly (CLAUDE.md gotchas).

### 3.1 Read today, from `.env`, `~/.po-agent/.env` or `.env.production`

| Variable | Read by | Hosting | Notes |
|---|---|---|---|
| `GRAPH_CLIENT` | `config.GraphConfig` | App setting `real` | No default in code, by design. Setting it explicitly keeps that rule. |
| `GRAPH_TENANT_ID` | `config.GraphConfig` | App setting | |
| `GRAPH_CLIENT_ID` | `config.GraphConfig` | App setting | Same app registration as today. Its RBAC-for-Applications scope to `shipments@` does not depend on where the call comes from. **CHECK IN PORTAL:** whether any Conditional Access policy for workload identities restricts this service principal by location. |
| `GRAPH_MAILBOX` | `config.GraphConfig` | App setting | |
| `GRAPH_CERT_PATH` | `config.GraphConfig` | **Replaced** by `GRAPH_CERT_PEM`, a Key Vault reference | The private key. Code change in §2.3. |
| `GRAPH_CERT_PUBLIC_PATH` | `config.GraphConfig` | **Replaced** by `GRAPH_CERT_PUBLIC_PEM`, an app setting | Public certificate, not secret. |
| `GRAPH_CERT_THUMBPRINT` | `config.GraphConfig` | App setting | Validated against the pair. |
| `GRAPH_CERT_KEY_ID` | **Nothing in the code reads it** (asserted by `test_config`) | Not deployed | The Entra credential entry's id: "documentation, not configuration", kept so that a key rotation knows which credential entry to remove (`GRAPH-SETUP.md`). Record it beside the Key Vault secret's notes instead. |
| `NS_ACCOUNT_ID` | `NetSuiteConfig` | App setting | Sandbox 2's id for the hosted rehearsal, production's at cutover (§9). `.env.production` holds the production set. |
| `NS_CLIENT_ID` | `NetSuiteConfig` | App setting | Per account, like the above. |
| `NS_CERTIFICATE_ID` | `NetSuiteConfig` | App setting | Per account. |
| `NS_PRIVATE_KEY_PATH` | `NetSuiteConfig` | **Replaced** by `NS_PRIVATE_KEY_PEM`, a Key Vault reference | One key per account. Code change in §2.3. |
| `NS_PRIVATE_KEY_PASSPHRASE` | `NetSuiteConfig` | Key Vault reference, only if the key is encrypted | Not set in `.env` today. |
| `NS_JWT_ALGORITHM` | `NetSuiteConfig` | App setting | Defaults to PS256. |
| `NS_HTTP_TIMEOUT` | `NetSuiteConfig` | App setting `60`, or left unset | Defaults to 60 s. §6 is computed on 60. Do not lower it to fit the HTTP limit: under the 2026-11-30 decision no browser connection is held open while NetSuite is called (§6.2). |
| `ANTHROPIC_API_KEY` | `claude_extractor` (via `~/.po-agent/.env`) | Key Vault reference | |
| `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_CONFIG_DIR` | `claude_extractor.credentials_available` | Not set | Alternatives to the API key. Unused here. |
| `PO_AGENT_DB_URL` | `review_app/__main__`, `migrations/env.py` | **Key Vault reference** | `mssql+pyodbc://` to `sqldb-po-agent` as the production contained user, password included (§2.5). That is why it is a secret. It is deliberately unset in `.env` today (RUNBOOK §12 item 3), and this is where §12 item 3 is discharged. |
| `PO_AGENT_ALLOW_PRODUCTION_WRITES` | `write_path` | **Unset until §12 item 5**, then the production account id | Leaving it unset keeps every production write refused in code. |
| `PO_AGENT_UNRECORDED_WRITES` | `config`, used by `write_path` and the review app | **Key Vault reference:** the unrecorded-writes **blob's** URL (`https://<account>.blob.core.windows.net/unrecorded-writes/unrecorded-writes.jsonl`) with the container's SAS appended (§5). *Corrected 2026-12-07:* this said the container's URL. `config` opens the setting as one blob (`BlobClient.from_blob_url`), so a container URL names no blob and every append fails. | One setting read by both, in one app. That is RUNBOOK §11's "the writer and the review app must see the same file", satisfied structurally. |
| `PO_AGENT_REVIEWER` | `review_app.settings` | **Must NOT be set** | Replaced by §4. The hosted app refuses to start if it is set (§4.4), so a leftover cannot silently name the reviewer. |
| `PO_AGENT_TEST_DB_URL` | `dialect_target` | **Never set in hosting** | The harness drops every table on whatever it names. |
| `PO_AGENT_MIGRATE_CONFIRM` | `migrations/env.py` | **Never set in hosting** | Migrations are run by hand (§8). |

### 3.2 New settings this plan introduces

| Variable | Hosting | Purpose |
|---|---|---|
| `PO_AGENT_AUTH_MODE` | App setting `easyauth` | Selects identity from the sign-in (§4). Absent means local mode, which serves only on 127.0.0.1 with `PO_AGENT_REVIEWER`. |
| `PO_AGENT_APPROVERS` | App setting | Entra **object ids** allowed to record a verdict (§4.3). Values never go in tracked files. |
| `PO_AGENT_CSRF_KEY` | Key Vault reference | Key for the per-user CSRF token (§2.2). |
| `PO_AGENT_ATTACHMENT_STORE` | **Key Vault reference** | The attachments container's URL with a **container-scoped SAS** (§3.4). |
| `PO_AGENT_POLL_SINCE` | App setting, used for the first run only | The cold-start boundary (§2.4, §8).<br><br>**The timer wrapper must pass it as `since` ONLY when no watermark exists.** `poll_once(since=...)` overrides the watermark entirely, on every run (`poller.py`). Passed unconditionally, it re-reads from the cutover moment every hour, silently, because dedup makes the re-read look clean.<br><br>Test the effect, not the acceptance (CLAUDE.md, the `--from-beginning` gotcha): with a watermark present, the setting must not change the window. |
| `PO_AGENT_EXTRACT_LIMIT` | App setting | Messages extracted per timer run (§6). |
| `NS_PRIVATE_KEY_PEM`, `GRAPH_CERT_PEM`, `GRAPH_CERT_PUBLIC_PEM` | As in §3.1 | Replace the three path settings. |

### 3.3 Platform settings (not read by this code)

These are set by the platform or the deployment:
- `AzureWebJobsStorage`: a **connection string** (account key) for host storage, not identity-based. The timer's single-instance lock lives here.
  - *Changed 2026-11-18:* the identity-based form needs a **Storage Blob Data Owner** role assignment.
  - Contributor can read the account key (`listKeys`).
  - **CHECK IN PORTAL:**
    - whether this setting can itself be a Key Vault reference on Flex;
    - that the **deployment storage** is set to "connection string" authentication when the app is created, because the identity options there create role assignments.
- the Application Insights connection string;
- the Flex runtime and version, which are set on the plan, not as `FUNCTIONS_WORKER_RUNTIME`.

**CHECK IN PORTAL:** which classic app settings Flex rejects, when the app is created.

### 3.4 What the Function App needs, each granted without a role assignment

*Revised 2026-11-18. This listed four RBAC role assignments to the app's managed identity, none of which Contributor can make.*

| Access | How it is granted | Who can do it |
|---|---|---|
| Key Vault secrets | A vault **access policy** for the app's system-assigned identity (get secrets) | Kiko (Contributor) |
| Host storage (`AzureWebJobsStorage`, timer lock) | The storage account's **connection string** | Kiko (Contributor can list keys) |
| Attachments container | A **container-scoped SAS** issued under a stored access policy, so it can be revoked without rotating the account key. Read, write, create; no delete | Kiko |
| Unrecorded-writes container | A **container-scoped SAS** under its own stored access policy. **Add, create and read; no write, no delete**, so the app can append but can neither overwrite nor erase. *Corrected 2026-12-07:* this listed write. The code does not need it (an append needs add; the first-use create needs create), and write would let whoever holds the SAS replace the record. The blob is created by the app on first use, as an append blob: do not create it by hand | Kiko |
| Azure SQL | The production **contained database user** (§2.5), data rights only | Kiko, as server admin (SQL-level, not Azure) |
| NetSuite, Graph | Their existing certificate credentials, loaded from Key Vault | No change |

**The costs of this approach, accepted, and named so nobody "fixes" them by accident:**
- **More secrets to rotate:** the SQL password, the storage account key, and the SAS expiries. A SAS expiry is a hard outage for intake or for the unrecorded-writes record.
  - Set long expiries under the stored access policies.
  - Record each expiry in the RUNBOOK.
  - Alert ahead of each one (§9).
- **Shared-key access must stay enabled on the storage account.** **CHECK:** that no Azure Policy denies it.
- **A managed identity with RBAC would be cleaner,** with no keys and no expiries. If IT prefers to make those assignments, the alternative is listed in §10's request.

---

## 4. How the reviewer's identity reaches `verdict_by` (cutover item 8)

### 4.1 The mechanism

**App Service Authentication ("Easy Auth"), Microsoft Entra provider, configured on the Function App:**
- Require authentication.
- Unauthenticated browser requests are redirected to sign-in.
- The platform then passes the signed-in user to the app in request headers. `X-MS-CLIENT-PRINCIPAL` carries the claims as Base64-encoded JSON, with companion `-ID` and `-NAME` headers.
- **External requests cannot set these headers.** Only the platform does, and that is what makes them usable.

**CHECK IN PORTAL:** Easy Auth on Flex Consumption.
- A 2024 Microsoft answer said it was not enabled on Flex. The current migration guidance and recent user reports describe it working, but no Flex-specific page states it.
- Confirm it in the first spike. Still open after the 2026-11-30 spike, which did not test it.

### 4.2 Restricting it to named users: two layers

1. **Entra:** on the enterprise application behind the app's sign-in, set **Assignment required = Yes** and assign the named users. Anyone else is refused at sign-in. Easy Auth's `allowedPrincipals` (checked against the `oid` claim) is an equivalent platform-side list.
2. **In the app:** `PO_AGENT_APPROVERS`, a list of object ids. A signed-in user not on it gets a page saying they are not an approver, and nothing is recorded.

**Why both:** layer 1 is configuration in a portal nobody re-reads; layer 2 is tested code.

**Paula's ruling** (sole approver, no delegation; RUNBOOK §6 item 30) means **the production list is Paula alone**.

**DECISION (Kiko):** does anyone else need to *see* the queue (Kiko, for operations)? The app has no read-only mode, so anyone it admits can approve. Options:
- admit only Paula;
- build a view-only role (a small change: an allowlist for viewing, a separate one for verdicts).

For the hosted rehearsal against Sandbox 2 (§9), the approver list is Kiko, set in that environment's settings only.

### 4.3 From the request to the database

**Code change, the core of item 8.** A new `review_app/identity.py` reads the principal on every request that records a decision: approve, reject and leave as it is, which are the three `data` functions that take a reviewer today. "Send again" records no reviewer, but it writes to NetSuite, so gate it on an allow-listed sign-in as well. It:
- decodes `X-MS-CLIENT-PRINCIPAL`;
- takes the object id (`oid`, or its mapped claim name), the display name and the sign-in name (UPN);
- **refuses the request** if the header is missing, cannot be decoded, has no object id, or the object id is not in `PO_AGENT_APPROVERS`;
- returns a `Reviewer(oid, name, upn)`.

**What gets recorded:**
- `data.approve`, `data.reject` and `data.give_up` take that reviewer **from the request**, not from `settings.reviewer`.
- **`verdict_by`, `quantity_approved_by` and the `audit_log.actor` of `REVIEW_APPROVED`, `REVIEW_REJECTED` and `WRITE_GIVEN_UP`** record a readable form: `Name <upn>`. All three columns are `Unicode(320)`. SQL Server raises on an over-long value rather than truncating it, which would roll back the whole decision. So `identity.py` truncates the display name, never the UPN, to fit.
- The audit event's `detail_json` also records the **object id**, because names and UPNs change and the object id does not.
- No migration is needed.

**The page shows the signed-in reviewer.** "Reviewing as" comes from the request, not from start-up configuration.

### 4.4 Fail closed

- **Hosted app, at start-up:** if `PO_AGENT_AUTH_MODE=easyauth` and `PO_AGENT_REVIEWER` is set, refuse to start. If the mode is anything else while not bound to loopback, refuse to start.
- **Hosted app, per request:** no principal means no page, not a default.
- **DECISION (Kiko), defence in depth:** should the app also **validate the Entra ID token itself**? With the token store on, Easy Auth forwards it. The app would check its signature, issuer, tenant and audience. This holds even if Easy Auth is ever mis-set to allow anonymous traffic. Whether the principal headers are still stripped from outside traffic when Easy Auth is *off* is not documented in what was checked. Recommendation: **yes**. It is a small amount of code, and it removes the one way the identity could be forged.
- **Local mode is unchanged:** `PO_AGENT_REVIEWER`, loopback only. That is acceptable for development, never for production. Add a refusal so that **local mode will not start against a database whose name is `sqldb-po-agent`**, the same shape as the harness's name guard.

### 4.5 "Done" for item 8 (from RUNBOOK §12)

- Every reviewer field comes from the authenticated sign-in.
- `PO_AGENT_REVIEWER` decides nothing in hosting.
- **A test fails if a verdict can be recorded without an authenticated, allow-listed reviewer.** Cover: no header, a malformed header, an object id not on the list, and `PO_AGENT_REVIEWER` set in hosted mode.
- The tests forge the header. That is legitimate in tests, and exactly what the platform guarantees cannot happen from outside.

---

## 5. Durable storage for the unrecorded-writes record

**What it is for (RUNBOOK §11 decision 2; CLAUDE.md gotchas).** When a write reaches NetSuite and its `write_attempts` row cannot be written, the database is the thing that just failed. So the record goes somewhere else. The review app shows a banner while an entry says the write reached, or may have reached, NetSuite. A Function App's local disk is not durable and is not shared between instances, so the file cannot stay a file.

**Plan: an Azure Storage append blob**, one line of JSON per entry, the same format as today:
- `write_path` appends a block per entry. Append blobs take concurrent appends from several instances.
- The review app reads the blob for the banner, through the same `read_unrecorded_writes` parsing, which keeps unparseable lines rather than dropping them.
- `PO_AGENT_UNRECORDED_WRITES` holds the blob URL. Its handling becomes "a path locally, a blob URL in hosting", behind one small interface. The local file path keeps working.
- **It is deliberately not Azure SQL.** It must survive exactly the failure it records.
- **The existing last resort stays.** If the append also fails, `write_path` logs the entry in full at CRITICAL. In hosting that line lands in Application Insights, so **an alert on it is part of this plan** (§9). It is the only record in that case.
- **Protect the blob:**
  - turn on soft delete and versioning on its container;
  - give the app a SAS scoped to that container only, with add, create and read, but no write and no delete (§3.4; corrected 2026-12-07, it listed write);
  - "clear it by archiving" (RUNBOOK §9) becomes copy-then-reset, done by hand, unless decision 10 moves clearing into the review app (§2.4).

**CHECK IN PORTAL:** whether the storage account should be separate from the Function App's host storage. Recommendation: one account is acceptable, with separate containers and separate permissions.

---

## 6. Timeouts

### 6.1 The figures the timeouts must clear (from the code and RUNBOOK §11)

**One NetSuite request** (`netsuite_client._request`):
- up to 3 attempts, each with a 60-second timeout, plus 0.5 s and 1.0 s of backoff;
- so **about 181 s worst case** per request, plus a token request if one is due.

**One Approve** (`write_po_batch`):
- an opening read, up to `MAX_BATCH_REQUESTS = 3` PATCHes, and up to `CLOSING_READ_ATTEMPTS = 2` closing reads;
- so up to 6 requests, and **about 18 minutes in the theoretical worst case**.

**What has been measured:**
- about 11 s for a PO of any size;
- a 60-second stall on about 1 request in 15 (2026-11-02), production reads included;
- so one stall makes an Approve about 71 s, and two about 131 s.

**Extraction:**
- `claude_extractor` allows up to **900 s per model call**;
- one email can take several calls (classification, extraction, cross-checks).

### 6.2 The two limits that matter

**`functionTimeout` (host.json): set it to `01:00:00`.**
- Flex's default is 30 minutes, and there is no enforced maximum.
- One hour is comfortably above the 60-second stall and above the theoretical 18-minute Approve, so a write never dies mid-batch on the app's own timeout.
- It also lines up with the 60-minute grace the platform gives a run during scale-in.
- **A run cut short is safe:**
  - the poller stores each message in its own transaction;
  - `ingest_shipment` commits in separate steps: attachment and message bookkeeping, then the per-sheet verdicts, then the shipment and every row under it in one transaction. So a kill leaves no shipment or a complete one, **never a partial shipment**;
  - `extract_pending` marks the message extracted only after that. An unfinished message is taken again by the next run, and the duplicate check skips a shipment that did complete;
  - stored classification verdicts are replayed, not re-asked. RUNBOOK §6 item 31 reads the ingest steps this way; that is a reading of the code, not a test.
- **`PO_AGENT_EXTRACT_LIMIT` keeps each run short.** Start at 3 messages per run. The next hourly run continues.
- **CHECK, in the hosted rehearsal:** one unresolved 2026 Q&A thread reports a Flex timer stopped after 3-4 minutes despite a longer `functionTimeout`. Watch for it. The design tolerates it, but the run would make little progress.

**The HTTP limit: measured at 240 seconds on Flex (2026-11-30), whatever `functionTimeout` says.**
- Microsoft documents 230 s for an HTTP-triggered function that has not responded: the connection is cut at the front end. **Plan on the documented 230 s.** The measurement below shows the cut is real on this platform, and where it fell on this app.
- **How it was measured.** A sleep endpoint on `func-po-agent-spike` (`GET /api/sleep?seconds=N&tag=T`) sleeps for N seconds and then answers. It writes each invocation's record to the app's storage account (container `spike-sleep`) when it starts and again when it finishes. So whether the server side completed is known even when the response never arrives. It was run in two separate batches: the first from a Claude session's tools, the second from Kiko's terminal with `curl`.
- **Results:**

  | Requested sleep | Runs | What reached the client |
  |---|---|---|
  | 60 s | 2, one per batch | **Nothing at all, both times.** Unexplained, see below |
  | 200 s | 2, one per batch | Returned normally at about 202 s, both times |
  | 230 s | 1, second batch only | Returned normally, at 232 s |
  | 240 s | 2, one per batch | **504 from Azure's front end at about 240 s**, both times |
  | 300 s | 2, one per batch | **504 from Azure's front end at about 240 s**, both times |

  - **Eleven invocations in all:** the nine above, plus a 2-second and a 5-second check, one before each batch.
  - **The 240-second cut was observed four times:** 240 s and 300 s, in each of the two batches.
  - **All eleven invocations completed server-side**, according to their finish records. That includes the four that were cut and the two whose responses never reached the client. The cut ends the connection, not the function.
  - **The records are committed:** [`measurements/2026-11-30-flex-http-limit.json`](measurements/2026-11-30-flex-http-limit.json). It holds every record exported from the container, with each run's batch and client outcome. Invocation and instance ids are GUID-shaped, so they are replaced by letters that keep which runs shared an instance; the file says so.
  - **Where the records come from.** The client outcomes are as Kiko reported them. The second batch's 200 s return is not separately reported, so it is derived: the next request began 202.6 s after the 200 s run started. The first account of the first batch described its 300 s run as returning "nothing at all", and it is counted here among the four 240 s cuts. That run was last in its batch, so the records cannot settle which it was.
- **The two lost 60-second responses are unexplained.** One was lost in each batch, on different instance ids. They cannot be the front-end limit, because 200 s and 230 s came back. Because the loss recurred from Kiko's terminal, it is not explained by the first batch's client either. No explanation has been established. **What it means for design: a response can be lost far inside the limit,** so a request is not made safe by being short. An 11-second Approve (§6.1) could lose its response too.
  - **One clue from the records, an inference: neither loss failed fast.** After each lost 60-second call, the next request began 400.0 s later in the first batch and 600.4 s later in the second. These are gaps between server start records, not measured client times. They cannot tell a client that waited from one that gave up or was interrupted.
    - The second batch ran as one loop, with curl's limit at 700 s. A 600 s gap fits neither that limit nor a refusal.
    - The first batch's exactly 400.0 s looks like that client's own timeout. No client exit code or error is on record here. The second batch's loop printed curl's exit code to the terminal, so it can be added if it was kept.

**The long-Approve decision: DECIDED 2026-11-30 (Kiko).** It supersedes the two options that were listed here: (A) a write deadline inside `write_po_batch`, and (B) asynchronous writes queued for a later run.
- **Neither option addressed the problem.** The problem is not that the write takes too long. It is that the response does not arrive. A deadline still holds one connection open for up to three minutes, and the lost 60-second responses show a connection can fail well inside that.
- **The decision:** Approve returns immediately with a result page, and the write proceeds. The page polls a short status endpoint until the outcome is known. Each poll is short enough to survive. **The reviewer's experience is unchanged:** she approves, watches the result arrive, and sees each line's outcome before she leaves. No single connection has to last more than a second or two.
- **What stays as it is (RUNBOOK §11, Phase 4 decisions 2 and 3):**
  - approval per PO;
  - the write starts at once, not on a later run;
  - one batch PATCH per PO, with a re-read before it and after it;
  - the result page is rebuilt from `write_attempts` and the audit log, with "send again" and every existing outcome;
  - no new line state.
- **This confirms the write path's safety design; it does not change it.** The idempotency key, the re-read before writing, `write_attempts` and ALREADY_PRESENT all exist because a write can land while the caller never learns of it. The spike observed that shape directly: eleven invocations ran to the end, and for six of them the caller got a 504 or nothing. **That is now observed behaviour on this platform, not a precaution.** What the spike does not show is that a *second* run is safe: the safety design was built for one writer, and running the write apart from the request adds the cases below.
- **Progress, 2026-12-07 (Kiko): steps 2 and 3 are built, locally. The hosting layer is not.**
  - **The request side, step 2,** in `review_app/` (bullets below):
    - Approve records the verdicts and an UNCLAIMED request in one transaction, and hands the request to an injected dispatcher;
    - the status endpoint, `/po/{id}/status`;
    - the polling result page, with its five-minute bound;
    - "in progress" and "not started" kept apart, with "send again" and "leave as they are" suppressed while a write runs;
    - the lost-Approve redirect;
    - send-again re-dispatching an open request, or after FAILED opening a new one.
  - **The write execution path, step 3:**
    - **`write_worker.py`** runs each request in a thread (`dispatch`). It takes the claim with the conditional UPDATE, runs `write_po_batch` under it (each attempt names the request), renews the claim while the write runs, and finishes fenced on its token.
    - **The sweeper** (`sweep_once`, every minute) hands on lost dispatches and expired claims, up to three claims in all. At the cap it finishes the request FAILED, at ERROR.
    - **`write_requests.py`** holds every statement, each judged by the database's clock.
    - **`serve_review.py`** runs the review app locally with the dispatcher and the sweeper wired in.
  - **The import rule moved as the last bullet below predicted.** `review_app` calls no write function at all, and the scan now permits it nothing from the write side, `write_worker` included.
  - **Hosting still needs:**
    - the same wiring in `function_app.py`: the dispatcher in the HTTP app;
    - the sweeper on a timer, the existing hourly poll's or its own, since a Function App has no long-lived process to run `start_sweeper` in;
    - checking that a thread started by an HTTP invocation behaves on Flex as the spike's did.
- **What building it needs** (§9 step 2):
  - **A status endpoint.** It is read-only, rebuilt from the same records as `/po/{id}/result`, answers in a second or two, and sits behind the same sign-in as every other route (§4).
  - **Polling in the result page.** It keeps the existing progress messages at 20 s and 75 s, now driven by the polls (`review_app/templates/base.html`). A lost poll costs nothing, because the next poll asks again.
  - **Schema in place (2026-11-30, migration 0019): the `po_writes` table** carries both the marker below and the per-PO claim further down, with a claim expiry and one open request per PO enforced by the database. No code uses it yet; step 2 wires Approve, the worker and the status endpoint to it. **Its expiry must be longer than the longest write, or renewed while the write runs**, or a live write's claim can be taken over (the `schema.py` comment on the table). **Amended 2026-12-07, before merging:**
    - each `write_attempts` row can name its request (`po_write_id`);
    - a GIVEN_UP request names the person (`finished_by`);
    - a PO's request history is indexed.

    **Two rules for step 2 are written into the table comment** (Kiko, 2026-12-07):
    - a request that is open, never claimed, and older than a dispatch threshold is dispatched again, never reopened;
    - a request gets three claims in all (the first plus two takeovers), after which it is finished FAILED and shown to the reviewer, never retried.
  - **A durable "write in progress" marker.** Today a line with no `write_attempts` row reads "Approved, but not sent to NetSuite yet" (`review_app/data.py`). Once the write runs apart from the request, a write that is queued or mid-flight has no attempt row either. "In progress" and "never started" would then look the same. Approve must record that a write was started, **in the same transaction as the verdicts**, before it answers. The options were an audit event, which needs no new line state, or a column. Decided: neither; the `po_writes` row is the marker (below). If they are written separately, a crash between the two leaves an approved PO with no marker, and "send again" is offered for a write that may be running. The status endpoint reads that marker, and **"send again" is suppressed while a write is in flight**. Otherwise a reviewer who clicks it starts the double write described below.
    - **DECIDED 2026-12-07 (Kiko): no new column.** The marker is the `po_writes` row (migration 0019).
      - `started_at` says a write was asked for.
      - `claimed_at` says whether a worker has picked it up: NULL means Approve created the request and no worker has it yet, and set means a worker has it.
      - So **Approve opens the request unclaimed, and the worker takes the first claim.** This supersedes the same day's step 2 instruction to take the claim in Approve's transaction.
      - **Expiry, and every "now" in the claim rules, is the database's clock,** evaluated inside the conditional statement. It is never a timestamp the application sends.
      - Both decisions are written into the `po_writes` comment in `schema.py`.
  - **A bound on polling.** If no outcome arrives within a set time, the page stops polling and shows what the records say. A write that never started, or that started and never finished, is shown as such in plain words. Only then is "send again" offered. The page never polls forever.
  - **A background write that raises must still reach the reviewer.** Today `review_app/app.py` turns a raised `write_po_batch` into the "NetSuite may not have been updated" page. A write that runs apart from the request has no browser to show that page to. So the failure has to be recorded where the status endpoint and the result page read it, and logged at ERROR for the §9 alerts. Otherwise it is a silent failure. The unrecorded-writes banner covers only a failure to record an attempt, not this.
  - **A lost Approve response.** The Approve POST can lose its response like any other request. The page must recover without a second approval. For example, the POST records the verdicts and the write marker, then redirects to the result page, and a repeated Approve on a PO whose write is already started leads to that same result page. It must not lead to the fingerprint refusal, whose message would confuse here.
  - **DECIDED 2026-12-07 (Kiko): how the write keeps running after Approve has answered.**
    - **Step 3 triggers the write as an asyncio task or a thread, started before Approve's response. Never FastAPI's `BackgroundTasks`.**
    - **Why.** On warm instances both kinds of work survive the response for at least 60 s, observed twice per mode. `BackgroundTasks` defers the response until the work completes (§10, CHECK item 12).
    - **What recovers a write killed by a scale-in or recycle: the claim, the expiry and the takeover cap** (migration 0019; the rules in `schema.py`'s comment on `po_writes`).
      - A worker that dies leaves its claim to expire.
      - The expired request is then dispatched again and taken over, for at most three claims in all. At the cap it is finished FAILED and shown to the reviewer, never retried automatically.
      - A takeover after a write that DID land is covered by the write path's re-read and ALREADY_PRESENT.
    - **That recovery is now load-bearing, not a backstop.** How long untracked work survives once instances scale in is still open (CHECK item 12). So killing a write mid-flight is an expected event on this mechanism, not an edge case.
      - The sweeper that re-dispatches expired claims (the `po_writes` rules) has to be built with step 3, not after it.
      - The claim must outlive the longest write. It is renewed while the write runs, so the TTL itself is short: 5 minutes, renewed every 30 seconds (Kiko, 2026-12-07). A live write's claim lapses only after ten consecutive renewal failures, and a killed write is recovered within about 5 minutes.
    - **Supersedes** the earlier expectation here: a second, tracked invocation, with Approve enqueueing the PO for a queue-triggered function. That remains the fallback if the recovery path proves insufficient in the hosted rehearsal (§9 step 5).
    - **What the spike did and did not show.**
      - It showed that work started before a response runs on after it, on a warm instance, for 60 s.
      - Its earlier eleven completions (the HTTP-limit runs) showed only that an invocation runs to its end when its response is LOST.
  - **Two writes for one PO must never run at once. This is a design item, not only a test item.**
    - **A second run AFTER a write landed is covered:** its re-read finds the line moved off `current_quantity` and refuses it.
    - **Two runs at the SAME time are not covered.** A queue redelivering a message whose first invocation is still running, or a "send again" during a write, gives two runs. Both can pass the re-read before either PATCH lands, and both then send.
    - **The idempotency key does not help:** `write_po_batch` mints a fresh key for every PATCH request, inside its drop-and-resend loop (`write_path.py`). So a redelivered run sends new keys.
    - **So the build needs one of these:** a per-PO claim taken in the database before the write, so a second run stops at it; or keys derived from the queued message, so NetSuite sees the same keys on a redelivery; or both. A derived key has to be **per request, not per run**, for example the message id plus the request's index. A resend after a 400 carries a different body, and one key reused with a different body is a conflict, not a replay. Verify the chosen one in tests.
  - **The import rule moves on purpose.** `test_review_app_never_imports_netsuite_client` pins the review app's one call to `write_po_batch`. If the write runs in a function in `function_app.py`, the review app stops calling it. Change the test's permitted set deliberately, as the CLAUDE.md gotcha requires, and never delete the test.

---

## 7. The poller's timer schedule

**Recommendation: hourly, at a quarter past, in UTC.** The NCRONTAB is `0 15 * * * *`, with `run_on_startup=False` and `use_monitor=True`.

- **Why that cadence is enough.**
  - A slip is emailed when a container **ships**, weeks before it arrives (sea freight; RUNBOOK §4), and nothing is received against the PO in that time.
  - Volume is 10-20 emails a week.
  - So an hour's delay costs nothing. The architecture doc's "every 15-30 minutes" pre-dates knowing that slips come at dispatch.
- **Why it is not slower.** Hourly keeps Paula's queue current within her working day. It also keeps each run small (§6). A poll of an unchanged mailbox is one Graph request from the watermark.
- **Why not on the hour:** to stay off the platform's busiest minute.
- **Time zone.** On Linux Flex Consumption, `WEBSITE_TIME_ZONE` and `TZ` are **not supported**, and Microsoft warns that setting them can cause SSL and metrics problems. Schedules are UTC, which does not matter for an hourly schedule.
  - It will matter for the daily digest (Phase 4 decision 1, not built). That needs a UTC time chosen ahead of Paula's working morning, which shifts by an hour across daylight saving.
  - **CHECK:** Paula's time zone, when the digest is built.
- **Concurrency.** A timer trigger runs on one instance at a time, through a blob lease in host storage, and does not start again while a run is still going. So two runs never interleave on the watermark.

---

## 8. What stays local, what moves

### 8.1 Moves to Azure

| | Where |
|---|---|
| Polling and extraction | The timer function |
| The review app | The HTTP side of the Function App, behind sign-in |
| Attachment bytes | The blob container (§2.3) |
| The unrecorded-writes record | The append blob (§5) |
| Secrets (NetSuite and Graph private keys, Anthropic API key, CSRF key) | Key Vault |
| **The system of record** | **Azure SQL `sqldb-po-agent`**, migrated to head (0019 today) by hand before the app first runs against it |

### 8.2 Stays local

- **Development and the SQLite tests.** SQLite stays the fast local loop. **The SQL Server suite should move to Azure** (§8.5). Until it does, the full `--mssql` run is still made from a workstation before a merge (RUNBOOK §7). The `-test` and not-`dbo` harness guards are unchanged wherever it runs.
- **Migrations, run by hand.** From a workstation, with `PO_AGENT_DB_URL` and `PO_AGENT_MIGRATE_CONFIRM=sqldb-po-agent` set for that one command, as a database user with DDL rights. That is a separate identity from the app's data-only user. **Never from the Function App:** an app that can change its own schema at start-up has no human check on it.
- **The read-only scripts:** `scripts/probe_graph_auth.py`, `scripts/read_po_line_states.py` (the production re-read, §12 item 4) and `scripts/estimate_pre_existing_receipts.py`.
- **Key generation** (`generate_m2m_keypair.py`). Its outputs are imported into Key Vault, and the local copies stay outside OneDrive as now.
- **The run databases** in `~/po-agent-runs/`, as records of their runs (RUNBOOK §5).

### 8.3 `po_agent.db` is retired at this point

- **What it holds:** the 2026-09-14 hand-run poll of the seven test messages in `shipments@`, their extraction against Sandbox 2, and that mailbox's watermark.
- **Nothing in it is production state.** Its proposals are Sandbox 2's (RUNBOOK §8 lesson 31), and its messages are test forwards.
- **Do not copy anything from it into `sqldb-po-agent`.**
- Keep the file as a record: move it into `~/po-agent-runs/`.
- **DECISION (Kiko):** also remove the `sqlite:///po_agent.db` defaults, so nothing reaches it by accident. They are in `alembic.ini` and in the `--db` defaults of `poller.py` and `extract_pending.py`. Make `--db` required, as the review app already does. Recommended.

### 8.4 The first hosted poll against production

- The production database has no watermark, so the first run is a cold start.
- **What `shipments@` holds** (dry run, 2026-11-30; RUNBOOK §6 item 11):
  - **the seven test messages** of 2026-09-09 to 09-14, including the seeded "Shipment updates" that mixes three vendors;
  - **91 messages from Paula's forwarding rule,** live since 2026-11-19, about 13 a day, up to the newest on 2026-11-30.
- **The 91 are a write-off. Never ingest them.**
  - **Every one arrives as an item attachment:** the original email attached to Paula's forward, not its files. Confirmed on 2026-11-30 (`#microsoft.graph.itemAttachment`). The poller cannot fetch an item attachment's content, so a real poll would record all 91 as unprocessable under migration 0018, with one review-app banner entry each.
  - **Only about a third are shipment-related.** The rest are POs and order changes, trims and packaging, payments, and inspection reports.
- **Every message the rule delivers stays unprocessable until its forward mode changes** (decision 9). So the write-off grows with every forward until then. It is not a fixed 91.
- **Set `PO_AGENT_POLL_SINCE` after BOTH of these:** the cutover moment, and the first forward made in the corrected mode. Then neither the test mail nor the write-off is ever ingested. Verify the boundary with a dry run before the first real poll: no message older than it may be listed.
- **Locally, the same applies now.** `po_agent.db`'s watermark is still 2026-09-14, so any real (non-dry) poll against it would take in all 91. Do not run one. A dry run is safe.
- **DECISION (Kiko):** alternatively, empty the mailbox before cutover, of test mail and the write-off alike. Doing both is the safest.
- **How vendor mail reaches `shipments@`: answered 2026-11-30.** Paula's forwarding rule, live since 2026-11-19. **Still open (decision 9): its forward mode and its scope.** Both need settling before cutover, or the hosted poller has nothing it can read.

### 8.5 The SQL Server test suite should run in Azure, not from a workstation

**Recommendation (Kiko, 2026-11-18): run the `--mssql` suite from a machine in Azure, in West US 2, not over the workstation's internet path.**

**The evidence** (RUNBOOK §8 lesson 33, full `--mssql` runs). The last two full runs were from Kiko's laptop on 2026-11-18, one on Basic and one with the test database scaled to S1. Neither was clean, and every failure and re-run in both was the database link, not the database.
- **Basic (`39e4d48`):** 2 failed, 7 connection retries, 16 re-runs, 38 minutes. The errors were:
  - `08S01`, an established connection dropping mid-statement (on `DROP VIEW` and `INSERT`);
  - "This Connection is closed" while a connection was being set up.
- **S1 (`a1693d2`):** 2 failed, 2 connection retries, 11 re-runs, 33 minutes. The errors were:
  - `08001` login timeouts ("could not open a connection");
  - "This Connection is closed" during set-up.
- **Neither log contains a resource-limit error** (10928, 40501, 40613) or an assertion failure. Quadrupling the tier's capacity reduced the counts somewhat, but did not remove the failures.
- **Where the logs don't reach:** they record the errors of the tests that FAILED. Tests that passed on a re-run left no traceback, so their errors are known only to be link-class (the harness re-runs nothing else).
- **What it points at:** a link that cannot be opened, or drops once open, while the server is not short of capacity, points at the network path between the workstation and Azure. That is an inference from two runs, not a measurement. **Step 1 below is what turns it into one.**

**Why it matters beyond the test suite:**
- **A slow, noisy server run discourages running it.** The policy needs it before every merge (RUNBOOK §7).
- **Re-runs hide things.** The harness re-runs link failures, and a run with many re-runs is one in which a real failure is easier to miss. The policy's rule ("a run with re-runs is not a clean run") then costs an isolated re-run of every listed test, which is more time over the same link.
- **It doubles as a rehearsal of production's own path.** The hosted Function App will reach `sql-po-agent-prod` from inside Azure, in the same region. A suite run from there tests the network path production will use, which a laptop run cannot.

**The steps:**
1. **Measure first.** Run the full suite once from an Azure machine in West US 2 against `sqldb-po-agent-test`, at Basic, and compare it with the two laptop rows in lesson 33: retries, re-runs, failures, wall time.
   - **If it is clean, or near it,** the inference holds: adopt the Azure runner and update RUNBOOK §7 and CLAUDE.md ("Dual-dialect runs") to say where the run is made.
   - **If it fails the same way,** the cause is not the workstation's path. Look at the server side instead, starting with its connection logs, before spending more on tiers.
   - Scale the test database back to Basic for that comparison, so it tests one change at a time. **CHECK:** whether it is still S1.
2. **What to run it on, all within Contributor on `PO-Agent-Prod`** (no IT request needed):
   - **(A) A small Linux VM** (burstable B-series), deallocated when not in use. The simplest option: clone the repo, install ODBC Driver 18 and the venv, and run the same commands as today. **Recommended for the measurement**, and possibly to keep.
   - **(B) A container job** (Azure Container Instances, or a Container Apps job) built from an image with ODBC Driver 18. Cleaner to repeat, but more to build.
     - Pulling from a registry needs either the registry's admin user, or an `AcrPull` role assignment. The role assignment is beyond Contributor, so use the admin user.
   - **(C) A GitHub Actions self-hosted runner** on (A). This would run the suite automatically before a merge, but registering a runner is a GitHub repository-admin action, not an Azure one.
   - **Azure Cloud Shell is not suitable.** Its sessions end when idle, well short of a 30-minute run, and they do not run in this resource group's network.
3. **Rules that move with it:**
   - **The connection string stays out of the repo.** `PO_AGENT_TEST_DB_URL` carries the test runner's password: on the machine, it is read from Key Vault or a protected environment file, never from a tracked file.
   - **The harness guards are unchanged:** `*-test` names only, never as `dbo`.
   - **The repo holds third-party vendor data** (RUNBOOK §5: it must stay private), so the machine's disk holds it too. Keep the machine in `PO-Agent-Prod`, with no public inbound access beyond what is needed to reach it. Prefer Bastion, or a just-in-time SSH rule.
   - **Allow the machine through the SQL server's firewall** (within Contributor). With the VM in a VNet, a VNet rule or private endpoint is better than an IP rule, and it is the same choice production faces (§10, CHECK item 5).
     - **Today a machine in Azure needs no rule of its own,** because the server already admits any Azure address (`AllowAllWindowsAzureIps`, read 2026-11-30; §10 CHECK item 5). Do not rely on that. Whether that rule stays is open (§10 decision 12). Give the runner its own rule, so the runner keeps working if that rule is removed.
   - **Run it on the hosting Python version** (§2.6). The same machine then also answers "does the suite pass on the Python version Flex will run".
4. **Keep logging every full run in lesson 33's table,** with where it was run from, so laptop rows and Azure rows can be told apart.

---

## 9. Order of work (when it is built)

1. **Spike, in a throwaway Function App in the target region.** Confirm, before writing the real thing:
   - the Python version builds remotely. **Confirmed 2026-11-30 for 3.14** (§2.6);
   - ODBC Driver 18 is present and connects to `sqldb-po-agent-test` as a contained database user (the test runner), with the connection string in app settings. **Confirmed 2026-11-30** (§2.6);
   - Easy Auth works on Flex in this tenant, and the principal header arrives. *Not yet tested;*
   - `AsgiFunctionApp` takes a timer trigger beside the ASGI app. *Not yet tested;*
   - temporary storage is writable, and how large it is. *Not yet tested;*
   - where Flex cuts a long HTTP request. **Measured 2026-11-30: at 240 s, by Azure's front end, observed four times over two batches** (one reclassified; caveat in §6.2). All eleven invocations completed server-side. Two 60-second responses never reached the client, with no explanation established. This led to the long-Approve decision (§6.2).
   - whether work started before a response keeps running after it. **Answered 2026-12-07 for warm instances** (§10, CHECK item 12).
     - An asyncio task or a thread: yes, for at least 60 s, observed twice per mode.
     - FastAPI's `BackgroundTasks`: no. It holds the response until the work is done.
     - How long untracked work survives a scale-in is still open, so the write relies on its recovery path (§6.2).

   Delete the spike afterwards.

   **Found while setting up the spike (2026-11-30), relevant to the real build:**
   - **Application Insights could not be created with the app.** The portal put its Log Analytics workspace in `DefaultResourceGroup-WUS2`, where Kiko has no rights. For the real app, create the workspace in `PO-Agent-Prod` first and point Application Insights at it (CHECK item 6).
   - **A Flex app's hostname is not `<app name>.azurewebsites.net`.** The spike's was `func-po-agent-spike-<random suffix>.westus2-01.azurewebsites.net`, and `az functionapp show --query defaultHostName` returned nothing for it. Read the hostname from the deploy output or the portal's Overview page. The Easy Auth redirect URI in the IT request (§10 request item 1) has to use this real hostname, so it cannot be filled in until the real app exists.
   - **The first health check after deploy timed out** at 100 s, and the retry found the host running. The cause was not established; a cold start is likely. It may recur on the real app's first deploy.
   - **Setting a secret app setting from a script:** `az ... appsettings set --settings NAME=value` passes the value through `az.cmd`, so `cmd.exe` parses it, which can alter characters such as `%`, `^`, `&` and `!`. It is also visible in the process list. The spike set its password through the management API from a script instead, which read, extended and rewrote the settings in memory. In the real build the secrets are Key Vault references, so this applies only until then.
   - **Consecutive requests mostly landed on different instances.** The eleven sleep invocations ran on nine distinct instances. Only two pairs of back-to-back runs shared one ([measurements file](measurements/2026-11-30-flex-http-limit.json)). This is the case the per-process CSRF token cannot survive (§2.2): a page served by one instance is routinely posted to another.
   - **A response can vanish with no error at either end.** In the HTTP-limit measurement, both lost 60-second calls completed server-side, while the client received nothing: no status code and no gateway page. Anything that depends on a response arriving must be able to ask again. §6.2 builds that in.
2. **Code changes (§2-§5), behind settings,** with the local mode unchanged. Each one with tests:
   - the store interface (local and blob);
   - the PEM settings;
   - the append-blob record;
   - identity from the request, with the item 8 tests;
   - the CSRF change;
   - the cold-start setting;
   - the pool settings and their counter;
   - Approve answering at once, the status endpoint, the polling result page, and the tracked invocation that runs the write (§6.2).

   SQLite for logic, `--mssql` for categories A-E (RUNBOOK §7), and the full suite on the hosting Python version before merging.
3. **Provision:**
   - resource group and region;
   - storage account (host storage, deployment container, attachments container, unrecorded-writes container);
   - Key Vault;
   - Application Insights;
   - the Function App, with its system-assigned identity enabled for Key Vault references only;
   - the Key Vault access policy, the storage connection string and the two container SAS (§3.4), with **no role assignments**;
   - the production contained database user, created as server admin (§2.5);
   - Easy Auth's configuration on the app (Contributor). The Entra side (app registration, assignment) is in the IT request (§10).
4. **Alerts, which are part of the first deploy, not later** (build plan Phase 4 item 8):
   - the CRITICAL unrecorded-write log line;
   - a timer run that logs an ERROR, including the cold-start refusal;
   - no successful timer run for, say, three hours;
   - a SAS or the SQL password approaching its expiry or rotation date (§3.4). An expired SAS stops intake or the unrecorded-writes record outright.
5. **Hosted rehearsal on Sandbox 2:**
   - NetSuite settings point at `1321665-sb2`;
   - **a separate rehearsal database, `sqldb-po-agent-rehearsal`** (decision 6, decided 2026-12-07): Basic tier, on `sql-po-agent-prod`, with its own contained user (§2.5). It is permanent: after cutover it stays as the staging environment for testing changes before they reach production. Never `sqldb-po-agent`, which stays ring-fenced (RUNBOOK §5), and never `sqldb-po-agent-test`;
   - the real mailbox, read-only;
   - Kiko as the only approver;
   - approve one PO end to end, and read the result page and the Sandbox 2 system note;
   - watch the result page reach the outcome by polling, and reload it mid-write to confirm a lost page costs nothing;
   - confirm the step 4 alerts fire, including one for a background write that raised.
6. **Cutover, by RUNBOOK §12.** Switch the NetSuite settings to production and `PO_AGENT_DB_URL` to `sqldb-po-agent`. Then items 4-8 in order:
   - item 4 (re-read production) before anything is approved;
   - items 5-6 at the moment of cutover;
   - item 7's production system-note check after the first write;
   - item 8 holds from the first request.

   The approver list becomes Paula alone.

---

## 10. To check in the portal, and decisions for Kiko

**CHECK IN PORTAL (facts the repo cannot give):**
1. **Flex availability, and the Python versions with remote build,** in **West US 2**: `sqldb-po-agent`'s region, confirmed 2026-11-18 (RUNBOOK §5). Use `az functionapp list-flexconsumption-runtimes --location westus2 --runtime python`. **Partly answered 2026-11-30:** Flex is available in West US 2, and Python 3.14 builds remotely there (§2.6). Other versions were not checked.
2. **The production database's idle-connection behaviour,** for `pool_recycle`. Its tier is now confirmed: Basic, 2 GB maximum, in resource group `PO-Agent-Prod`, subscription `SLR-Pipeline-Production`, West US 2 (RUNBOOK §5, 2026-11-18).
3. **ODBC Driver 18 on the Flex Python image.** Sources conflict. **Observed once, 2026-11-30, by the spike:** present (18.07.0001), and it connected to the test database (§2.6). Not settled until the hosted rehearsal re-confirms it.
4. **Easy Auth on Flex in this tenant.** Sources conflict on Flex specifically. Also:
   - the Entra side is in the IT request below;
   - **the user object ids** for `PO_AGENT_APPROVERS` (app settings only, never in the repo).
5. **Azure SQL network access.** The current firewall rules; whether "allow Azure services" is on; and whether a private endpoint with VNet integration is wanted (Flex supports VNet integration). Flex outbound addresses are not fixed.
   - **Partly answered 2026-11-30: the server already accepts connections from any Azure address.** Read with `az sql server firewall-rule list` and `az sql server show` on `sql-po-agent-prod` before the §9 spike. Nothing was changed.
     - **`AllowAllWindowsAzureIps` (0.0.0.0-0.0.0.0) is present.** That is the portal's "Allow Azure services and resources to access this server". It admits traffic from any Azure address, in any customer's subscription, not only this one's. A login is still required.
     - **It predates this work,** and nothing in the repo records who set it or why. It is server-level, so it covers `sqldb-po-agent` (production) as well as `sqldb-po-agent-test`. Leave it exactly as it is until the decision below is made. Removing it could break something that relies on it.
     - **The only other rule** is a single-address rule for one workstation, named `ClientIp-2026-9-21_10-21-57` after its creation date.
     - **Public network access is Enabled.**
   - **Still open:** whether a private endpoint with VNet integration is wanted.
   - **DECISION (Kiko), open: whether production keeps accepting connections from any Azure address** (decision 12 below). The hosted app would reach the server through this rule today, with no further change. The alternatives are a VNet rule or a private endpoint, with the rule removed once nothing depends on it.
   - The server is in `PO-Agent-Prod`, so its firewall rules are within Contributor.
   - A VNet and private endpoint created inside `PO-Agent-Prod` are within Contributor too. Only a VNet or private DNS zone owned elsewhere is an IT item (below).
6. **Whether a Key Vault and an Application Insights or Log Analytics workspace already exist,** and who receives alerts. If no workspace exists in `PO-Agent-Prod`, create one there first: the portal's default is `DefaultResourceGroup-WUS2`, which Contributor on `PO-Agent-Prod` cannot write to (found 2026-11-30, §9 step 1).
7. **Conditional Access for workload identities** on the Graph app registration's service principal: would calls from Azure be blocked? This is an IT question (request item 5).
8. **NetSuite:** any IP-address restriction on the integration record, the role or the account that would refuse calls from Azure's outbound addresses.
9. **Which classic app settings Flex rejects,** and the instance memory size and temporary storage per size.
10. **Whether Mail.Send has been granted** (Phase 4 decision 1). Not needed for this plan, but it decides when the digest can follow. Already with IT since 2026-10-21 (request item 6).
11. **Where Flex cuts a long HTTP response.** **Answered 2026-11-30:** Azure's front end cut the response at about 240 s, observed four times over two batches. One of the four is reclassified; §6.2 has the caveat. Microsoft documents 230 s, and the plan uses 230 (§6.2). Every invocation ran to completion server-side.
    - **Still open: why two 60-second responses never reached the client.** One was lost in each batch, on different instances, with no explanation established. Neither appears to have failed fast: the next request began about 400 s and 600 s later respectively. That is an inference from server start times (§6.2). curl's exit code distinguishes an empty reply (52) from a reset (56) from a timeout (28). It should be on record for any re-run. Watch for lost responses in the hosted rehearsal (§9 step 5). The polling design tolerates a lost poll, but a pattern would be worth understanding before cutover.
12. **Whether work started by an HTTP function survives after the function has returned its response,** on Flex. This decides how the write keeps running once Approve has answered (§6.2).
    - **ANSWERED 2026-12-07 for warm instances (Kiko), from the spike.** It does survive:
      - **an asyncio task or a thread started before the response keeps running for at least 60 seconds afterwards;**
      - observed twice per mode, at 16:31 and 17:39 UTC;
      - every run did all 31 of its ticks: 30 came after the client had its response, the last 60.3 s after it, and each run finished cleanly.
    - **FastAPI's `BackgroundTasks` does NOT survive the response,** and must not be used for the write.
      - Under `AsgiFunctionApp`, the response is held until the background work completes.
      - The client got its 200 after 63.5 s and 63.6 s on a 60-second run, 0.0 s after the last tick, and no tick came after it.
      - So it is the synchronous write with a different name, and it would meet the same 240 s cut.
    - **How it was measured.** `GET /bg?mode=task|thread|bgtasks&tag=T` on `func-po-agent-spike`:
      - it writes a record to the app's storage container `spike-bg` before responding, then rewrites it every 2 s for 60 s;
      - each run's ticks were compared with the time its response reached the client;
      - the code is `C:\dev\po-agent-spike\function_app.py`, outside the repo.
    - **Still open: how long untracked work survives once instances scale in.** These were warm instances, and none was scaled in or recycled within 60 s. Nothing here shows that the platform keeps an instance alive for work it is not tracking. A real write is about 11 s, a minute or two when NetSuite stalls, and up to about 18 minutes in the theoretical worst case (§6.1). **That is why the write's recovery path matters** (§6.2, the decision below).
    - **Supersedes:**
      - the expectation that the answer would be no;
      - "confirm it against Microsoft Learn before building, not from the spike". Kiko took the answer from the spike, for warm instances, on 2026-12-07.
      - The queue trigger stays the fallback if the recovery path proves insufficient.

**ONE REQUEST TO IT: everything this plan needs beyond Contributor on `PO-Agent-Prod`.**

The plan is built to need as little as possible here (§3.4). Every Azure resource is created and configured with Contributor, and no RBAC role assignment is needed. What is left is mostly Entra and subscription scope. Send it as one request.

1. **Entra app registration for the review app's sign-in (Easy Auth).** Easy Auth's "create new app registration" uses the creator's own Entra rights. Needed: either confirm Kiko may register applications in the tenant, or IT creates it.
   - **Redirect URI:** the Function App's `/.auth/login/aad/callback`.
   - **Delegated permission:** `User.Read`. Admin consent is needed if user consent is restricted.
2. **The enterprise application behind it: "Assignment required = Yes",** and assignment of the named users. In production that is Paula alone. For the Sandbox 2 rehearsal it is Kiko (§4.2).
   - If Kiko is made an owner of that enterprise application, he can manage the assignments afterwards without coming back to IT. **Ask for that.**
3. **Subscription-scope checks on `SLR-Pipeline-Production`:**
   - **Resource providers** `Microsoft.Web`, `Microsoft.Storage`, `Microsoft.KeyVault`, `Microsoft.Insights` and `Microsoft.OperationalInsights` are registered. Registering one is a subscription-level action.
   - **Flex Consumption quota in West US 2** for this subscription. There are community reports of `ServerFarmCreationNotAllowed` on new subscriptions.
4. **Azure Policy:** confirm nothing assigned to the subscription or resource group blocks this plan, or grant exemptions:
   - **storage shared-key access**, needed for the connection string and SAS (§3.4);
   - **the Key Vault access-policy model**, needed if a policy requires the RBAC model (§3);
   - **public network access** on SQL, storage or Key Vault, if a policy denies it. That would force the private-endpoint route in CHECK item 5.
5. **Conditional Access for workload identities:** does any policy restrict the Graph app registration's service principal by location or network? It will call Graph from Azure, not from Kiko's laptop (CHECK item 7).
6. **Graph `Mail.Send`,** scoped to `shipments@`. Already requested on 2026-10-21 (Phase 4 decision 1). Not needed to host. It decides when the daily digest can follow.
7. **Networking, only if the private-endpoint route is chosen and the VNet or private DNS zone lives outside `PO-Agent-Prod`:** Network Contributor on that VNet, or IT creates the endpoint.
8. **Only if IT prefers managed identity to keys, SAS and a SQL password.** That is cleaner, with no secrets to rotate, but these are the role assignments Contributor cannot make, and the steps beyond Contributor that come with them:
   - **Key Vault Secrets User** on the vault, if the vault uses the RBAC model;
   - **Storage Blob Data Owner** on host storage;
   - **Storage Blob Data Contributor** on the attachments and unrecorded-writes containers;
   - **an Entra admin on `sql-po-agent-prod`,** so that a contained user can be created from the app's identity.

   If IT agrees, §2.5, §3 and §3.4 revert to the identity-based form.

**Not needed from IT (so nobody asks):**
- **Creating the Function App, storage account, Key Vault, Application Insights and alerts** in `PO-Agent-Prod`.
- **Enabling the app's system-assigned identity, and the vault access policy.**
- **SQL firewall rules on the existing server.**
- **The production contained database user:** SQL-level, as server admin.
- **A machine in `PO-Agent-Prod` to run the SQL Server suite from** (§8.5): a VM or a container job, with a firewall rule on the SQL server.
- **Deploying the code from Kiko's workstation with his own sign-in** (`func azure functionapp publish`).
  - A CI pipeline deploying from GitHub with workload-identity federation would need an app registration and a role assignment. It would be a later, separate request.

**DECISION (Kiko):**
1. ~~**Approve beyond 230 s:** option A, a write deadline (recommended), or option B, asynchronous writes, which reverses Phase 4 decision 2 (§6).~~ **DECIDED 2026-11-30 (Kiko), and neither option.** Approve returns immediately with a result page, and the write proceeds. The page polls a short status endpoint until the outcome is known, so no connection lasts more than a second or two (§6.2). The mechanism that keeps the write running is still to settle (CHECK item 12).
2. **Validate the Entra ID token in the app as well as trusting Easy Auth's headers** (recommended, §4.4).
3. **Whether anyone besides Paula needs to see the queue in production,** and therefore whether a view-only role is built (§4.2).
4. **One always-ready instance for the HTTP group,** or accept cold starts (§2.2).
5. **The `pool_pre_ping` reading:** a counter in logs in hosting satisfies the CLAUDE.md condition, and the harness is untouched (§2.5).
6. ~~**Where the hosted rehearsal's database lives** (§9 step 5).~~ **DECIDED 2026-12-07 (Kiko): its own database, `sqldb-po-agent-rehearsal`, Basic tier, on the same server.**
   - **Not `sqldb-po-agent`:** rehearsal proposals would contaminate the real record. This also retires the alternative of rehearsing there and rebuilding it empty.
   - **Not `sqldb-po-agent-test`:** the harness drops every table in the database it names.
   - **It is permanent, not dropped after cutover.** After cutover it becomes the **staging environment**: where a change is tested, hosted, before it reaches production. This replaces the plan's earlier recommendation, "dropped after cutover".
7. **Retire the `po_agent.db` defaults,** making `--db` required (§8.3).
8. **Old mail in `shipments@` at cutover:** the seven test messages and the write-off of item-attachment forwards. Use `PO_AGENT_POLL_SINCE`, emptying the mailbox, or both (§8.4).
9. **How vendor mail reaches `shipments@` in production** (RUNBOOK §6 item 11), before cutover.
   - **Answered 2026-11-30: Paula's forwarding rule,** live since 2026-11-19. It delivered 91 messages by 2026-11-30, about 13 a day.
   - **Still open: the rule's forward mode.** Today it forwards each email as an attachment, and the poller can read none of them (§8.4). It has to deliver the vendor's files as file attachments. A redirect or an inline forward both should, and a redirect also keeps the vendor's own From address. Confirm the chosen mode with a dry run and one attachment-type check (`#microsoft.graph.fileAttachment`) before relying on it.
   - **Still open: the rule's scope.** About a third of the 91 are shipment-related. The rest are POs and order changes, trims and packaging, payments and inspection reports. Narrowing the rule cuts model calls on documents the classifier sets aside anyway. It also keeps finance correspondence, such as payment threads, out of a mailbox the tool reads.
10. **Clearing the two operator-only banners, before hosting:** the unrecorded-writes banner and the unprocessable-message banner, decided together (§2.4).
    - (A) Signed-in clear actions in the review app (recommended).
    - (B) Banners addressed explicitly, so the approver knows which part is hers, with clearing staying an operator action through a sanctioned route to production.

    Settle "who may clear" together with the view-only question (decision 3).
11. **Where the SQL Server test suite runs** (§8.5). First, one measured run from an Azure VM in West US 2, compared with the laptop runs. Then a VM (recommended to start), a container job, or a GitHub self-hosted runner. And whether the test database goes back to Basic for the comparison.
12. **Whether `sql-po-agent-prod` keeps accepting connections from any Azure address in production** (CHECK item 5).
    - `AllowAllWindowsAzureIps` is on today (read 2026-11-30). It predates this work, and it covers both the production database and `sqldb-po-agent-test`.
    - Keep it, or move to a VNet rule or private endpoint and then remove it.
    - Before removing it, find out what relies on it.

---

## Sources (Microsoft Learn, checked 2026-11-18)

- Flex Consumption plan (languages, instances, always ready): https://learn.microsoft.com/en-us/azure/azure-functions/flex-consumption-plan
- Create and manage Flex Consumption apps: https://learn.microsoft.com/en-us/azure/azure-functions/flex-consumption-how-to
- Functions hosting and scale (timeouts, the 230-second HTTP limit): https://learn.microsoft.com/en-us/azure/azure-functions/functions-scale
- Runtime and language versions: https://learn.microsoft.com/en-us/azure/azure-functions/functions-versions and https://learn.microsoft.com/en-us/azure/azure-functions/supported-languages
- Timer trigger (single-instance lease, UTC, time-zone settings unsupported on Linux Flex): https://learn.microsoft.com/en-us/azure/azure-functions/functions-bindings-timer
- HTTP trigger and `AsgiFunctionApp`: https://learn.microsoft.com/en-us/azure/azure-functions/functions-bindings-http-webhook-trigger and https://learn.microsoft.com/en-us/python/api/azure-functions/azure.functions?view=azure-python
- Easy Auth, user identities and headers: https://learn.microsoft.com/en-us/azure/app-service/overview-authentication-authorization, https://learn.microsoft.com/en-us/azure/app-service/configure-authentication-user-identities, https://learn.microsoft.com/en-us/azure/app-service/configure-authentication-provider-aad
- Consumption to Flex migration (Easy Auth note, maximum instances below 40 for HTTP): https://learn.microsoft.com/en-us/azure/azure-functions/migration/migrate-plan-consumption-to-flex
- Key Vault references: https://learn.microsoft.com/en-us/azure/app-service/app-service-key-vault-references
- Storage considerations and file access on Flex: https://learn.microsoft.com/en-us/azure/azure-functions/storage-considerations, https://learn.microsoft.com/en-us/azure/azure-functions/concept-file-access-options
- ODBC driver on Linux: https://learn.microsoft.com/en-us/sql/connect/odbc/linux-mac/installing-the-microsoft-odbc-driver-for-sql-server?view=sql-server-ver17

**Community reports cited above (not official):**
- Easy Auth 503s on Flex: https://learn.microsoft.com/en-us/answers/questions/6023897/azure-functions-flex-consumption-intermittent-http
- A Flex timer cut short: https://learn.microsoft.com/en-sg/answers/questions/5900705/timer-trigger-on-flex-consumption-gets-terminated
- Python 3.14 remote build on Flex: https://learn.microsoft.com/en-us/answers/questions/5946219/python-3-12-version-is-unsupported-by-orx-build
- ODBC on Linux Functions: https://learn.microsoft.com/en-us/answers/questions/1531593/using-pyodbc-from-azure-function-do-i-need-to-inst
