# PO Update Automation — System Architecture

**Project:** Automate NetSuite Purchase Order updates from vendor shipping documents. The tool writes the line **quantity** only. The receipt dates (expected, updated, override) are Paula's, entered by hand, and the tool never writes them (since 2026-11-02; §6.3).
**Owner:** Paula (Supply Chain Manager) — end user / approver. Kiko — build owner.
**Status:** Began as the scoping doc for handoff to Claude Code. Phases 1-3 are built; hosting and production cutover are not (`RUNBOOK.md` §2 and §11). Sections not marked as corrected describe the design as scoped.
**Last updated:** 2026-11-18. The database tier, the intake mailbox, the review and approval design, and the trigger design in §4 were reconciled with what was built.

---

## 1. Problem statement

Paula records purchase orders in NetSuite when they're placed. Vendors (e.g., Inprotex, via freight forwarders like UPS Supply Chain) later send shipping update emails with a packing slip (multi-tab Excel) and a shipping advice (PDF) attached, once goods actually ship. These documents contain the real, final quantities and shipping dates per PO/style/color/size — which often differ from what was originally entered in NetSuite.

Today Paula manually reads these documents and edits each NetSuite PO by hand, at the item-line level:

- **Quantity** (within the specific PO)
- **Expected Receipt Date**
- **Override Expected Receipt Date**
- **Updated Receipt Date**

Goal: automate the reading and matching, leave a human-reviewed approval step before anything writes to NetSuite, and (ideally) trigger off of forwarded/received vendor emails rather than manual file upload.

## 2. What we've already validated (this session)

- Built and tested `parse_packing_slip.py` against a real vendor file (`0626建躍空運成衣 (SD-219國外)Invoice_Packing.xlsx`, `PACKING` tab) and a real shipping advice PDF. It correctly extracts, per PO#/style#/color/size: quantity, plus shipment ETD/ETA, HAWB, and invoice number.
- Cross-checked all 77 extracted line totals by hand against the vendor's own summary email — 100% match.
- Attempted to connect Cowork's NetSuite sandbox connector. Diagnosed (see §6) that the account's OAuth 2.0 integration record is scoped to a proprietary "NetSuite AI Connector Service" permission that isn't assignable to custom roles in this account — blocked pending NetSuite admin/support action.
- Decided on required guardrails with Paula/Kiko: **sandbox before production**, and a **permanent (not temporary) lightweight human review/approve step** before any NetSuite write.

## 3. Two architecture options

### Option A — Cowork-native (what we prototyped with)

Uses Claude's built-in Cowork connectors (NetSuite, Microsoft 365/Outlook), Cowork scheduled tasks for polling, and Cowork artifacts for a review screen. No separate hosting.

**Pros:** nothing to host or maintain; reuses OAuth sessions already set up; fastest path to a working demo; zero incremental infrastructure cost.

**Cons:** scheduled tasks run as discrete agent invocations (no persistent process), so there's no true real-time email trigger — only periodic polling; no dedicated database/audit trail beyond Cowork's memory and task list; review UI is limited to what a Cowork artifact (sandboxed HTML) can do; tied to Cowork's session/rate-limit model; harder to hand off to someone else to operate independently of a Claude Desktop session; the NetSuite connector's OAuth setup is locked to an interactive, human-in-the-browser login flow that has to be re-authorized periodically (refresh token validity is 48 hours on the integration record we inspected) — not ideal for something meant to run unattended.

### Option B — Standalone agentic service via the Anthropic API (recommended)

A small, purpose-built backend application (built with Claude Code) that owns the whole pipeline: email intake, parsing, NetSuite read/write, review workflow, and an audit trail. Claude (via the Anthropic API) is used inside the pipeline for the steps that need flexible judgment — not for the whole app.

**Pros:** true automation is possible (webhook-triggered, not just polled); persistent database for audit/history/rollback; direct, scriptable NetSuite REST integration authenticated via machine-to-machine OAuth (no repeated interactive browser logins — this specifically sidesteps the exact problem we hit with Cowork's connector, see §6); a small dedicated review UI (or even simpler, an email-approval flow) that isn't constrained by Cowork's sandboxed artifact environment; can be extended to more vendors, more document formats, and more NetSuite fields over time without depending on a chat session; runs unattended on a schedule or event trigger.

**Cons:** real engineering effort (see build plan doc); needs a small amount of hosting infrastructure and secret management; someone has to own monitoring/maintenance once it's live; slightly more moving parts to get right initially (Graph API app registration, NetSuite Integration record, database schema).

### Recommendation

Build **Option B**. Option A was the right way to validate the parsing logic and NetSuite requirements cheaply (which we did), but a system a supply chain manager will rely on daily shouldn't be dependent on someone having a Claude Desktop session open, and shouldn't need re-authorizing a browser OAuth flow periodically. The Anthropic-API-based service is the version worth actually running in production.

## 4. Recommended architecture (Option B)

```mermaid
flowchart TD
    A[Vendor email arrives<br/>shipments@ shared mailbox] -->|Timer trigger, poll every 15-30 min| B[Intake service]
    B --> C[Attachment extraction<br/>xlsx + pdf]
    C --> D{Known vendor format?}
    D -->|Yes| E[Deterministic parser<br/>openpyxl / pdfplumber]
    D -->|No / ambiguous| F[Claude-assisted extraction<br/>Anthropic API]
    E --> G[Normalized line items<br/>PO#, style, color, size, qty, dates]
    F --> G
    G --> H[NetSuite matcher<br/>find existing PO + item lines]
    H --> I[Diff engine<br/>old vs proposed values]
    I --> J[(Database:<br/>shipments, proposed_changes,<br/>audit_log)]
    J --> K[Review screen<br/>web app, per PO]
    K -->|Approve: a write request; the page polls| L[NetSuite write-back<br/>one batch PATCH per PO]
    K -->|Rejected| J
    L --> M[Result page<br/>per line]
    L --> J
```

*Corrected 2026-11-18.* The diagram showed Paula's own mailbox, email approval through an HTTP trigger, and a confirmation notification. The design is now:
- the `shipments@` shared mailbox (§4.1, Intake);
- a review web app where Approve starts the write and the result page polls for it, per line (`RUNBOOK.md` §11, Phase 4 decisions 2-3; synchronous until 2026-12-07);
- a once-daily digest email, which only says changes are waiting, not built (decision 1).

The polling job is built. The timer trigger that would run it unattended is not, because there is no hosting yet.

### 4.1 Components

**Intake service**
**The intake reads a dedicated shared mailbox, `shipments@`, never Paula's own** (corrected 2026-11-18; decided 2026-08-24, built and closed with Phase 2 on 2026-09-14).
- **How it is scoped.** An Entra ID app holds Microsoft Graph `Mail.Read` (app-only), scoped to that one mailbox by **RBAC for Applications**. The scoping is observed, not asserted: `scripts/probe_graph_auth.py` reads `shipments@` and is refused (`403 ErrorAccessDenied`) on a second mailbox.
- **How mail reaches it.** Paula's forwarding rule, live since 2026-11-19 (`RUNBOOK.md` §6 item 11). Its forwards arrive as item attachments (forwarded emails, not files), which the poller cannot read. So the 91 it had delivered by 2026-11-30 are a write-off, and the rule's forward mode and scope are still open. The mailbox also holds seven historical test forwards from September.
- **The code.** `poller.py` and `graph_client.py`.
- **Superseded:** "direct app-only access to her own mailbox" (Paula, 2026-08-10). Graph's `Mail.Read` application permission is mailbox-level, not folder-level, so that would have exposed her whole inbox to the service. Her willingness to allow it did not make it the right scope (§7; `RUNBOOK.md` §6 item 11).

**Confirmed volume is 10–20 shipment emails/week — polling is sufficient and is the recommended approach; a real-time Graph webhook subscription is not worth building for this volume** (it adds a public HTTPS endpoint and subscription-renewal logic for a use case where a 15–30 minute delay is a non-issue). A scheduled job checks the mailbox for new messages on that interval: all of `shipments@`, not one folder, from a watermark with an overlap. Revisit only if actual volume grows well beyond this range.

**Parsing layer**
**Confirmed by Paula: every vendor sends a completely different packing slip layout.** That rules out "one deterministic parser per vendor" as the primary strategy — it doesn't scale, and every new vendor would block on new engineering work. Build order, revised accordingly:
- **Primary path — Claude-powered extraction**: send the sheet's structure (cell grid, not an image) to Claude with a prompt describing the target schema (PO#, style, color, size, qty), and have it return structured JSON. This is the actual "agentic" piece, and it's now the default path for essentially all vendors, not an edge-case fallback.
- **Fast path for Inprotex specifically**: reuse `parse_packing_slip.py`, already built and validated against a real Inprotex file (100% match against the vendor's own summary email). Free, fast, no LLM call — keep it for this one known-good format, but don't invest further in writing more vendor-specific deterministic parsers beyond it.
- Any row the Claude-powered extractor isn't confident about should route to the review step flagged as low-confidence rather than being silently guessed — same "never fail silently" principle as unmatched PO lines (§4.1 Matcher).
- **Decided by Paula (2026-08-10): the packing list is the only authoritative document. Final inspection reports (or any other QC document) are never a data source, even when they contain data the packing list lacks.** No fallback to the inspection report, ever, even when it has the needed field.
- **CORRECTION 2026-08-10 (same day, follow-up):** the "Symmetry's packing list has no size breakdown" finding from earlier today was based on a non-representative sample. Paula's own words: **"Symmetry sends a packing list, and it's usually included in the same batch of documents with the invoice and inspection report. It does include the size breakdown, I can forward one to you if it wasn't in the initial example that I sent."** The file tested (`SD #1720, 1721 INVOICE, PACKING LIST.pdf`) was evidently the invoice, or an incomplete/atypical set — not Symmetry's normal packing list. **Action needed before this is fully validated: get the actual packing list document from Paula for this same shipment (PO 1721 / W600001) and re-run the extractor against it.** Until that happens, don't treat "Symmetry's packing list lacks size data" as a confirmed vendor characteristic — it was an artifact of testing against the wrong file. The `NEEDS_ATTENTION`-when-unresolvable behavior below stays as a permanent defensive default for *any* vendor's packing list that genuinely lacks size detail, but it's a fallback for an edge case now, not the expected outcome for Symmetry specifically. **Consequence, unchanged as a general rule: when a vendor's packing list doesn't resolve to individual style-colour-size lines, that shipment must be flagged `NEEDS_ATTENTION` for Paula to enter manually — never inferred from a non-packing-list source, and never proportionally split across sizes as a guess.**

**Matcher**
Calls NetSuite's REST Record API to look up each parsed PO number, then aligns parsed (style, color, size) to the PO's existing item lines. **Match key confirmed live against sandbox (§6):** exact match on `custcol_sd_tmpl_style` (or equivalently `custcol_cmo_parentitem.refName`) for style, plus `custcol_product_color.refName` and `custcol_product_size.refName` (size-normalized — see §6) for color/size. Prefer these dedicated fields over parsing the Item display name (e.g. "M120246 : M120246-Waterman Polo-TID-S") — the display name is still useful for human-readable logging and as a cross-check, but the exact-match custom fields are the authoritative key. `matcher.py` already implements this.

**Diff / staging**
Computes a proposed new **Quantity** per line, compared with what is currently in NetSuite, under the rules in `RUNBOOK.md` §4: quantities accumulate, receipts are compared rather than added to, and nothing is proposed below ordered except the factory's final count. It writes a `proposed_changes` record per line, in whatever state the matcher assigned. Nothing touches NetSuite yet.

*Corrected 2026-11-18:* this said it also computed the three receipt-date fields. **No date is proposed or written** (Kiko, 2026-11-02; §6.3 and `RUNBOOK.md` §4, "Dates are never written").

**Review & approve**
Human-in-the-loop step, permanent by design (per Paula's and Kiko's decision this session).

**Built: a review web app, approval per PO** (corrected 2026-11-18). This is the "small dashboard" option below.
- **The app.** `review_app/`, built 2026-09-30, is a FastAPI app with a queue and a page per PO, running locally on 127.0.0.1 with no login for now. The reviewer it records is therefore an unauthenticated label (`PO_AGENT_REVIEWER`), and **a sign-in that establishes the reviewer's identity is a cutover prerequisite** (`RUNBOOK.md` §12 item 8).
- **Approve and Reject are per PO** (Paula, 2026-09-16). Lines that can't be changed are left out of Approve and listed. Reject requires a reason and confirms what it covers first.
- **Approve writes to NetSuite** and shows a result page, line by line. From 2026-11-02 the write ran while she waited. Since 2026-12-07 Approve records a write request and returns at once, and the result page polls for the outcome (Deployment Plan §6.2). A worker thread claims the request and writes, and a sweeper retries what a dead worker left, up to three claims in all, then marks it FAILED for the reviewer (`write_worker.py`; run with writes through `serve_review.py`).
- **Requirements:** `PO-Update-Automation-Phase3-Requirements.md`. Decisions: `RUNBOOK.md` §11.

**The two options as first set out, kept for the reasoning:**
- ~~*Simplest*: an email digest with an approve/reject link **per PO**, no custom UI to build.~~ **Abandoned.**
  - Approval happens in the review app. Email carries only a once-daily digest saying changes are waiting, with no approve or reject link (`RUNBOOK.md` §11, Phase 4 decision 1).
  - The per-line approval decided on 2026-10-21 was itself superseded on 2026-11-02 (decision 5): approval stays per PO.
- *Small dashboard*: a lightweight internal web page listing pending shipments with a diff table and Approve/Reject buttons. Closer to what the sample spreadsheet from this session (`Proposed_PO_Updates_SD-219.xlsx`) shows, but interactive and persistent instead of a one-off file. **This is what was built.**

**Decided by Paula (2026-08-10): receipt dates are never auto-proposed.** She determines Expected Receipt Date and Updated Receipt Date herself: "it's a receiving date and includes buffers", not the vendor's port ETA or any other vendor-stated date. The vendor's ETD/ETA are shown as reference only.
- **Since 2026-11-02 the tool writes no date at all, and the review step asks for none** (Kiko; §6.3). Paula enters receipt dates in NetSuite herself.
- The date form this section once called for was built and then removed. Approve is a plain approval of quantities.

**NetSuite write-back**
On approval, calls NetSuite's standard REST Record API to apply the approved quantities. No RESTlet is needed: sublist edits through the standard API were confirmed on 2026-08-04 (§6). `write_path.write_po_batch`:
- re-reads the PO;
- sends one batch PATCH carrying `quantity` only;
- re-reads the PO and reports what actually landed, line by line.

Every attempt is recorded in `write_attempts`, and the outcome in `audit_log` (`RUNBOOK.md` §11, Phase 4 decision 2). *Corrected 2026-11-18:* the RESTlet question was still listed here as open.

**Audit log / database**
Every shipment processed, every proposed change, who approved it and when, and the NetSuite write result — stored durably (Azure SQL Database, Basic tier; see §4.2). This is something Option A can't really give us.

**Notifications**
~~Confirms success/failure back to Paula (and optionally Kiko) — email or Teams message.~~ **Decided 2026-10-21** (`RUNBOOK.md` §11, Phase 4 decisions 1-2): a once-daily email digest to the approver when changes are waiting, blocked on Graph `Mail.Send` scoped to `shipments@`, with no notification until then. Write success and failure are shown on screen per line when she approves, not sent afterwards.

### 4.2 Tech stack (decided 2026-08-05)

| Layer | Choice | Why |
|---|---|---|
| Backend | Python (FastAPI) | Parsing code (openpyxl, pdfplumber) is already Python; Anthropic's Python SDK is first-class |
| **Hosting** | **Azure Functions, Consumption (serverless) plan.** Not provisioned as of 2026-11-18: every run is started by hand on Kiko's laptop | See "Hosting & trigger decision" below |
| **Trigger** | **Timer trigger (poll every 15–30 min)** for intake. ~~HTTP trigger (approval-link clicks)~~: approval is in the review web app, not by link (corrected 2026-11-18) | See below |
| Email intake | Microsoft Graph API | Straight Down already uses M365/Outlook |
| NetSuite | SuiteTalk REST Web Services | Confirmed available on the account; standard REST API handles the sublist writes directly, no RESTlet needed (§6) |
| LLM | Anthropic API (Claude) | Flexible-format extraction, human-readable change summaries |
| Database | **Azure SQL Database, Basic tier (DTU)**: `sqldb-po-agent` (production) and `sqldb-po-agent-test`. ~~Serverless compute tier~~ was the plan (corrected 2026-11-18) | See below |
| Review UI | **v1 built 2026-09-30: a FastAPI web app** (`review_app/`), **approve/reject per PO** (confirmed by Paula 2026-09-16; see `PO-Update-Automation-Phase3-Requirements.md` §6). Approve writes to NetSuite: synchronously from 2026-11-02; since 2026-12-07 it records a write request and returns at once, a worker thread writes, and the result page polls. It runs locally today (127.0.0.1, no login). How it is hosted is not decided. A sign-in that establishes the reviewer's identity is required before cutover (`RUNBOOK.md` §12 item 8), and how it is implemented is not decided | Keeps v1 scope small. **Not per shipment:** one Inprotex sheet interleaves six POs, so a shipment-level click fires writes across unrelated orders (§6.2). No date is written, so Approve needs no date input (§6.3) |

#### Hosting & trigger decision

**Hosting: Azure Functions, Consumption plan.**
Straight Down is already an M365/Entra ID shop — that's a hard requirement anyway for the Graph API mailbox access this pipeline needs, so Azure hosting doesn't add a new vendor relationship. Consumption plan means Straight Down pays per execution, not for an always-on server: at 10–20 shipments/week plus a poll every 15–30 minutes, the monthly compute cost is a few dollars, and there's no VM to patch, size, or leave running idle. No server to maintain is also the easiest line to defend to a non-technical approver.

**Database: Azure SQL Database, Basic tier (DTU)** (corrected 2026-11-18). Server `sql-po-agent-prod`, two databases:
- `sqldb-po-agent`, production, ring-fenced until cutover;
- `sqldb-po-agent-test`, the `--mssql` test target, measured at Basic, 5 DTU (`RUNBOOK.md` §5 and §8 lesson 33).

Basic does not auto-pause. The production database's tier was confirmed in the portal on 2026-11-18: Basic, 2 GB maximum, West US 2 (`RUNBOOK.md` §5). The serverless compute tier planned here (auto-pause when idle, auto-resume on the next query) is not what was provisioned.

The reasoning for a managed database still holds. Azure Functions' compute is stateless and ephemeral between invocations, so a locally stored SQLite file isn't a good fit: there's no durable disk to keep it on between runs. A small managed relational database fits the data model (§5) without redesign. Locally, SQLite remains the fast test loop and the format of the run databases.

**Trigger design** (corrected 2026-11-18; the second trigger belonged to the approve-by-link design, which was abandoned):
1. **Timer trigger**, every 15–30 minutes. It polls `shipments@` via Graph API for new vendor shipping emails, then runs parsing, matching and diff, and writes the proposed changes. **Not built**: there is no hosting. The job it would run is built (`poller.py`, then `extract_pending.py`), and today it is started by hand. The once-daily digest it would also send is blocked on Graph `Mail.Send` (`RUNBOOK.md` §11, Phase 4 decision 1).
2. ~~**HTTP trigger**: handles the "Approve" / "Reject" link click from that review email, then executes (or skips) the NetSuite write-back.~~ **Abandoned with approve-by-link.** There is no approve or reject link in any email. Approve and Reject are form submissions in the review web app, and Approve writes to NetSuite in that request, while she waits, showing the result per line (Phase 4 decision 2). How the review app is hosted is not decided. That it authenticates its user is decided: a sign-in establishing the reviewer is a cutover prerequisite (`RUNBOOK.md` §12 item 8). How it does so is not decided. It is a FastAPI app, not a Functions HTTP trigger as written.

~~This two-trigger split avoids building a persistent server process just to keep a webhook connection alive, while still giving an instant response to Paula's click rather than waiting for the next poll cycle.~~ The instant response this was for now comes from the review app's synchronous Approve.

**Secrets convention (established during Phase 1):** the M2M private key lives at `C:\Users\<user>\.po-agent\keys\` — deliberately *outside* the `PO Agent` project folder, because that folder is OneDrive-synced. A private key placed inside it would sync to Microsoft's cloud and be inherited by anyone the folder is ever shared with, which is not acceptable for a credential that authenticates as a NetSuite service account. Only the public certificate (safe to expose) gets uploaded to NetSuite; the private key never leaves the local machine. Keep this convention for any future secrets this project accumulates (Graph API app credentials, Anthropic API keys, etc.) — nothing that authenticates should live inside the synced folder.

## 5. Data model (draft)

*Corrected 2026-11-18: this is the scoping-era draft, kept for the record.* The built schema is `schema.py`, at the head migration (`RUNBOOK.md` §2 and its "Last updated" line name it), with its reasoning in `PO-Update-Automation-Schema-Rationale.md`. In particular, the `proposed_*_date` and `proposed_override_flag` fields below were never built: no date is proposed or written (§6.3).

```
shipments
  id, source_email_id, vendor_name, invoice_no, hawb, mawb,
  etd, eta, received_at, status

proposed_changes
  id, shipment_id, po_number, item_id (NetSuite internal id, once known),
  style_number, color, size,
  current_quantity, proposed_quantity,
  current_expected_receipt_date, proposed_expected_receipt_date,
  proposed_override_flag, proposed_updated_receipt_date,
  status (PENDING_REVIEW | APPROVED | REJECTED | APPLIED | FAILED)

audit_log
  id, proposed_change_id, actor (system | Paula | Kiko),
  action (parsed | matched | approved | rejected | applied | error),
  detail, timestamp
```

## 6. NetSuite integration notes (lessons learned this session — important for whoever builds this)

- The account has both **sandbox** (`1321665-sb2`) and **production** instances — build and test everything against sandbox first.
- Custom roles need: `Transactions > Purchase Order` = Edit, `Lists > Items` = View, `Lists > Vendors` = View, `Setup > REST Web Services` = Full, and `Setup > Log in using OAuth 2.0 Access Tokens` (checkbox, confirmed required for M2M specifically — see below).
- **FINAL CONFIRMED PERMISSION SET for `PO Update Automation (M2M)` (2026-08-12)**, after the collection-query investigation closed:

  | Subtab | Permission | Level | Why |
  |---|---|---|---|
  | Transactions | Purchase Order | Edit | read + write the PO item sublist |
  | Lists | Items | View | resolve item/style references |
  | Lists | Vendors | View | read the PO's vendor |
  | Setup | REST Web Services | Full | use the REST API at all |
  | Setup | Log in using OAuth 2.0 Access Tokens | (checkbox) | required for the role to be *selectable* in M2M setup |
  | Setup | **Custom Lists** | View | read `customlist_psgss_product_size` (the size value list) |
  | Reports | **SuiteAnalytics Workbook** | **Edit** (the only level offered) | **gates all collection `GET`, `?q=` filtering and SuiteQL** |

  **Why SuiteAnalytics Workbook is required, and why that is not obvious:** it is the single gate on *every* record COLLECTION endpoint — `GET /purchaseOrder?limit=1`, `?q=` filtering, and `/query/v1/suiteql` — while **single-record `GET`/`PATCH` by internal id is not gated by it at all**. So the role could read and write PO line items perfectly while every list/search/query call returned `400 USER_ERROR`. That asymmetry is the diagnostic signature: by-id works, collections don't. Confirmed as the sole cause by bisect — `Lists > Subsidiaries` and `Lists > Accounts` were added in the same batch, then removed, and collection GET still returns 200 without them.

  **Why Custom Lists is separate, and three things worth knowing:** it lives on the **Setup** subtab (not Lists, despite governing what are called lists), it is **not** `Custom Record Entries` (that governs custom *records*), and custom lists carry **no per-list role restriction** — granting it exposes every custom list in the account, not just the size list. Unlike the collection failures this one names itself: `403 INSUFFICIENT_PERMISSION`, *"You need the 'Custom Lists' permission"*.

  ~~**Open least-privilege check before production:** whether **View** suffices is untested.~~ **RESOLVED 2026-09-09 — `Edit` is the only level this permission offers.** The role editor's level dropdown for `Reports > SuiteAnalytics Workbook` has no `View` option, so `Edit` is the **minimum NetSuite permits** rather than a compromise. Oracle's documentation says *"set the access to Edit"* rather than describing a range. The pipeline only reads, so the instinct that `Edit` looks too broad is sound — there is simply no narrower level to grant, and a planned retest was cancelled rather than run. **Do not re-open.**

  **Tried and NOT required for collection access** — two tiers of confidence, kept distinct on purpose:
  - *Confirmed unnecessary:* `Lists > Subsidiaries`, `Lists > Accounts` (added then removed, still 200), and the `Web Services Only Role` checkbox (confirmed harmless in **either** state, for both authentication and the by-id write path; unchecking it did not restore collection access).
  - *Probably unnecessary, but the elimination is not sound:* `Transactions > Find Transaction` (View) and `Lists > Perform Search`. Both were tested and reported as ruled out, but **neither was verified as actually saved onto the role** — the exact failure mode that hid SuiteAnalytics Workbook for five probe cycles (see RUNBOOK §8). Since SuiteAnalytics Workbook alone is sufficient, neither is needed regardless; just don't cite these two as proven-irrelevant.
- **"Web Services Only Role" depends on which OAuth grant type you're using — these are opposite recommendations, don't conflate them:**
  - **Interactive Authorization Code Grant** (what Cowork's connector uses): leave it **unchecked**. This flow requires an actual browser login screen, and checking this box blocks that login entirely — this is what caused the failures we hit this session.
  - **Client Credentials (M2M) grant** (what the standalone build should use, see below): there's no browser login at all — authentication happens via a signed JWT assertion, never an interactive session. **Confirmed 2026-08-04, empirically tested:** checking "Web Services Only Role" on the "PO Update" role does NOT break M2M authentication or the write path — `test_phase1_writeback.py` passed identically with it checked. **Keep it checked** as the hardened, confirmed-correct configuration for this role going forward.
- **Confirmed finding (2026-08-04):** the Setup permission **"Log in using OAuth 2.0 Access Tokens"** is required for M2M specifically — without it, the role doesn't even appear as a selectable option on NetSuite's OAuth 2.0 Client Credentials (M2M) Setup screen. This wasn't part of the original permission list (worked out against the interactive flow) and was deliberately left off at first to test whether it was actually needed — it is. It's still a login permission, not a data permission, so it doesn't widen what the role can read/write, only whether it can authenticate via this flow at all. Now folded into the standard role permission list above as the fifth required permission.
- **M2M requires a valid (entity, role, integration) triple for the certificate mapping** — NetSuite's Client Credentials grant ties a certificate to an existing employee record, not just a role. **Confirmed: a dedicated new Employee record for this consumes a paid NetSuite user license**, which contradicts the build plan's original $0-incremental-cost assumption. **Decision: don't create a new employee — attach the "PO Update" role to an existing, already-licensed employee instead** (Kiko's own). The dedicated-employee idea was only ever a cleaner-audit-trail nice-to-have, not a technical requirement of the M2M flow itself. Trade-off accepted: NetSuite's own employee-identity audit trail won't distinguish this pipeline's automated writes from Kiko's manual ones — but the pipeline's own `audit_log` table (§5, under the application's own control) can and should make that distinction itself (`actor` = "system" vs. "Kiko"), which is arguably more reliable anyway. Revisit a dedicated licensed service account later if audit clarity becomes more important once this runs in production.
- The existing "Claude AI" integration record in this account is configured as an **OAuth 2.0 Authorization Code Grant, Public Client**, scoped only to a proprietary **"NetSuite AI Connector Service"** permission — not "REST Web Services." That permission isn't currently assignable to custom roles in this account (not found in the role permission picker), which is why every role we tried (Administrator and a purpose-built custom role) failed authorization identically. This is specific to *Cowork's* pre-built NetSuite connector, not a constraint on a custom-built integration.
- **For the standalone build, don't reuse that integration record or grant type.** Create a *new* NetSuite Integration record scoped explicitly to `REST WEB SERVICES`, using the **OAuth 2.0 Client Credentials (Machine-to-Machine) grant** — visible as a checkbox on the Integration record we inspected — tied to a dedicated, least-privilege role (the "PO Update" role permissions above). M2M auth uses a certificate instead of an interactive login, so there's no browser consent screen, no "choose a role" failure mode, and no repeated re-authorization — well suited to an unattended, scheduled service. This avoids the entire class of problem we hit this session.
- **Resolved this session, live-tested in sandbox:** the standard NetSuite REST Record API *does* support editing Purchase Order item-line sublist fields directly — no RESTlet needed. Confirmed via `ns_getRecordTypeMetadata('purchaseOrder')` (none of the four target fields are read-only) and a live round-trip test against real sandbox PO 8489541 (PO# 1662, line 18 / M120246-TID-3X): updated `quantity` (2→99), `expectedReceiptDate` (2026-07-15→2026-06-27), `custcol_override_expected_receipt` (false→true), and `custcol_sd_updatedreceiptdate` (null→2026-06-27) in a single `PATCH`-style call, read the record back to confirm, then reverted all four values to their originals. Confirmed field names/types for the write-back implementation:
  - `quantity` — number
  - `expectedReceiptDate` — string, ISO date (`YYYY-MM-DD`)
  - `custcol_override_expected_receipt` — boolean, custom field (title "Override Expected Receipt")
  - `custcol_sd_updatedreceiptdate` — string, ISO date, custom field (title "Updated Receipt Date")
  - Target a specific line with its `line` number (integer, from the existing record) inside `item.items[]`.
- **Also resolved:** style-color-size is **not** a matrix item with variants — it's a separate child Item record per SKU (`matrixType: "CHILD"`, with a `custcol_cmo_parentitem` pointing back to the parent style, e.g. style `M120246` → children `M120246-Waterman Polo-TID-S`, `...-M`, `...-L`, etc.). `custcol_product_color` and `custcol_product_size` are reference fields (id + refName) on each line, not free text — match on `refName`, not on parsing the item display name.
- **New finding, needs handling in the matcher:** NetSuite's canonical size labels don't match the vendor's labels one-to-one. NetSuite stores `2X` / `3X` (confirmed via `custcol_sd_tmpl_size_run: "S,M,L,XL,2X,3X"` on a real item), while Inprotex's packing slip uses `XXL` / `XXXL` for the same sizes. `matcher.py` needs a size-code normalization step before matching, or it will silently miss-match or false-flag every 2XL/3XL line as `NEEDS_ATTENTION`. **Already fixed in `matcher.py` (`SIZE_ALIASES`).**
- **CFO-vs-least-privilege-role caveat: now fully closed (2026-08-04).** The original live write test (above) ran under the CFO role via Cowork's interactive connector — a temporary workaround, not proof the actual least-privilege role could do the same write. That question is now answered: **Claude Code re-ran the identical write/verify/revert test (PO 8489541, line 18) authenticated via real M2M/JWT under the actual "PO Update" role, and it passed.** All four fields (`quantity`, `expectedReceiptDate`, `custcol_override_expected_receipt`, `custcol_sd_updatedreceiptdate`) wrote correctly with no silent discards, verified by reading each field back individually, then reverted cleanly. No field-level access restriction exists on either custom column for this role. This closes the last open validation step in this section — Phase 1's core exit criterion is met.
- **New finding: NetSuite doesn't reliably use HTTP 403 for permission refusals.** A genuine permission-denied response came back as **HTTP 400** with body `USER_ERROR: Your current role does not have permission to perform this action.` — not 403. Any error-handling/classification logic in the write-back component (and anywhere else calling NetSuite's REST API) needs to check for this specific error shape, not just HTTP status codes, or permission problems will be misclassified as generic request errors.
- ~~**New finding, blocks Phase 2's PO-number-to-internal-id resolution**~~ **RESOLVED 2026-08-12 — the missing permission was `Reports > SuiteAnalytics Workbook`.** See the permission table above for the full reasoning and the diagnostic signature. Collection `GET`, `?q=` filtering and SuiteQL are all gated by that one permission; by-id `GET`/`PATCH` never was.
- **A printed PO number is not a tranId (2026-08-12).** Vendors print the bare number; NetSuite stores `PO0001662`. `?q=tranId IS "PO0001662"` and the unquoted form both return `200` with `totalResults=1` (id `8489541`) — quoting is optional and neither form is preferred. `?q=tranId IS "1662"` returns `200` with `totalResults=0`: it executes correctly and matches nothing, which a naive caller misreads as "PO not found". Across the eight real documents every rendering carries the bare number (`PO#1662`, `PO NO : 1720`, `PO NO  :1720`, `PO NO. : 1721`, bare `1720` in a table cell) and **not one uses NetSuite's stored form** — so the transformation is extract digits → zero-pad → prefix, derived from Setup > Company > Auto-Generated Numbers rather than inferred from one sample. Full prerequisites and the extraction risk (a bare four-digit number needs column-header context; carton counts and quantities look identical to a page-wide regex) are in RUNBOOK §6.
- **NetSuite does NOT derive `expectedReceiptDate` from the override pair (2026-08-12, sandbox-tested).** The finding stands as a fact about NetSuite. Its conclusion below ("write all three together") is **superseded 2026-11-02: the tool writes no date at all** (§6.3). Worth stating because the opposite is the natural assumption: the two custom fields are *called* "Override Expected Receipt" and "Updated Receipt Date", which reads like a mechanism that feeds the standard field.

  **The test, on PO 8489541 line 18:** PATCHed **only** `custcol_override_expected_receipt = true` and `custcol_sd_updatedreceiptdate = '2026-12-01'`, deliberately omitting `expectedReceiptDate`. HTTP 204, both sent fields took. Read back: **`expectedReceiptDate` was unchanged at `'2026-07-15'`** — it did not move to the new date, and it did not move anywhere else. Reverted all three explicitly and confirmed the line identical to its original state on all three fields.

  **Conclusion at the time: write `expectedReceiptDate`, `custcol_override_expected_receipt = true` and `custcol_sd_updatedreceiptdate` together, with the same value.** Setting only the override pair would leave the field NetSuite actually schedules against stale — the flag and the updated date would say December while the PO still expected July. **Superseded 2026-11-02:** no date is written, so the question does not arise. If a date write is ever reintroduced, this is the finding to start from, together with the untested reverse case (`expectedReceiptDate` alone, RUNBOOK §12 item 1).

  **Caveat, and it is a real one: this tests the REST save path only.** Whether anything fires **downstream** of a *UI* save that a REST PATCH skips — a client-side script on the PO form, a workflow, a RepSpark feed, a notification — is **untested**. Note *why* it is untested rather than merely unmeasured: every live test so far has been write-verify-**revert**, and reverting inside a few seconds is precisely what prevents a downstream consumer from ever observing the change. The write path is proven; its side effects are not. **Added as a Phase 4 pre-cutover verification item** (build plan Phase 4), because the first shipment where a change is *left in place* is the first time this can be observed at all.
- **`(PO, style, colour, size)` is NOT unique per NetSuite PO line (2026-08-24).** The matching key the whole design rests on can resolve to several lines. **64 of 1,659 POs (3.9%)** carry duplicate-key lines, 451 surplus lines in total.

  **They are created during receiving, not at PO entry** — **0 of 89** Pending Receipt POs have them, versus 4 of 17 Partially Received. The 0/89 is the well-powered half (treat the 24% as directional, n=17), and the consequence is that this pipeline's exposure is **much higher than 3.9%**: a second packing slip against a partially-received PO is the exact case the tool exists for. On the live population — the 5 POs a packing slip could still act on — **25 duplicate groups: 24 with exactly one open line, 1 with two**, and every live group had at least one open line.

  **No single field discriminates the pair, and the field data cannot yield a rule.** Across 435 pairs: **date-driven (233)** and **non-date (202)**, the latter differing on `rate`, `description` or the RepSpark flag. `rate` differing in **21%** means some pairs are **separate commercial transactions at different prices**, not a split of one order — so "the second line" is not one phenomenon. `custcol_sd_fg_excluderepspark` differs in only **25.5%**: it was **not** the discriminator, and it differs because a human sets it case by case.

  **The rule as built** (`matcher._resolve_target_line`, change 5): gather **all** matching lines → filter to `isOpen` → **exactly one** open line → target it; **zero** → flagged, no write; **two or more** → `NEEDS_RESOLUTION` carrying each candidate's quantity, received, billed, dates and rate. `LineAmbiguous` makes the refusal structural rather than advisory. **No tiebreaker, ever:** `quantityReceived` looks like it would settle the one live case (50 units received 0 versus 200 received 100) but that is **n=1**, and a wrong automatic pick fails **silently** — wrong line updated, right line stale, nothing to notice. Surface the figures; never branch on them.

  **Two problems share this symptom and need opposite fixes.** Extraction-side duplicates (one key across carton rows in one document) must be **summed** — that is change 2, `extraction_schema.aggregate_lines`. NetSuite-side duplicates (one key, several PO lines) must **never** be summed. Applying either fix to the other's case is a silent data error in a different direction. Full evidence in RUNBOOK §6 item 10.
- **SuiteQL removed from the resolution path (2026-08-12).** `resolve_po_internal_id()` previously fell back to SuiteQL after the two `?q=` forms. That fallback was **deleted**: it sent `{"q": "... tranid = ?", "params": [...]}`, and NetSuite's SuiteQL REST endpoint does not support parameter binding, so it returned `400 INVALID_CONTENT` — dead code that failed misleadingly, and which looked like a second strategy being tried while the `?q=` path was blocked. It was **not** replaced with string interpolation. `NetSuiteConfig.suiteql_url` is retained (SuiteQL is available to this role under the same SuiteAnalytics Workbook permission) with the parameter-binding limitation documented on it. `last_lookup_strategy` recording is unchanged.

### 6.2 Design constraints discovered by testing (2026-08-12)

Settled constraints, each found by measurement rather than design review. Later phases must respect them.

- **Row identity is the canonical key, never a digest of the whole row.** Verbatim display text varies between runs by design — the extractor may render a colour `NEW INDIGO` on one run and `NEW  INDIGO` on the next, and the pipeline preserves what was printed. In a five-run comparison, 6 of 25 rows differed in displayed text while keys, quantities, counts and order were identical. A row-digest idempotency check on `proposed_changes` would see spurious changes on every re-parse. Key on `canonical.py`.
- **The confidence signal is currently inert for triage.** `needs_review` was `True` on all four real documents, including those later hand-verified as flawless. A flag that always fires carries no information, so Phase 3 must not build its review queue on it as-is. It is **uncalibrated rather than proven safe**: zero errors were observed across 20/20 hand-verified line items, so the false-negative rate is unmeasured, not zero.
- **A shipment is not 1:1 with a PO.** One Inprotex sheet interleaves **six** POs (1640/1645/1650/1662/1667/1704); the Symmetry set spans two. So `shipments`/`proposed_changes` (§5) must model one email spanning many POs; the Phase 3 **approval unit** must be chosen deliberately — **RESOLVED 2026-09-16: per PO**, because per shipment would fire writes across these six unrelated orders from one click; and write-back needs **partial-failure semantics** — **RESOLVED 2026-09-16: successes stand, failures are flagged with the reason and retried individually, no rollback and no all-or-nothing.** Both in `PO-Update-Automation-Phase3-Requirements.md`.

### 6.3 Scope boundaries — what this tool never does (decided)

Four boundaries, settled rather than provisional. Each is asserted by a test, not only written down here, because a boundary that exists only in prose erodes the first time it is inconvenient.

- **The tool NEVER creates PO lines. It updates existing lines only.** A vendor line with no NetSuite counterpart is a flag, never an insert; the client exposes no create path at all. Note the deliberate consequence: **who creates the second duplicate-key line, and why, is explicitly out of scope for this tool.** Understanding that is a business question for Paula and whoever runs receiving — the tool's job is to refuse to guess, not to explain the data.
- **The tool NEVER writes a receipt date (Kiko, 2026-11-02), let alone one derived from a vendor document.** Dates are Paula's, entered in NetSuite herself. Vendor ETD/ETA are carried as reference text only, and `ProposedChange` has no `proposed_*_date` field. The write is `quantity` alone: `netsuite_client.normalize_line_fields` refuses `expectedReceiptDate`, `custcol_override_expected_receipt` and `custcol_sd_updatedreceiptdate`, and `write_path._assert_quantity_only` refuses them again. That also keeps the human-entered overrides on production PO 1624's lines 29-44 out of reach.
- ~~**When a date IS written, all three fields go together with the same value**~~ **Superseded 2026-11-02**: no date is written. The rule and its sandbox evidence are kept in §6 for anyone who reintroduces a date write.
- **The tool NEVER reads, writes, or displays `custcol_sd_fg_excluderepspark`.** Paula manages that field manually. It is excluded even from the `NEEDS_RESOLUTION` candidate payload, where it would be the obvious thing to show — and it earned that exclusion twice over, having also failed as a discriminator at 25.5% (and again at 51 of 73 duplicate groups in the 2026-09-09 survey, which is the highest of any custom column and still not a reason to use it).
- **The tool NEVER pairs shipment rows to PO lines when both sides are plural.** That is `NEEDS_ASSIGNMENT`, and the payload states `auto_assignable: False` outright rather than leaving a future reader to infer it. Not even when the counts match and exactly one pairing is arithmetically possible — "arithmetically possible" is not evidence about which line is which transport mode.

**`NEEDS_RESOLUTION` and `NEEDS_ASSIGNMENT` are different states, and conflating them would lose the distinction that matters to the reviewer:**

| | `NEEDS_RESOLUTION` (change 5) | `NEEDS_ASSIGNMENT` (change 8, transport modes) |
|---|---|---|
| Shape | **one** extracted line, **several** NetSuite lines | **several** extracted lines, **several** NetSuite lines |
| What the tool cannot tell | which NetSuite line this single shipment row belongs to | how to pair N rows with N lines — no basis for any pairing |
| What the human does | **selects** one candidate | **assigns** each row to a line; picking one constrains the rest |
| Payload | `candidate_lines` | `assignment`: both sides, plus `auto_assignable: False` |
| Trigger | `(PO, style, colour, size)` is not unique per NetSuite line | the slip split one size across transport-mode recap rows (`By Sea`, `By UPS`) and the PO holds a line per mode |

The reason it is not one state with a count: a selection is independent per row, whereas an assignment is a **constraint satisfaction problem across a group** — assigning `By Sea` to line 5 removes line 5 from what `By UPS` may choose. A review screen that treats the two the same will offer the second row a choice that is already taken. Both refuse to guess; only one of them has cross-row consequences.

## 6.1 Business logic questions — Paula's answers (2026-08-10)

- **Which vendor date maps to which NetSuite field, and is there a transit buffer? RESOLVED, and now built.** Paula: **"I will determine what date to put into NetSuite, we don't use the port arrival date or anything that the vendor advises. It's a receiving date and includes buffers."** Implemented 2026-08-11: `ProposedChange` has no `proposed_expected_receipt_date` field at all — its absence is the enforcement mechanism, not just a convention. Vendor dates live in `vendor_etd`/`vendor_eta`, surfaced as reference only. **Since 2026-11-02 no date is written at all** (§6.3): the `DateNotConfirmed` / `confirm_receipt_date()` gate built here was removed with the date path, and `demo_matcher.py` now shows a date field being refused by the client.
- **Re-shipment / split-shipment and over-shipment semantics. RESOLVED for the over-ship case, now built. Still open for true multi-batch shipments.** Paula: **"the packing list is the correct document to use, the PO will have the original quantity that I ordered and then when production is complete, there are always extra units that we accept."** Implemented: replace semantics, and over-shipment produces a plain `PENDING_REVIEW` with no attention flag — verified against a 500-shipped-vs-100-ordered case. **RESOLVED 2026-09-16, and it was not low urgency.** Paula: **"The vendor's packing slip only shows the new shipment's quantities."** So a second batch ACCUMULATES. This sat here as low urgency on the reasoning that it fires rarely, but what it produced when it fired was a line written **down** from 128 to 100 — 28 units lost, silently. Built 2026-09-16: `matcher._accumulated_quantity`, `ingest._line_history`, migration 0007. **The arithmetic base is this tool's own audit trail, never NetSuite's current quantity** — that is a field this tool writes, and reading it back would let past output decide future output (RUNBOOK §8 lesson 13). NetSuite's value is a consistency check instead: where the two disagree, nothing is proposed and both numbers go to Paula.
- **Lines present in NetSuite but absent from a given packing slip. RESOLVED 2026-08-10, now built.** Paula: routine batch shipping, not cancellation — assume "not part of that shipment." Implemented: no record is created at all for these lines, not even `NO_CHANGE` — `unmatched_netsuite_lines()` lists them for visibility only. Attention flags are now reserved for a vendor line with no NetSuite counterpart, low-confidence extraction, or a shipment needing manual entry — not for routine partial shipments.
- **Lines present in NetSuite but absent from a given packing slip — cancelled, or just not in this shipment? RESOLVED 2026-08-10.** Paula's answer: **"not all the styles on it ship at once so it's very likely that the packing list will only cover a few styles on the PO. The rest will be included in another shipment. If there is a style on the PO but not on the packing list, then assume it was not a part of that shipment."** Confirms the safe default was correct — leave the line untouched, never auto-cancel or zero it — but also confirms this is the **normal, expected case**, not a rare edge case: a PO commonly ships in batches, and most shipments will only cover a subset of a PO's styles. **Design consequence: don't surface this as an urgent `NEEDS_ATTENTION`-style flag** the way a genuine mismatch would be — treat it as ordinary, silent no-op (no change proposed for that line) rather than something that interrupts Paula's review with a flag on every shipment. Reserve real attention-flags for things that are actually surprising, not for the routine multi-batch case.
- **NEW, resolved 2026-08-10 — inspection reports are never a data source.** Paula's answer to whether she uses inspection reports for this purpose: **"No, not for this purpose."** Combined with the packing-list-only decision in §4.1, this closes the "is a QC document authoritative" question from §7 firmly: no, never, regardless of what data it happens to contain.

## 7. Open questions / assumptions to confirm before or during build

- ~~Approximate shipment/email volume per week~~ **Answered by Paula:** 10–20 shipment update emails per week. This is low enough that simple polling (e.g., every 15–30 minutes via Graph API) is sufficient — a real-time webhook subscription is not worth the added complexity (public endpoint, subscription renewal) at this volume. Build Phase 2 accordingly; revisit only if volume grows substantially.
- ~~Is style-color-size one Item record per SKU in NetSuite, or one Item with matrix variants?~~ **Resolved and independently confirmed twice** — once via live NetSuite sandbox testing (§6), and again directly by Paula: "NetSuite has style/color/size as one item. The format is `W630010:W630010-Kemble Fleece Jacket-COC-XS`" — matching exactly the `STYLE : STYLE-Name-COLOR-SIZE` pattern the matcher already assumes.
- ~~Who else, besides Paula, should be able to approve changes (e.g., backup approver when she's out)?~~ **RESOLVED 2026-09-16 — Paula only. No delegation, no backup. Work queues until she returns.** Recorded as her explicit choice rather than an omission, because an absent answer invites a future reader to add a backup approver as an obvious convenience. **The operational consequence, stated plainly: the pipeline has a single approver and no path around her** — while she is away nothing reaches NetSuite, however routine. That is by design, and it is a real single point of failure on a business process.
- ~~Do other vendors send packing slips in meaningfully different layouts than Inprotex's?~~ **Answered by Paula: yes — every vendor's packing slip is a completely different layout.** See the revised Parsing layer section in §4.1 above — this moves the Claude-assisted extractor from "fallback" to "primary path."
- ~~NEW FINDING 2026-08-10 — the "packing slip + shipping advice" document-sourcing assumption does not hold~~ **RESOLVED 2026-08-11 — Symmetry re-tested against the real packing list, fully validated.** Paula sent the actual documents (`SD Actual Packing Covering...pdf` and the carton-level `SD Actual Packing...pdf`) — both extract cleanly, agree with each other exactly (25 style/colour/size keys, 1669 units, matching the printed grand total), and match the previously-seen inspection-report figures used only as a consistency check. The earlier "no size breakdown" finding is confirmed to have been an artifact of testing the invoice, not a real vendor limitation — independently verified against the PDF's own column coordinates, including the two trickiest cases (a colour with no XS column populated, a colour whose data stops at L with nothing beyond). **A real bug surfaced by the re-test, now fixed:** the carton-level file's headers print once on page 1 while carton rows continue onto page 2 — sending pages to the extractor separately silently produced a partial result (1128 of 1669 units) on the first attempt. Fixed by sending all pages in one call, re-sending page 1 as context if a document needs to be split for budget reasons. **This is exactly why the cross-check between the summary and carton-level documents was worth building, not redundant** — a single-document test would have passed a plausible-looking wrong answer.
  - **Attachment triage, built and tested against the real six-attachment Symmetry email** (`attachment_classifier.py`): filenames are not a reliable signal — `SD #1720, 1721 INVOICE, PACKING LIST.pdf` says "packing list" and is the customs invoice; Inprotex's own validated file says "Invoice" and is the real size-level source. Classification now looks at content (does this sheet/page break quantities out per size), checking every sheet of a workbook rather than just the first, after an early version nearly misrouted the validated Inprotex file for exactly that reason. Correctly selects the packing list and excludes the invoice, payment request, shipping schedule, and inspection reports.
  - `shipments` moving to one-to-many over source documents is still a reasonable future improvement for provenance, not yet built, low priority.
  - **Legendz sends no shipping advice whatsoever.** ETD/ETA live in a free-text sentence inside a cell on the packing-slip sheet itself: `... Vessel: LURLINE/102E; ETD 2026/8/5 ETA2026/8/16; Deliver to warehouse by 2026/8/24`. Handled via `parse_shipping_info_from_documents`, but the general point stands: "the shipping advice" is not a document type the pipeline can assume exists. Note per §6.1: since Paula determines the actual receipt date herself regardless of what the vendor states, this ETD/ETA is reference-only information for her anyway, not a value the pipeline computes from.
- **Related evidence for §6.1's transit-buffer question (2026-08-10):** the Legendz packing slip states both a port ETA (`2026/8/16`) and, separately, `Deliver to warehouse by 2026/8/24` — an explicit **8-day** port-to-warehouse gap, stated by the vendor. That's a second real data point alongside the 18-day gap seen on Inprotex PO 1662, and it reinforces that the raw port ETA is *not* the receipt date. It also suggests some vendors state the warehouse date directly, in which case that — not the ETA — may be what should populate `expectedReceiptDate`. Still needs Paula's confirmation; do not infer a rule from two samples.
- Confirm with a NetSuite admin whether "NetSuite AI Connector Service" can be granted to a custom role at all (would unblock the Cowork-native path too, as a bonus, even though it's not the recommended primary path).
- ~~Confirmed this session: the Outlook/M365 connector only sees the mailbox of whoever authorized it (Kiko), not Paula's mailbox~~ ~~**Resolved 2026-08-10 — Paula's answer: "It can have direct access to my inbox."** Build the Graph API app registration with app-only `Mail.Read` permission scoped directly to her mailbox — no shared mailbox, no forwarding rule needed.~~ **SUPERSEDED 2026-08-24 — the target is a new shared mailbox, and Paula's inbox was explicitly rejected.** Reason: **Graph's `Mail.Read` application permission is mailbox-level, not folder-level.** There is no way to grant an app-only application access to one folder, so pointing it at her account would expose her entire inbox to the service — her willingness to allow it does not make it the right scope. Build instead: a **new shared mailbox (`shipments@`)** with app-only `Mail.Read` scoped to that mailbox alone via **RBAC for Applications**. **Two admin roles are involved**, which makes this a scheduling dependency rather than a task: **Entra ID** admin (Application Administrator or Global Administrator) for the app registration and tenant-wide consent, and **Exchange** admin for the shared mailbox and the RBAC scope. Confirm both, by name, before Phase 2 starts. See RUNBOOK §6 item 11.
