# PO Update Automation — Handoff Runbook

**Purpose:** so Brandon (or anyone else) can understand, operate, and fix this system without Kiko in the room — per Beth's discovery follow-up (2026-08-05), condition of moving past sandbox testing.

**Audience:** assumes general technical competence, no prior context on this specific project. Where more depth exists elsewhere, this doc points to it rather than repeating it — `PO-Update-Automation-Architecture.md` is the full design rationale; this doc is the "how do I actually run/fix/hand this off" companion.

**Last updated:** 2026-12-07: §2's date and its intake row brought up to date. 2026-11-30: §11 Phase 4 decision 2 amended for the hosted app; §3 item 1 and §6 item 11 record Paula's forwarding rule and its 91 unprocessable forwards. 2026-11-18: §2, §3 item 1, §5 and §11 brought up to date. Other sections carry their own dates. Migrations run 0001-0019, and 0019 is head (2026-11-30: `po_writes`, not yet used by any code).

---

## 1. What this system does, in one paragraph

Paula (Supply Chain Manager) gets emails from vendors when a shipment goes out, with attached documents showing the quantities the factory says it shipped, and dates. Those emails come at dispatch, weeks before the goods arrive (§4). Today she reads those by hand and re-types the numbers into NetSuite Purchase Orders. This system automates the reading and matching, and stages the proposed NetSuite changes — but it never writes to NetSuite without Paula explicitly approving each change first. That human approval step is permanent by design, not a temporary safeguard.

## 2. Current status (as of 2026-11-30)

**Rewritten 2026-11-18.** The previous table dated from 2026-08-11 and still listed intake, review and write-back as not built. Each row points to where the detail lives. **Brought up to date 2026-12-07** against the records of 2026-11-30: the intake row now records Paula's forwarding rule and the 2026-11-30 dry run.

| Piece | Status |
|---|---|
| **NetSuite auth** (M2M/JWT, least-privilege role) | **Built.** The role has seven permissions (§6 item 27; `NETSUITE-M2M-SETUP.md` Step 2). The production role exists with Purchase Order at **View** (as reported 2026-10-21) until cutover (§12 item 5). |
| **Email intake** (`poller.py`, `graph_client.py`) | **Built.** Reads the `shipments@` shared mailbox through Microsoft Graph, using app-only `Mail.Read` scoped to that one mailbox (§3, §6 item 11). It has a content-addressed attachment store, a watermark with overlap, per-message failure isolation and a dry-run mode. It has been run against the live mailbox **by hand** (2026-09-14 and 2026-11-18), plus a read-only dry run on 2026-11-30. `.env` keeps `GRAPH_CLIENT=mock`, and nothing polls on a schedule. **Mail reaches the mailbox through Paula's forwarding rule, live since 2026-11-19, and none of it is readable yet.** The rule forwards each email as an item attachment, which the poller cannot fetch. The 2026-11-30 dry run found 91 such forwards, a write-off never to be ingested, beside the 7 September test messages. The rule's forward mode and scope are open (§6 item 11; Deployment Plan §10 decision 9). Until the mode changes, every new forward joins the write-off. **`po_agent.db`'s watermark is still 2026-09-14, so do not run a real poll against it:** it would take in all 91. |
| **Attachment classification** (`attachment_classifier.py`) | **Built.** Judges what a document is by its content and what format a file is by its signature, never by its name. A file is admitted on per-size content, not document type, and each sheet is judged on its own. Hidden sheets are skipped, and an inspection report is never a data source. Verdicts are stored and replayed, never re-asked (migrations 0011 and 0012). |
| **Extraction** (`claude_extractor.py`, `document_parsers.py`, `parse_packing_slip.py`) | **Built.** The Anthropic API is the primary path, because every vendor's layout differs. A free deterministic parser handles Inprotex. Validated against five real vendors (§11). |
| **Carton verification** (`carton_backing.py`) | **Built.** A quantity row counts as shipped only if cartons in the selected documents add up to it. Unbacked rows are removed and named, and losing more than a third of a shipment's lines is escalated. A medium-confidence flag is cleared only when every field is proven from the grid (CLAUDE.md gotchas). |
| **Matching and proposal rules** (`matcher.py`) | **Built.** Matches exactly on NetSuite's custom fields, resolving sizes and colours. When several open lines match, a human chooses. Quantities accumulate onto this tool's own write record, and lines with earlier receipts are compared, never added to. Nothing is proposed below ordered except the factory's final count (§4). |
| **Persistence** (`ingest.py`, `schema.py`, migrations 0001-0019) | **Built.** Runs on SQLite and on Azure SQL (§5; testing policy in §7). |
| **Review screen** (`review_app/`) | **Built, and runs locally only:** FastAPI on 127.0.0.1, no login, with the reviewer named by `PO_AGENT_REVIEWER`. That name is an unauthenticated label, so **the approval record is not yet trustworthy**. A sign-in that establishes the reviewer is a cutover prerequisite (§12 item 8). Approve and Reject are per PO. Lines that can't be changed are left out of Approve, and Reject confirms what it covers first (§11). **There is no picker** for a line that matches several NetSuite lines (`NEEDS_RESOLUTION` / `NEEDS_ASSIGNMENT`); such lines are left out, to be fixed in NetSuite. |
| **Write path** (`write_path.py`) | **Built.** It writes `quantity` and nothing else, in one batch PATCH per PO, re-reading the PO before and after (§11 decision 2). It refuses a production account unless `PO_AGENT_ALLOW_PRODUCTION_WRITES` names it. Rehearsed end to end on Sandbox 2 on 2026-11-09: 17 lines written (§11). **Since 2026-12-07 it runs apart from Approve:** Approve records an unclaimed write request and returns at once. A worker thread (`write_worker.py`) claims the request, runs this function under the claim and finishes it, and a sweeper hands on what a dead worker left (§11 decision 2). Run with writes through `serve_review.py`. |
| **Hosting** (Azure Functions, Key Vault, monitoring) | **Not built.** Azure SQL exists (§5); nothing else is provisioned. Every run is started by hand on Kiko's laptop, and nothing monitors it. **The code is partly ready (2026-12-07):** attachments can live in an Azure Blob container, the keys and certificates can come from settings, the unrecorded-writes record can be an append blob, the first poll has `PO_AGENT_POLL_SINCE`, and the review app's CSRF token is per user. Each sits behind a setting; local runs are unchanged (Deployment Plan §2, "Built 2026-12-07"). |
| **Daily digest email** (§11 decision 1) | **Not built.** Blocked on the Graph `Mail.Send` permission, requested 2026-10-21. Until it lands, the approver checks the screen herself. |
| **Reject reason picker** (§11 decision 4) | **Not built.** It needs a migration adding a reject-reason column. Reject takes a free-text reason today. |
| **Production cutover** (§12) | **Not started.** One of the eight checklist items is ticked. **Production NetSuite has been read and has never been written to.** |

In short: everything from the mailbox to a NetSuite write is built and has been exercised against Sandbox 2. What remains is running it unattended (hosting), the two unbuilt decisions, cutover, and changing the forwarding rule's mode so that the mail it delivers can be read (intake row above). Cutover starts by re-reading every affected PO from production (§12 item 4), because Sandbox 2's figures are known to disagree with production's (§8 lesson 31).

## 3. How email-to-PO matching works

1. **Intake** (`poller.py`, built 2026-09-14) reads new emails via Microsoft Graph API from a **dedicated shared mailbox** (`shipments@`), app-only `Mail.Read` scoped to that one mailbox via RBAC for Applications. **This reverses the 2026-08-10 "direct access to Paula's inbox" decision** — `Mail.Read` is mailbox-level, not folder-level, so that route would have exposed her whole inbox. See §6 item 11. Mail reaches it through Paula's forwarding rule, live since 2026-11-19. Its forwards arrive as item attachments, which the poller cannot read, so none has been processable yet (§6 item 11).
2. **Attachment triage** (`attachment_classifier.py`) looks at every attachment in the email and decides what it is — packing list, invoice, payment request, inspection report, shipping schedule. **Filenames are not trusted for this** — one real vendor's invoice was literally named "...PACKING LIST.pdf." Classification looks at document content instead (does this sheet/page actually break quantities out by size). Only a document whose content breaks quantities out per size gets parsed for shipment data; everything else is set aside. **The type is recorded but does not gate** (2026-09-23): PO 1624's clearance workbook is typed a commercial invoice and holds the only size-level sheets for that PO, so a type check threw them away. Inspection reports stay excluded whatever they contain (Paula's ruling), and within an admitted workbook each sheet is still judged on its own, so an invoice sheet is not read as data.
3. **Parsing** (`document_parsers.py`, `claude_extractor.py`, `parse_packing_slip.py`) extracts PO number, style, color, size, and quantity from the packing list.
   - If the file is a known, previously-validated format (currently just Inprotex), a fast deterministic parser handles it for free.
   - Otherwise, the Anthropic API reads the document's actual structure (not just an image) and returns the same structured fields. This is the primary path for essentially all vendors, since every vendor's layout is different.
   - Anything the extractor isn't confident about gets flagged for manual review rather than guessed.
4. **Matching** (`matcher.py`) takes those parsed lines and looks up the real NetSuite PO. It matches to the exact PO line using NetSuite's own custom fields (`custcol_sd_tmpl_style`, `custcol_product_color.refName`, `custcol_product_size.refName`), not by parsing the item's display name. Size labels get normalized first (e.g., vendor's "XXL" -> NetSuite's "2X") via `SIZE_ALIASES`. **Colour** is matched by code first; if the vendor printed a name instead (`NEW INDIGO` against NetSuite's `NIN`), it is resolved through the long-form name on the child item — **scoped to the colours on that PO only**, never a global table, and flagged rather than guessed if two colours on one PO could both be meant (§6 item 12).
5. A PO line that doesn't appear in a given shipment's packing list is left alone entirely — no record, no flag. Paula confirmed POs routinely ship in batches, so this is the normal case, not an error.

6. **Persistence** (`ingest.py`, built 2026-08-26) writes the whole shipment into the database in one transaction: the intake event, its source documents and their roles, one row per PO, one `proposed_changes` row per extracted line in whatever state the matcher assigned, candidate rows where a key matched several open lines, and an `audit_log` entry. Re-ingesting the same document is a no-op — content dedup is checked before the extractor runs, so a re-forward costs nothing. Schema and reasoning: `PO-Update-Automation-Schema-Rationale.md`.

## 4. How the diff/approval logic works

`matcher.py`'s `ProposedChange` represents one line's proposed update. The rules baked into it come directly from Paula, not from assumptions:

- **Quantity**: the packing list's shipped quantity **ACCUMULATES** onto what this tool has already written to the line (Paula, 2026-09-16: *"The vendor's packing slip only shows the new shipment's quantities"*). A first shipment against an untouched line proposes the slip's own figure, because the base is zero -- **unless that figure is below what the line orders, in which case nothing is proposed** (next bullet, 2026-11-09, with its one exception for the factory's final count, 2026-11-11); a second proposes the written total plus this slip. **The base is this tool's own audit trail, never NetSuite's current quantity** — that is a field this tool writes, so reading it back would be an echo (§8 lesson 13). Where the two disagree, nothing is proposed and both numbers go to Paula. Full detail in §6 item 30. Shipping more than was ordered is normal and accepted — it does not get flagged as unusual.
- **The tool does not propose a quantity below the line's current ordered quantity** (Kiko, 2026-11-09), **except where a first shipment reads as the factory's final count** (2026-11-11, the exception below). On a first shipment where the slip's figure is lower than what is ordered, it proposes nothing and flags the line for review, stating both figures plainly. Where it can measure coverage across the whole PO it says so too: how many units this slip lists against what is **still to receive** on the PO (ordered less received, per line, never below zero, and saying so when a line received over its order made the difference), naming the measure and both its figures. **Only open lines count** (Kiko, 2026-11-09). A line that is closed or no longer open expects nothing further; counting a line closed short would overstate how partial the slip looks. The sentence says how many lines were left out and why, and prints the counted lines' own ordered and received figures, so they still reconcile. The slip side is filtered the same way: a slip line matching only left-out lines does not count toward the slip's units, and the sentence says how many were set aside. The same filter applies to the next item: which of the PO's OPEN style/colour groups nothing on the slip matches, since a group with no open line is not missing; and how many slip lines matched no PO line. That is stronger evidence of a partial shipment than one line's comparison. **Measured against what is still to receive, not the full ordered total** (Kiko, 2026-11-09): against the ordered total, a PO with earlier receipts read as far more partial than it was. The reviewer is told: if more is coming, nothing needs changing; if this is the last shipment, the PO needs reducing in NetSuite, **with the exact figure to enter** ("change line 14 from 216 to 37"), which is what was received plus this slip. **No figure is given when the tool has seen the line on an earlier slip**, because the right figure is this slip plus the earlier ones and the tool does not add up slips it never wrote. It says so instead.
  - **Why.** Writing the slip figure would set the line to a partial shipment's quantity. NetSuite would then mark the line fully received and no longer open once those units arrived, and no later slip could add the remainder: the outstanding units would be permanently lost from the PO. Found in the 2026-11-04 Sandbox 2 rehearsal: PO 1657 (Legendz) orders 4,400 units on 34 lines, its 26-carton slip lists 1,049, and the tool proposed line 14 216→37, line 15 315→111, line 25 250→128 and line 26 360→200. None was approved.
  - **Why the cancelled gate's reasoning does not stand against it.** §8 lesson 7 records a gate that was built and cancelled because a final short shipment and a partial delivery are indistinguishable in the numbers. That is an argument for refusing to decide, the same rule that makes the tool refuse to choose between two matching PO lines (§6 item 10). The cancelled gate's test, "slip equals outstanding", was also stricter than this rule, which only blocks reductions: over-shipment (ruling 6) and a slip equal to the ordered figure are untouched. **Since 2026-11-11 the tool does decide in one narrow case,** the factory's final count below. That decision rests on evidence the numbers on one line could not give: the whole style/colour group on the slip, with no line in it short beyond the threshold.
  - **Where it lives.** In `matcher._accumulated_quantity`, not the review app. The instruction not to put a gate in the UI layer (Phase 3 Requirements §8) still stands; this is a matcher rule. It covers every path: a first shipment, and (defensively) an accumulated total. A line with receipts already follows the receipt rule (§6 item 30), which never proposes below the ordered figure either. **It covers a matched target line only.** A NEEDS_RESOLUTION or NEEDS_ASSIGNMENT row has no target and keeps the slip's raw figure. That is not a write today: there is no picker, and `to_netsuite_fields` raises. **Whatever chooses the line later must apply this floor against the chosen line**, or the 216→37 write comes back.
  - **Supersedes** Phase 3 Requirements §8 ("nothing gates on them") and the note above that a first shipment always proposes the slip's own figure.
  - **Consequence, accepted with the decision: a genuine final short shipment is no longer written by the tool** -- **narrowed 2026-11-11:** one that passes the final-count exception below now is. The founding example in `demo_matcher.py` (PO 1662 TID, S 12→9 and M 71→50) still flags both lines: S is 3 short of 12 (25%), M is 21 short. Any other reduction is done by hand in NetSuite.
  - **Residual gap, named rather than solved.** The tool does not add unwritten slips together. On a line it has never written, each later batch of a split order is still a first shipment in its terms, and is compared on its own with the full ordered figure. So the final batch of a split order flags too, even when the batches together match the order. When the tool has seen the line on an earlier slip, the flag says so, so that "the PO needs reducing" is not read as true of that one slip alone.
  - **Measured cost on an ordinary email (2026-11-09).** The Inprotex SD-219 email (six POs, re-ingested after migration 0017 against Sandbox 2; §8 lesson 34) had 77 lines. **3 were flagged below ordered, each short by exactly one unit:** PO 1650 line 51, 343 ordered / 342 shipped; PO 1662 line 15, 70 / 69; PO 1704 line 15, 51 / 50. That is **about 4% of lines needing a manual edit in NetSuite** if those shipments are final. The other 74 were 65 increases and 9 exact matches. **Since 2026-11-11 all three are proposed** as the factory's final count (exception below), so that manual cost is gone for this email.
  - **Evidence for an open question: are short shipments usually final?** The rule was built on PO 1657, where the slip covered 1,049 of 4,400 units and a partial shipment was evident. SD-219's three shorts look different. Each is a single unit on a slip that otherwise ships at or above order. That reads more like production coming in a unit light, a final short-ship, than like a batch still to follow. ~~**Unresolved, and needs Paula.**~~ **ANSWERED by Paula on 2026-11-09; built 2026-11-11 as the exception below.** **Measured on Sandbox 2 figures**, which can differ from production (§8 lesson 31).
  - **Exception: the factory's final count** (Kiko, 2026-11-11, from Paula's answers of 2026-11-09).
    - **Source.** Paula answered the open question above:
      - a slip well under the order means a partial shipment, with more to come;
      - a line short by a few units means the factory's final count.

      **She has no explicit test for telling the two apart. She judges by experience, and it is not a documented rule.** The thresholds below are therefore this project's reading of her answers, calibrated on staged data, not figures she gave. That is a risk in its own right: §6 item 32.
    - **The rule.** A first-shipment reduction is proposed only when ALL THREE conditions hold. If any fails, the line is flagged exactly as before and nothing is proposed.
      1. **The slip covers the line's whole style/colour group** on the PO, counting open lines only (closed or no longer open lines expect nothing further):
         - every open line of the group is on the slip;
         - the slip lists at least **95%** of what the group still has to receive (ordered less received, per line, floored at zero).
      2. **The line's own shortfall is small:** at most **3 units** AND at most **5%** of the line's ordered quantity. In practice that means up to 3 short on lines of 60 or more, 2 on 40 or more, 1 on 20 or more, and never on a line under 20.
      3. **No other open line in the group is short by more than that same per-line threshold** (Kiko, 2026-11-11, added after code review). Any other line short by more than 3 units, or by more than 5% of its order, against what it still has to receive, means the group is not complete, whatever the coverage arithmetic says.
         - **Why.** Coverage is the group's total, so an over-shipment on one size can cover for a real shortfall on another. Two sizes shipping 150 and 50 against orders of 100 each read as 100%, and the 50-short size says more is coming for this style. Without this condition a third size 2 short would have been proposed as a final count beside it.
         - **What it does to condition 1.** With no receipts on the group, every line within 5% of its order already puts the group at 95% or more, so condition 3 implies condition 1's percentage there. The 95% test still acts on its own where lines have receipts. The per-line cap is a share of the line's order, while coverage is measured against what is still to receive, so several partly received lines each 3 units short can leave the group well under 95%.
         - **Same threshold, one definition.** `matcher._short_beyond_threshold` judges the target and its neighbours alike. A slip row that matches two open lines (a duplicate key) or two slip rows for one size cannot be placed line by line, so the group is never covered.
         - **Measured effect on the staged data: none.** In each of SD-219's three groups the target is the only short line, and every other size ships at or above its order. PO 1657 already failed conditions 1 and 2. The 3 proposals and 4 flags below stand.
    - **What Paula sees.** The reduction is proposed and still flagged. The sentence states:
      - both figures;
      - that the slip lists all of the style/colour, with its units against what is still to receive, its open-line count, and that no other line is more than a few units short;
      - how short the line is;
      - that it "reads as the factory's final count";
      - that approving the PO lowers the line;
      - "If more is still coming for this line, don't approve it."

      It contains no percentage, because figures that grade go in Details (`review_app/wording.py`).
    - **Approval is per PO, so this cannot be declined line by line.** A reviewer who expects more on one such line can only decline it by not approving the PO, which means rejecting it and making its other changes in NetSuite by hand. Accepted for now. If it bites, it argues for a per-line opt-out (the superseded §11 decision 5), not for loosening the thresholds.
    - **Scope.** It applies to a first shipment against a line the tool has never seen. It does not apply in two cases, where the line stays flagged:
      - **A line seen on an earlier slip:** its final figure is this slip plus the earlier ones, and the tool does not add up slips it never wrote.
      - **The ACCUMULATED path:** it only falls below ordered on a negative slip.

      A future line-picker for NEEDS_RESOLUTION / NEEDS_ASSIGNMENT must apply both the floor and this exception to the chosen line.
    - **Conservative where a slip row cannot be placed** (code review, 2026-11-11). Each of these flags rather than proposes:
      - A slip row whose printed colour name is ambiguous on the PO lists nothing and adds no units. Matching returns every candidate colour's lines for it, and crediting it to each let a guess make a group read as covered. `test_final_count_reduction` fails without this.
      - A group with two slip rows for one style/colour/size, such as a transport-mode split or a repeat, is never covered. Whether those rows add up is the NEEDS_ASSIGNMENT question, which the tool does not decide. The same holds for one row matching two open lines (a duplicate key), since its units cannot be placed line by line for condition 3.
      - A target line ticked closed is never proposed, even if NetSuite still reads it as open.
    - **Coverage is the group's total, and condition 3 is what stops it misleading** (raised in code review, 2026-11-11, and guarded the same day). Before condition 3, a group whose sizes shipped 150 and 50 against orders of 100 each read as 100%, and a third size 2 short would have been proposed beside them. `test_final_count_reduction` fails without condition 3.
    - **After a final count is written,** the line's ordered quantity IS the lower figure. A later slip on that line takes the ACCUMULATED path and adds to it, per the 2026-09-16 ruling. A reviewer who approved a "final" count and then sees more arrive is looking at a final count that was wrong.
    - **Where.** `matcher._final_count`, `_group_coverage` and the constants `FINAL_COUNT_*`. The review app keys on `matcher.FINAL_COUNT_PROPOSED`; the line is approvable like any flagged line with a figure.
    - **Whole-PO coverage was specified first, and the staged data refuted it.** The first specification (Kiko, 2026-11-11) measured condition 1 across the whole PO: high coverage of what is still to receive, and no open style/colour group entirely absent from the slip. It cannot hold both required outcomes:
      - **PO 1650 must propose**, and its slip covers **16.5%** of that PO (1,632 of 9,873), with 14 of 16 groups absent;
      - **PO 1657 must flag**, and its slip covers **23.8%** (1,049 of 4,400), with 4 groups absent.

      No PO-level threshold proposes 1650 without also proposing 1657's 216→37. PO 1704 (29.2%, 5 of 7 groups absent) and PO 1662 (61.6%, 2 of 7 absent) fail the whole-PO test the same way.
    - **The style/colour group separates them, because factories ship complete styles rather than a fraction of every style.** SD-219 ships whole styles and leaves other styles on the PO for a later shipment. PO 1657 ships part of each style it touches. Confirmed by a read-only Sandbox 2 read of all four POs on 2026-11-11 (GET only, through `read_po_line_states._read_only`), which counted every line of each group, not just the lines the slip matched:
      - SD-219: in all nine groups the slip touches, every open line is on the slip, at **101.2% to 107.0%**. The short lines' groups are 1650 W340039 NIN at 1,063 / 1,050, 1662 M120246 TID at 203 / 200, and 1704 M120278 TID at 308 / 300.
      - PO 1657: M630018 MLT at **16.4%** (148 / 900) and M680009 DKF at **32.8%** (328 / 1,000). Each has **4 of its 6 open lines** (S, XL, 2X, 3X) absent from the slip, so it fails on both counts independently.
    - **How the thresholds were chosen.** The data fixes the direction, not the figures. Any group threshold between about 33% and 101%, and any shortfall cap from 1 unit and 2% up to about 40%, separates these cases. 95% allows a final count a few units light across a group. 5% rather than 2% keeps PO 1704 line 15 (1 short of 51, 1.96%) off the edge. The unit cap stops 5% meaning 50 units on a 1,000-unit line, and the percentage cap stops 3 units meaning most of a 4-unit line. **Revisit them against the first production cases** before reading them as settled.
    - **Measured effect on the staged data (2026-11-11, the matcher re-run against Sandbox 2 with `scripts/read_po_line_states.py`):** 3 of the 7 staged lines below ordered change.
      - **Now proposed:** PO 1650 line 51 (343→342), PO 1662 line 15 (70→69) and PO 1704 line 15 (51→50).
      - **Still flagged:** PO 1657's four lines (14, 15, 25, 26).
      - The older run databases (`rerun10*.db`, `review-test.db`) hold no line below ordered.
      - The stored rows in `e2e-sb2-20261104-rerun0017-test.db` are not rewritten. They keep the flag they were ingested with until that email is re-ingested.
- **A slip is sent when the goods SHIP, not when they arrive** (Kiko, 2026-11-02). The factory sends the packing slip at dispatch, and with sea-freight transit the tool processes it weeks before anything is received against the PO. So the normal case is an open line with no receipts (`FIRST_SHIPMENT`, or `ACCUMULATED` for a later batch), and the proposal path is the main path. Pre-existing receipts (`PRE_EXISTING_RECEIPT`, §6 item 30) are the exception, not the routine case.
  - **Consequence: approving confirms the vendor's claim, not a verified receipt.** An approved change raises the PO line's quantity to what the factory says it shipped, before the goods have been counted. The approver is confirming what the vendor states was sent; nobody has yet verified that it arrived.
- **Receipt dates are never computed or proposed by this system.** Paula determines the actual receipt date herself, using her own knowledge of customs/trucking buffers — she explicitly does not use the vendor's stated arrival date. Enforced structurally: `ProposedChange` has no `proposed_expected_receipt_date` field at all. The vendor's ETD/ETA are still shown as labeled reference information. **And since 2026-11-02 this system writes no date at all** (Kiko): see "Dates are never written" below.
- **Inspection reports (QC documents) are never a data source**, even on the rare occasion one contains data the packing list lacks. This is enforced in code — `parse_shipment_documents` raises `ExtractionError` if handed an inspection report.
- **A vendor's packing list that can't be resolved to individual size-level lines results in a manual-entry flag**, not a guess (no proportional splitting, no inference from another document).

**RESOLVED 2026-09-16, and it was not low urgency.** A PO shipping in two genuinely separate batches ADDS rather than replaces. This question sat here marked *"low urgency"* since 2026-08-10 on the reasoning that it fires rarely — but what it produced when it fired was a line written **down** from 128 to 100, losing 28 units, with nothing recording that it happened. **The urgency of an open question is what happens when it fires, not how often.** Built 2026-09-16; §6 item 30.

**One vendor line can match several NetSuite lines**, because `(PO, style, colour, size)` is not unique per PO line. One open line among them is targeted normally; several open lines produce `NEEDS_RESOLUTION` with every candidate's figures attached and **no** automatic choice. Full evidence and reasoning in §6 item 10 — including why NetSuite-side duplicates must never be summed while extraction-side duplicates must.

**Dates are never written (Kiko, 2026-11-02).** The tool writes `quantity` and nothing else. `netsuite_client.WRITABLE_LINE_FIELDS` is `("quantity",)` and `normalize_line_fields` refuses `expectedReceiptDate`, `custcol_override_expected_receipt` and `custcol_sd_updatedreceiptdate` by either spelling, so no caller can build a date write; `write_path._assert_quantity_only` refuses them again before sending. Production PO 1624's UPS lines 29-44, whose override pair was set by hand, cannot be reached.
**Superseded, kept for the reasoning:** until 2026-11-02 the rule was "all three date fields together, same value", because NetSuite does **not** derive `expectedReceiptDate` from the override pair (tested 2026-08-12, architecture doc §6), with a refusal over a human override (2026-09-30, `HumanOverrideProtected`). That code (`DateNotConfirmed`, `confirm_receipt_date`, `include_dates`, `HumanOverrideProtected`) was removed. Reintroducing any date write means re-deciding both questions, and testing the `expectedReceiptDate`-alone case nobody has tested (§12 item 1).

**The receipt-date columns are unused, deliberately (Kiko, 2026-11-02).** `proposed_changes.confirmed_receipt_date`, `date_approved_by`, `date_approved_at` and `date_write_status` stay in the schema with their constraints, and nothing writes to them: the review app's Approve form no longer has a receipt-date field, and `review_app.data.approve` approves the quantity only. The two state transitions that existed only for a date, `NO_CHANGE → APPROVED` and `WRITTEN → APPROVED`, also stay in `change_state_transitions`, unused.
- **Why kept:** dropping them needs a migration, tested both ways on both engines, and buys nothing while they sit empty. Older run databases may still hold dates approved before this change. They are left as they were and never sent, and `write_path` takes such a row to WRITTEN on a successful quantity write rather than leaving it APPROVED.
- **Why the date had to go from Approve, so nobody brings it back by accident:** a date nobody writes did harm. A line approved with a date stayed APPROVED forever after its quantity was written. A no-change line given a date went APPROVED with nothing a write could ever send, which the write function refuses. And the form promised "add the date later" with no screen behind it.
- **The invariant now held:** a line reaches APPROVED only with `approved_quantity` set and `quantity_write_status = 'APPROVED'` (`test_review_app.py::test_approve_records_no_receipt_date`). Re-using any of these columns or edges is a decision to record first. It reopens §12 item 1.

## 5. Where everything lives

**Code and docs** (OneDrive-synced, shared, safe to have here): the `PO Agent` project folder. All `.py` files, all `.md` planning docs, sample vendor files used for testing.

**Secrets — deliberately NOT in the synced folder:**
- NetSuite M2M private key + certificate: `C:\Users\kiko.barroso\.po-agent\keys\`
- Anthropic API key: `C:\Users\kiko.barroso\.po-agent\.env`
- NetSuite identifiers (account ID, client ID, cert ID — safe to have alongside code since they're useless without the private key): the project folder's own `.env`

**Why the split:** anything that can authenticate on its own (a private key, an API key) must never sit in the OneDrive-synced folder — it would sync to the cloud and be inherited by anyone the folder is ever shared with. Identifiers that are meaningless without a separate secret are fine in the synced `.env`. If a new secret gets added to this project in the future (a Graph API app secret, a database connection string), it follows the same rule: outside the synced folder, ideally eventually into Azure Key Vault once that's provisioned.

**NetSuite environments** (corrected 2026-11-18):
- **Sandbox 2, `1321665-sb2`.** All development and every write so far, including the 2026-11-09 rehearsal (§11).
- **Production, `1321665`.** It has its own Integration record and role, with Purchase Order at View (as reported 2026-10-21) until cutover (§12 item 5).
  - **Read, never written.** Reads were GET only, of POs 1624, 1650, 1657, 1662, 1704, 1720, 1721 and 1725.
  - 1624, 1662, 1720, 1721 and 1725 are recorded in §8 lesson 31, §11 and §12 item 4. 1650, 1657 and 1704 are per Kiko, 2026-11-18, with no record in this repo; their figures elsewhere in this runbook are Sandbox 2's.
  - **The first production write will be the first one ever**, governed by §12.

**Database** (corrected 2026-11-18; it said "doesn't exist yet"). Azure SQL, server `sql-po-agent-prod`, Basic tier, two databases. The tier is **Basic, not the serverless tier** the architecture doc planned (Architecture §4.2).
- **`sqldb-po-agent`: production.** Ring-fenced: nothing in this project runs against it before cutover (§8 lesson 25).
  - The test harness refuses it by name (not `*-test`), and separately refuses to run under a `dbo` login on any database.
  - Alembic refuses it unless `PO_AGENT_MIGRATE_CONFIRM=sqldb-po-agent` is set for that one command.
  - `PO_AGENT_DB_URL` is deliberately unset in `.env`. It gets set in the hosting configuration at cutover (§12 item 3).
  - **Confirmed in the Azure portal (Kiko, 2026-11-18):**
    - **Basic tier**, with a 2 GB maximum size; 24 MB used.
    - Resource group `PO-Agent-Prod`, subscription `SLR-Pipeline-Production`, region **West US 2**.
    - The 24 MB is current usage, not a measure of production data: nothing runs against this database before cutover. The local run databases, each holding one email batch, are 0.2-0.4 MB each, so 2 GB is ample for now. Watch it once the hosted poller writes here.
- **`sqldb-po-agent-test`: the `--mssql` test target.** Basic tier, 5 DTU, never auto-pauses (measured 2026-10-12, §8 lesson 33).
  - The harness drops every table on it once per database-backed test, so it holds nothing worth keeping.
  - It is reached as a contained user of that database only, never the server admin (CLAUDE.md, "Dual-dialect runs").
- **`sqldb-po-agent-rehearsal`: the hosted Sandbox 2 rehearsal's database** (decided 2026-12-07, Kiko; Deployment Plan §10 decision 6). Basic tier, on `sql-po-agent-prod`. Not recorded as created yet.
  - **Not `sqldb-po-agent`:** rehearsal proposals would contaminate the real record. **Not `sqldb-po-agent-test`:** the harness drops every table in the database it names.
  - It gets its own contained user, data rights only. Never the production user or the test runner.
  - Both guards treat it as they should: Alembic refuses it unless `PO_AGENT_MIGRATE_CONFIRM=sqldb-po-agent-rehearsal` is set for that one command, and the test harness refuses it outright because its name does not end in `-test`.
  - **Permanent, not dropped after cutover** (Kiko, 2026-12-07). After cutover it is the **staging environment**, where changes are tested before they reach production. So treat its contents as worth keeping, unlike `sqldb-po-agent-test`'s, and give it the same care over what points at it as production gets.
- **Local SQLite run databases** in `~/po-agent-runs/`, outside OneDrive because they hold vendor data. Each is a disposable record of one run:
  - `rerun10.db` (2026-09-28) and its review copies `rerun10-kiko.db` and `rerun10-paula.db`;
  - `review-test.db` (2026-09-30);
  - `e2e-sb2-20261104-test.db` and `e2e-sb2-1657-20261104-test.db`, from the 2026-11-04 Sandbox 2 rehearsal (§8 lesson 34);
  - `e2e-sb2-20261104-rerun0017-test.db`, the re-run after migration 0017 that the 2026-11-09 approvals were made in (§11);
  - `e2e-sb2-sept-20261118-test.db`, the five September forwards re-run on current code, with its attachments in `e2e-sb2-sept-20261118-attachments/` beside it. Written up in §11.

  The `*-test.db` names let Alembic migrate them without a confirmation; the older names need one.
- **`po_agent.db`** in the project folder is `alembic.ini`'s default. It holds the 2026-09-14 live poll and that mailbox's watermark.
  - It is git-ignored, like every `*.db`.
  - Alembic refuses it without `PO_AGENT_MIGRATE_CONFIRM=po_agent.db`.
  - The poller's default attachment store is `%USERPROFILE%\.po-agent\attachments`.

**Version control — the `.git` layout is deliberately unusual.** The working tree stays here in the OneDrive-synced `PO Agent` folder, but **`.git` is a FILE, not a directory**, containing a single line:

```
gitdir: C:/dev/po-agent.git
```

It was created with `git init --separate-git-dir "C:\dev\po-agent.git"` so the git database (objects, refs, index) lives **outside** OneDrive. OneDrive syncing git internals mid-write is a known corruption risk. Everything works normally — `git status`, `git log`, `git push` all behave as usual from inside this folder — but **it looks broken if you don't know**: tools that check for a `.git` *directory* will report "not a repository", and deleting that one small file orphans the history (recoverable: recreate the file with the same line).

Remote is `https://github.com/Straight-Down/po-agent-pipeline.git`, **private** — it must stay private, because the tracked vendor corpus contains real third-party commercial data (supplier unit prices, a named inspector, customer contact details). `.gitattributes` marks pdf/xlsx/png/docx as binary; without it Git's heuristic classified a generated PDF as text and would have rewritten its bytes on checkout, silently invalidating the validation corpus.

## 6. Known limitations and open risks (as of 2026-08-31)

Ranked by how much they matter. Items struck through are resolved, with the resolution recorded in place rather than deleted — the reasoning trail is the point.

1. ~~**A real vendor document with actual banking details (account number, SWIFT code) is sitting in the project folder as a test fixture.**~~ **FIXED 2026-08-11.** The real file was moved to `%USERPROFILE%\.po-agent\vendor-documents-private\` (outside OneDrive, ACL-locked to Kiko only, same treatment as the private key and API key) and is no longer referenced by any test. Tests now use `fixtures/SD Vendor Payment Request SAMPLE (synthetic).pdf` — identical "Request for Payment" structure and field layout, entirely invented bank, account number, SWIFT and recipient. Regenerate with `python make_test_fixtures.py`. The real filename no longer appears in any `.py` file either.

   **SECOND INSTANCE, 2026-09-02 — caught before any commit, and it establishes the pattern.** Paula sent two new vendor document sets (six files). Four carried third-party data and were moved to the same private directory, read-only, before being staged: the Tainan **commercial invoice** (a US retailer as consignee and buyer, a MID code, the factory's name and address, the vendor's own bank, account number and SWIFT, and a separate Mexico consignee on a third tab), the footwear **Clearance Invoice** and **Payment invoice** (the freight agent's bank, account number and SWIFT), and the **ocean bill of lading** (forwarder and consignee addresses). **The set carries TWO distinct banks, not one** — the vendor's own on the Tainan invoice, the freight agent's on both footwear invoices. Confirmed absent from history, index and stashes first — `git log --all --name-only` returned nothing for any of the six.

   **The pattern, which is the reusable part: it is the document SET that leaks, not the packing list.** A vendor sends the packing list with an invoice, a payment request and a bill of lading attached. The packing list is the only file the pipeline needs, and in every case so far it has been clean; the attachments beside it carry bank accounts, SWIFT codes, MID codes and *other customers'* names. So the default has to be: **admit the packing list, exclude the rest, and check per file rather than per set.**

   **A workbook is not safe just because one of its sheets is a packing list.** The footwear `Clearance Invoice.xlsx` carried the bank details on its `COMMERCIAL INVOICE` tab while its three `PO-1624 …` tabs — the only size-level source for that PO — were clean. It was split rather than kept or discarded whole: the original moved out, and `FW26 footwear PO-1624 packing sheets (invoice sheet removed).xlsx` stays in the repo with the invoice tab deleted and the size grid verified intact. Scan sheet by sheet, not file by file.

   **`.gitignore` now nets the invoice-shaped members of a set** (`/*COMMERCIAL INVOICE*.xls[x]`, `/*Clearance Invoice*.xls[x]`, `/*Payment invoice*.xls[x]`, `/*HBL*.pdf`, `/*BILL OF LADING*.pdf`), verified with `git check-ignore -v` in both directions — each moved file would now be ignored, and the four files we keep are not. That is a net for the next arrival, not a remedy for these; the remedy was moving them before they were ever added.

   **THE GRAPH PRIVATE KEY GETS THE SAME TREATMENT, 2026-09-09.** `C:\dev\po-agent-secrets\po-agent-graph.key` — outside git, outside OneDrive, inheritance stripped and granted to the current user only:

   ```powershell
   icacls C:\dev\po-agent-secrets /inheritance:r /grant:r "$($env:USERNAME):(OI)(CI)F"
   ```

   Recorded here so both private keys in this project have **one documented standard**, rather than one being protected and the other being an exception nobody wrote down. The public certificate (`po-agent-graph.cer`) sits beside it for convenience and is **not** secret — it was uploaded to Entra, so Microsoft holds it and anyone who can read the app registration can fetch it. `*.key`, `*.cer`, `*.crt`, `*.der`, `*.pem` and `*.pfx` are all gitignored as a second line, but the first line is the key not being in the tree at all. Full detail in `GRAPH-SETUP.md`.

   **Do not verify that ACL from Git Bash** — `ls -l` misreports it, see §7.

   **Already in history, NOT acted on:** `SD #1720, 1721 INVOICE, PACKING LIST.pdf` is committed and pushed, and it carries a MID code, consignee details and an L/C issuing bank field. It is a Symmetry customs invoice that happens also to be a packing list, which is why it came in. **A history rewrite has not been attempted** — the repo is pushed and shared, so that is Kiko's call, not a cleanup to perform quietly. The mitigation meanwhile is the one already in place: the remote is private. Flagged here so the decision is visible rather than forgotten.
2. ~~**The matcher doesn't check whether a NetSuite PO line is already closed before proposing a change to it.**~~ **FIXED 2026-08-11.** `matcher.build_proposed_changes` now checks `line.closed`: a vendor line matching a closed NetSuite line becomes `NEEDS_ATTENTION` with reason *"PO line is closed in NetSuite; vendor data references it but no automatic change proposed"*, never a `PENDING_REVIEW` quantity change. The write path refuses independently — `ProposedChange.to_netsuite_fields()` raises `LineClosed` — so a closed line can't be written even if something upstream tried. Other lines in the same shipment are unaffected.
3. ~~**No retry/backoff for network timeouts or NetSuite 5xx errors.**~~ **FIXED 2026-08-11.** `NetSuiteClient._request` retries up to 3 attempts with exponential backoff (0.5s, 1.0s) for connection errors, timeouts and 5xx responses, then raises `NetSuiteTransientError` carrying the attempt count and last status — so the audit log can tell "NetSuite was down" from "the request was wrong". **4xx is never retried**, deliberately: NetSuite returns permission denials as 400s, so retrying client errors would delay and risk masking exactly the failures that most need to surface immediately. SSL errors also propagate rather than retrying, being a config problem rather than a blip.
4. ~~**Size matching has only ever been exercised against letter sizes**~~ **ANSWERED 2026-08-12: YES, non-letter sizes exist — and they are the majority.** `customlist_psgss_product_size` was enumerated in full on 2026-08-12, once `Setup > Custom Lists` (View) was added: **46 active values, ids 1–48** (35 and 36 absent), none inactive. **39 of the 46 are not letter sizes.**

   | Group | Count | Values |
   |---|---|---|
   | Letter | 7 | `XS` `S` `M` `L` `XL` `2X` `3X` |
   | Waist–inseam | 16 | `30-32` `32-32` `34-32` `36-32` `38-32` `40-32` `42-32` `44-32` · `30-34` `32-34` `34-34` `36-34` `38-34` `40-34` `42-34` `44-34` |
   | Shoe (incl. half sizes) | 11 | `6` `7` `8` `9` `9.5` `10` `10.5` `11` `12` `13` `14` |
   | Waist only | 8 | `30` `32` `34` `36` `38` `40` `42` `44` |
   | Numeric women's | 3 | `0` `2` `4` |
   | Special | 1 | `ALL` (abbreviation `A`) |

   **Three consequences to design around:**
   - **Sizes are not always integers** — `9.5` and `10.5` exist, so nothing may assume `int`.
   - **`ALL`'s abbreviation (`A`) differs from its name.** Every other value has abbreviation == name, so this is the one value where comparing the wrong field is invisible until it happens. Whichever field the matcher reads must be a deliberate choice.
   - **`32` is ambiguous** between waist-only and the `32-32`/`32-34` family, and which one it is depends on the garment. That is a garment-context problem, not a string problem — no normalizer can resolve it. `NEEDS_ATTENTION` is the correct deliberate output here, not a guess.

   **`SIZE_ALIASES` deliberately NOT extended.** No vendor document in the corpus contains a single non-letter size, so any mapping would be inference rather than evidence — a vendor might print `32x34`, `32/34`, `3232` or `32-34` for the same NetSuite value. Current behaviour on all 39 is `NEEDS_ATTENTION`: the fail-safe, working as designed. (The canonical-form normalizer does already fold en-dash/em-dash to ASCII hyphen, so `32–34` and `32-34` will key alike whenever such a sample does arrive.)

   **Targeted ask for Paula — ANSWERED 2026-08-24, and the answer rules out an approach.** Paula: **size scale is a property of the STYLE, not of the vendor** — the same vendor ships numerically-sized pants and letter-sized jackets, sometimes on the same PO. So size interpretation must **resolve per line**, against the style's own size run (`custcol_sd_tmpl_size_run`), and **cannot** be driven by a per-vendor profile. Any design that keys size handling off "which vendor sent this" is wrong before it is written. She is sending packing-slip examples for numerically-sized styles; until one arrives the 39 non-letter values stay at `NEEDS_ATTENTION`.

   **A NetSuite data gap found while asking, for whoever maintains the size list:** the women's numeric group in `customlist_psgss_product_size` holds only **`0`, `2`, `4`**, while Paula described the scale as "2, 4, 6, etc". If vendors ship 6 and up, **those values do not exist in the list yet** — so the item records could not be created for them, let alone matched. That is a NetSuite data problem upstream of this pipeline, not something the matcher can normalize around.

   **`ALL` — which field REST returns, read live 2026-08-24 (PO0001649 / A320001 / WHT):** `custcol_product_size` comes back as `{"id": "45", "refName": "ALL"}`. **REST's `refName` is the list value's NAME, not its abbreviation.** The list record itself holds `name = "ALL"`, `abbreviation = "A"`, so the two really are different and REST hands over the name. `matcher.py` compares `refName`, so it compares against `"ALL"` — the deliberate choice §6 called for, now made and recorded rather than inherited by accident. **The open half:** nothing yet says which form a *vendor* prints. If one prints `A`, or `OS`, or `ONE SIZE`, it will not match, and the fix is a `SIZE_ALIASES` entry rather than switching which NetSuite field is read — switching would break every other value, where name and abbreviation are identical. No vendor sample in the corpus contains a size-`ALL` line, so this is unmeasured, not safe.

   **Also recorded:** Inprotex uses `2XL`, `XXL` **and** `XXXL` in the *same file* for what NetSuite stores as `2X`/`3X` — three conventions from one vendor in one document. `SIZE_ALIASES` already covers all three.
5. ~~**No handling yet for a corrupt or password-protected vendor file.**~~ **FIXED 2026-08-11.** All `openpyxl.load_workbook` / `pdfplumber.open` calls now go through `claude_extractor.open_workbook` / `open_pdf`, which raise `DocumentUnreadable` with a specific reason (truncated/corrupt zip, encrypted/password-protected, empty, wrong format, OS permission). Batch behaviour is the point: `build_source_documents` and attachment triage **flag the individual bad attachment and continue processing the rest** rather than aborting the shipment, and triage reports "could not open: &lt;reason&gt;" as its own condition, distinct from "has no size data". Two new fixtures cover it (`fixtures/corrupt_truncated.xlsx`, `fixtures/encrypted_password_protected.pdf`).
6. ~~**This entire system currently only runs from Kiko's laptop, using his own NetSuite employee record.**~~ **Corrected 2026-11-18. The login has changed; the laptop, and the NetSuite identity writes are attributed to, have not.**
   - **Authentication is no longer Kiko's login.** Not his interactive session, and not the temporary CFO role of the planning session. The tool authenticates with the M2M certificate (OAuth 2.0 client credentials) under the dedicated least-privilege `PO Update Automation (M2M)` role, which has seven permissions (item 27; `NETSUITE-M2M-SETUP.md`).
   - **The NetSuite identity is still Kiko's employee record.**
     - The certificate mapping needs an employee as its entity, and the sandbox setup uses Kiko's existing record on purpose: a dedicated employee costs a paid licence (`NETSUITE-M2M-SETUP.md` Step 3).
     - So NetSuite's own system notes attribute the tool's writes to Kiko by name (observed 2026-11-18; §12 item 7). By name alone they cannot be told apart from his manual edits. The note's role (PO Update) and context (REST Web Services) do mark them as the integration's. This tool's `audit_log` and `write_attempts` record which writes were automated.
     - This repo does not record which employee the production mapping uses.
     - Recording the production mapping's employee, and deciding whether it stays the integration owner, is now a cutover step: §12 item 7.
   - **It still runs only on Kiko's laptop, started by hand:** the poll, the extraction and the review app (§2; §11, "Not started: production cutover"). Hosting (Function App, Key Vault) is the fix, and it is not provisioned.
7. **Vendor coverage for v1 is still undefined.** ~~Three vendors are validated~~ **Five vendors are validated (corrected 2026-11-18):** Inprotex, Legendz, Symmetry, Tainan and CMG footwear, each against hand-derived, line-level ground truth (build plan Phase 1, `--live`, 2026-09-14).
   - A sixth, the PL0730 vendor (POs 511 and 533), has been extracted from live mail twice (2026-09-14 and 2026-11-18). It was never graded: there is no ground truth for it, and none of its lines matched an open NetSuite line.
   - The number of vendors Straight Down needs covered before this can fully replace Paula's manual process is still unknown. Needs a vendor list from Paula.
8. ~~**The NetSuite least-privilege role can't do PO-number search/lookup**~~ **RESOLVED 2026-08-12.** Root cause: the `PO Update Automation (M2M)` role was missing **`Reports > SuiteAnalytics Workbook`**. Added at **Edit** level — which is the **only** level this permission offers, not a choice (see the closed sub-item below) — and `GET /purchaseOrder?limit=1` returns `200`. **Confirmed sole cause by bisect:** `Lists > Subsidiaries` and `Lists > Accounts` were added in the same batch, then removed, and the call still returns 200 without them.

   **The diagnostic signature, worth recognising on sight:** this one permission gates **all** of
   - record collection `GET` (e.g. `/purchaseOrder?limit=1`),
   - `?q=` filtering on a collection,
   - `/query/v1/suiteql`,

   while **single-record `GET`/`PATCH` by internal id is not gated at all** and keeps working throughout. If you ever see by-id reads and writes succeeding while every list/search/query call returns `400 USER_ERROR "Your current role does not have permission to perform this action"`, check this permission first.

   **Custom list reads need a separate permission: `Setup > Custom Lists` (View).** Three details that cost time to find:
   - It is on the **Setup** subtab, not Lists, despite governing what are called *lists*.
   - It is **not** `Custom Record Entries` — that governs custom *records*, a different thing.
   - Custom lists have **no per-list role restriction**, so this grants read access to every custom list in the account, not just the size list. Worth knowing before granting it in production.

   Unlike the collection failures, this one names itself in the error: `403 INSUFFICIENT_PERMISSION`, *"You need the 'Custom Lists' permission"*.

   ~~**OPEN — least-privilege check before production:** whether `View` suffices is untested.~~ **RESOLVED 2026-09-09 — there is nothing to narrow. `Reports > SuiteAnalytics Workbook` offers ONLY `Edit` in the role editor's level dropdown; `View` is not an available option for this permission.** So `Edit` is the **minimum NetSuite permits**, not a least-privilege compromise anyone accepted. Oracle's own documentation corroborates: it says *"set the access to Edit"* rather than describing a range of levels.

   **Do not re-open this.** The instinct is right — the pipeline only reads, so `Edit` looks broader than needed — and that is exactly why it invites a second investigation. The permission has no narrower level to grant. A planned retest was cancelled for this reason rather than run.
9. ~~**NEW 2026-08-12 — tranId format transformation (Phase 2 blocker).**~~ **RESOLVED 2026-08-31 (change 8).** The rule is now in the pipeline and validated against every PO in the account. Vendors print the bare number; **NetSuite stores the tranId as `PO0001662`.**

   **The rule, from Setup > Company > Auto-Generated Numbers (Purchase Order row):** Prefix `PO`, Minimum Digits `7`, Current Number `1777`. So `tranId = "PO" + str(number).zfill(7)`.

   **Validated against the data, not the checkbox.** Allow Override and Use Subsidiary / Use Location were never captured — and a checkbox says what is *permitted*, not what *happened*. So every PO tranId in the account was queried:

   | Measure | Result |
   |---|---|
   | POs examined | **1,659** (all of them) |
   | match `^PO\d{7}$` exactly | **1,659 — 100.00%** |
   | non-conforming | **0** |
   | distinct shapes | **1** (`PO#######`) |
   | date span | 2021-06-16 → 2026-07-31 |
   | duplicate numbers | none |
   | `"PO" + zfill(7)` round-trip failures | **0** |

   **The finding:** override is off or unused, and there is no subsidiary or location variation in practice. Not one legacy or hand-keyed value exists, across five years and every status (959 Fully Billed, 562 Closed, 89 Pending Receipt, and the rest) — so this is not a case of the convention holding only for recent records. 112 numbers are missing from the sequence, which is ordinary deletion, not a second format.

   **Implemented as** `netsuite_client.po_tranid` (`1662`, `PO#1662`, `PO NO : 1720` and `PO0001662` all resolve; idempotent), applied inside `resolve_po_internal_id`. It used to live only in a report script while the pipeline default was an untransformed lookup that always failed — that seam is gone.

   **Non-conforming input is a defined outcome, never a second guess.** A reference with no digits, or naming two POs (`#1720, 1721`), is refused **before any request** — splitting that is the extractor's job, since each line carries its own `po_number`, and picking one would attach a whole shipment to the wrong order. A derived tranId that does not exist gives `resolution_status = 'NOT_FOUND'` with **both** the printed value and the attempted tranId recorded; there is no fuzzy fallback, because the rule reproduces all 1,659 existing tranIds and a miss therefore means the PO is absent, not that the format is wrong.

   **The extraction boundary still stands** (`assert_po_reference` states it): a bare four-digit number cannot be found with a page-wide regex, because carton counts, quantities and style fragments look identical. Recognising `1720` as a PO needs the column-header context (`PO NO`) — that is an extraction problem, and nothing in the resolver can recover from being handed a carton count.

   **Historical detail, kept because it is the reason the transformation had to be exact:**

   | Query | Result |
   |---|---|
   | `?q=tranId IS "PO0001662"` | `200`, `totalResults=1`, id `8489541` |
   | `?q=tranId IS PO0001662` | `200`, `totalResults=1`, id `8489541` |
   | `?q=tranId IS "1662"` | `200`, `totalResults=0` — executes fine, matches nothing |

   Quoting is optional and **neither form is preferred** — both were confirmed equivalent, and `last_lookup_strategy` still records which one answered. The dangerous case is the third: a **successful** response with zero results, which a naive caller reads as "PO not found" rather than "you asked the wrong question".

   **Renderings observed across the eight real documents** — every one carries the bare number, and **not one uses NetSuite's stored form:**

   | Where | Renderings seen |
   |---|---|
   | Document bodies | `PO#1662` · `PO NO : 1720` · `PO NO  :1720` (inconsistent spacing *within one document*) · `PO NO. : 1721` · bare `1720` in a table cell under a `PO NO` header |
   | Filenames | `PO#1721` · `PO1721` · `#1720, 1721` · `^N1720^J 1721` |

   Since all renderings carry the bare number, the transformation is **extract digits → zero-pad → prefix**.

   ~~**BLOCKED on:** read the numbering setup; validate against several hundred real tranIds; confirm with Paula or Brandon.~~ **All three done** — the setup was read, the rule was validated against 1,659 tranIds rather than several hundred, and the data made the confirmation unnecessary.

   **The robustness requirement still holds even at 100% conformance.** Allow Override was never observed in the *setup*, only in the *data*: if it is enabled, tranIds remain a convention rather than a guarantee, and someone could type an arbitrary one tomorrow. So `TRANID_PATTERN` stays in the code as the check, a non-conforming value stays a flagged outcome, and this is worth re-running against production before cutover (Phase 4) — the two accounts have already been shown to differ elsewhere.

   **Extraction risk worth naming now:** the bare-`nnnn` case cannot be found with a page-wide regex. Four-digit numbers also appear in these same documents as carton counts, quantities and style-number fragments. Recognising `1720` as a PO requires the **column-header context** (`PO NO`) — i.e. it is an extraction problem, not a post-processing one.
10. **NEW 2026-08-24 — `(PO, style, colour, size)` is NOT unique per NetSuite PO line.** The matcher's key can resolve to several lines. This was found by measurement, not review, and it is the assumption the whole matching design rested on.

    **The evidence:**

    | Measure | Value |
    |---|---|
    | POs carrying duplicate-key lines | **64 of 1,659 (3.9%)**, 451 surplus lines |
    | Pending Receipt POs with duplicates | **0 of 89** |
    | Partially Received POs with duplicates | 4 of 17 (24%) |

    The **0 of 89** is the well-powered result and the important one: **these lines are created during receiving, not at PO entry.** Treat the 24% as directional only (n=17). The consequence is that this pipeline meets them **disproportionately** — a second packing slip landing against a partially-received PO is precisely the case the tool exists for, so its exposure is much higher than the 3.9% headline.

    **On the live population** — the 5 POs a packing slip could still act on — there were **25 duplicate groups: 24 with exactly one open line, 1 with two.** Every live group had at least one open line.

    **No single field discriminates the pair.** Across 435 pairs, two rough families: **date-driven (233)** and **non-date (202)**, the latter differing on `rate`, `description` or the RepSpark flag. That `rate` differs in **21%** matters: those pairs are separate commercial transactions at different prices, not a split of one order. And `custcol_sd_fg_excluderepspark` differs in only **25.5%** — it was **not** the discriminator, and it differs because a human sets it case by case. So "what is the second line?" has more than one answer, and no rule can be derived from the field data alone.

    **The resolution rule as built (change 5, commit `40168d2`):** gather **all** matching lines → filter to `isOpen` → **exactly one** open line: target it → **zero**: flagged, no write → **two or more**: `NEEDS_RESOLUTION`, carrying every candidate's quantity, received, billed, dates and rate so a human decides with the facts in front of them. `LineAmbiguous` makes the refusal structural — `to_netsuite_fields()` cannot build a write for an unresolved change.

    **No tiebreaker, ever.** `quantityReceived` looks like it would resolve the one live ambiguous case (50 units received 0 versus 200 units received 100) and it probably would — but that is **n=1**, and a wrong automatic pick **fails silently**: the wrong line is updated and the right one goes stale with nothing to notice. Surface the receipt figures for the human; never branch on them.

    **The two problems that share a symptom and need opposite fixes** — this is the distinction to hold on to:

    | | Extraction-side duplicates | NetSuite-side duplicates |
    |---|---|---|
    | What it is | one key across several carton rows in one document | one key, several PO lines |
    | Correct handling | **SUM them** (change 2) | **NEVER sum them** (change 5) |
    | Where | `extraction_schema.aggregate_lines` | `matcher._resolve_target_line` |

    Both look like "the same style/colour/size twice". Applying either fix to the other's case is a silent data error: summing PO lines would write 250 where the answer is 50 or 200; refusing to sum carton rows would write one carton's quantity as the whole shipment. A test asserts both halves together so neither drifts into the other.

    **OPEN — needs Paula:** what *is* the second line on `PO0001649` (`A320001`/`WHT`/`ALL`, 50 received 0 versus 200 received 100, both open, both due 2026-07-01)? Her answer is the only way to learn whether a rule exists. Who creates these lines and why is **out of scope for this tool** either way — it never creates PO lines.
11. **Paula's mailbox access — DECISION CHANGED 2026-08-24. It is a new shared mailbox, not her inbox.** The earlier decision ("direct Graph API access to Paula's own mailbox", 2026-08-10) is **superseded**, and for a reason worth keeping: **Graph's `Mail.Read` application permission is mailbox-level, not folder-level.** There is no way to grant an app-only application access to one folder of a person's mailbox — granting it against Paula's account would expose her entire inbox to the service. Her inbox was therefore **explicitly rejected as the target**.

    **What to build instead:** a new shared mailbox (`shipments@`), with app-only `Mail.Read` scoped to just that mailbox via **RBAC for Applications** — the mechanism that makes "this app, this one mailbox" expressible at all. Vendors are redirected there, or Paula forwards into it.

    **How mail arrives: ANSWERED 2026-11-30. Paula's forwarding rule, live since 2026-11-19.** A dry run on 2026-11-30, read-only with nothing stored and the watermark unchanged, found 98 messages:
    - **7 test messages** (2026-09-09 to 09-14), the ones §6 item 29 describes;
    - **91 from the rule**, 2026-11-19 to 2026-11-30, about 13 a day.

    **None of the 91 is processable, and they are a write-off: never ingest them.**
    - **Every one is forwarded as an item attachment.** The original email is attached to Paula's forward, so its files are not attachments of the message the poller reads. Confirmed 2026-11-30 on the newest (`#microsoft.graph.itemAttachment`). The poller treats that type as permanently unfetchable (`graph_client.AttachmentNotFetchable`), so a real poll would record all 91 as unprocessable under migration 0018.
    - **About a third are shipment-related:** shipping notices, shipment and courier emails, boat and air shipments. The rest are POs and order changes, trims and packaging, payments, and inspection reports.
    - **`po_agent.db`'s watermark is still 2026-09-14,** so a real (non-dry) poll against it would take in all 91. Do not run one. A dry run is safe.
    - **Until the rule's mode changes, every new forward joins the write-off.** The hosted poller's first-run boundary is therefore set after the first forward in the corrected mode (Deployment Plan §8.4).

    **Still OPEN: the rule's forward mode and its scope** (Deployment Plan §10, decision 9).
    - **Mode:** it has to deliver the vendor's files as file attachments, for example as a redirect or an inline forward, not "forward as attachment".
    - **Scope:** today it forwards far more than shipment mail, including payment correspondence, into a mailbox this tool reads.

    **Two different admin roles are involved, which is what makes this a scheduling problem rather than a task:** the app registration and tenant-wide admin consent need **Entra ID** admin rights (Application Administrator or Global Administrator); creating the shared mailbox and the RBAC-for-Applications scope needs **Exchange** admin rights. Confirm both exist, with names attached, before Phase 2 starts — missing admin access has already blocked this project three times (Integration record, then role permissions, twice).
12. ~~**NEW 2026-08-26 — vendors print colour NAMES; NetSuite stores 3-letter colour CODES. This blocks matching for some vendors entirely.**~~ **RESOLVED 2026-08-26 (change 7).** Kept in full because the correction matters: the original entry said no long-form colour existed *anywhere in the account*. That was too broad. It exists nowhere in the **sandbox colour list** — but it does exist on the **child item record**, and production's colour list `Name` column has it too.

    **The measurement.** 33 real extracted lines from the Legendz xlsx and the Symmetry pair. **4 matched a NetSuite line; 29 did not.** The split is entirely along this axis:

    | Vendor prints | Example | NetSuite has | Matched |
    |---|---|---|---|
    | a colour **code** | Legendz: `MLT`, `DKF` | `MLT`, `DKF` | **yes** — 4 of 4 |
    | a colour **name** | Symmetry: `NEW INDIGO`, `BLACK`, `COCONUT` | `NIN`, `BLK`/`BLC`, `COC` | **no** — 0 of 25 |

    **Where the long name is NOT.** `customlist_psgss_product_color` holds **589 values in which `name` is identical to `abbreviation`** — both the 3-letter code. Verified two ways on the same object: REST `customlist_psgss_product_color/334` returns `name='NIN'`, `abbreviation='NIN'`, and SuiteQL filtered on `id = 334` (no name predicate) agrees. The control is the size list, where the identical REST call returns `name='ALL'`, `abbreviation='A'` — so both fields *are* exposed and the colour data really is code-in-Name. The record type has 13 fields and none of the others holds a name either; `custrecordproduct_color_standard` ("Color Standard") is populated on 21 of 589 values and holds Pantone/Coloro references (`MLT → 'Coloro 122-40-14'`).

    **Where it IS: `custitem_psgss_product_color_desc` on the child item.** `NIN → 'New Indigo'`, `BLK → 'Black'`, `BLC → 'Blackcurrant'`, `COC → 'Coconut'`, `MLT → 'Moonlight'`, `DKF → 'Dark Forest'`. `custitemcolorfamily` is a coarser grouping (Blue, Purple, Neutral) and is not the name.

    **Coverage on the population that matters** — items on **open** POs, since those are the only ones a packing slip can touch (138 open POs of 1,659; 3,677 lines; 2,393 distinct items):

    | Measure | Value |
    |---|---|
    | distinct items with a colour name | **2,390 of 2,393** |
    | the three without | poly mailers and zipper bags — packaging, no colour by nature |
    | distinct colour codes on open POs | 114, **every one of which has a name** |

    **Production and sandbox provably disagree, in both directions.** A UI export of the colour list from another account state has 620 rows with curated long names (`Name='New Indigo'`, `Abbreviation='NIN'`); sandbox has 589 with codes, and for `abbreviation='B'` sandbox's `Name` is `'BLB'` where the export says `'Blue Sky'`. It is the same list — `custrecordproduct_color_standard` matches row for row. But sandbox also holds values the export lacks (id 576 `TAYLOR WHITNEY CABERNET`/`TWC`). **The item field was chosen because it is verified in the account we test against**; building on production's list would mean colour tests that pass in production and fail in sandbox.

    **The resolution rule (change 7):** canonical CODE match first — a code-printing vendor costs no item read at all — then canonical NAME match **scoped to the colours on that PO**, then flag. Never a global map, never fuzzy.

    **Why scoped — and NOT because of collision risk.** That was the original argument and the data does not support it. Measured on items appearing on open POs: exactly **one** name maps to two codes (`'Navy / Silver'` → `NAV` and `NVSL`), five codes have items that disagree on spelling (`FUS`: Fuchsia/Fucshia, `MLK`: MilkShake/Milkshake, `CHC`: Charcoal/Charcoal Heather, `NAV`, `NIN`), and **per PO there is not a single collision across all 133 open POs** (median 3 colours per PO, max 20). A global map would have collided **once**. That is not a reason to build anything.

    The reasons that survive are about maintenance, and they are sufficient on their own:

    - **No seeded table** — nothing to populate by hand across 589 colour values, and no chance of seeding one wrong.
    - **No refresh story.** A cached global map goes stale the moment a colour is added, and colour values *are* still being added (the newest in sandbox was created 2026-06-03). A per-PO lookup is built from live data every time.
    - **No drift** between what a map claims and what the PO actually holds, because the lookup is derived from the PO's own lines.
    - **Coverage is not a differentiator either way:** all 114 codes on open POs have a name, across 2,390 of 2,393 items.

    If two colours on one PO ever *do* collide, the change flags with both candidates and picks neither — that path exists and is tested, it just has never fired on real data.

    **Retracted figure, which should not be requoted:** an earlier probe reported "51 codes carry multiple descriptions" and a value holding `'Black'`, `'INDe'` and `'Indigo'`. That came from joining the colour list to `item.custitem_psgss_product_color`, which is **empty on child matrix items** — an invalid join. The correct pairing takes the code from the PO line (`custcol_product_color`) and the name from the item.

    **Provenance is now persisted** (migration 0002): the method, the printed value looked up, the resolved code, the long name that supplied it, and the item whose record said so. Not reconstructable later — the item read is not stored, and a PO's colour set changes as lines are added or received — so "why did NEW INDIGO become NIN" is a query rather than an archaeology exercise.

    **What NOT to do, still:** fuzzy-match by initials or substring. `BLK`/`BLC`, `COO`/`COC` and `HER`/`H` are all live values, and a wrong colour writes a quantity against the wrong product. Three tests assert those pairs never cross-match.

    **Result on the real corpus:** 29 of 33 lines now match, up from 4. The remaining 4 are the `DFK` lines — see item 13.
13. **NEW 2026-08-26 — the Legendz slip prints both `DKF` and `DFK`, and the extractor read both correctly.** Not an extraction error. The two forms are two different cells on two different rows, transcribed faithfully:

    | Cell | Verbatim | Style on the same row |
    |---|---|---|
    | `D6` | `'DFK'` | `C6 = 'PO#1657，M630018'` |
    | `D15` | `'DKF'` | `C15 = 'PO#1657，M680009'` |

    NetSuite settles which is right: `PO0001657` carries `M630018` in **DKF and MLT**, and `M680009` in **DKF and MLT**. So row 6's `DFK` is a transposition of `DKF`, and `DFK` is not among the 589 colour values at all. A vendor typo, worth raising with Legendz — four lines (148, 205, 188 and 32 units) cannot be matched because of it.

    **The extractor still has zero observed errors** across every real document run so far. Worth stating plainly, because "we extracted both forms" looked at first like the first extraction failure and would have contaminated the calibration corpus if recorded as one.

    **The permanent lesson:** a 3-letter code carries **no redundancy** — `DFK` is exactly as plausible-looking as `DKF`, and nothing in the string reveals the transposition. So a printed code must be **validated against the colour list**, never trusted because it looks like a code. The current behaviour does this correctly by construction: an unknown code matches no line and flags.
14. **NetSuite's M2M certificate expires 2028-08-03** — calendar reminder only, no automated alert. Low urgency given the lead time, but worth a real alert once this is hosted on Azure rather than relying on memory.
15. ~~**NEW 2026-09-02 — a filename could EXCLUDE an attachment, and did: three packing-list sheets were thrown away unopened.**~~ **FIXED 2026-09-02.** `FW26 ... PO-1624 USA -  Clearance Invoice.xlsx` matched the `invoice` filename rule, which was marked unambiguous, so triage never opened it (`method: filename`). Inside were four sheets: `COMMERCIAL INVOICE`, then `PO-1624 20138` / `20139` / `20140`, each headed `Packing list` at H8 with a full per-size grid. That workbook is the only size-level source for PO 1624.

    **This was a regression in judgment, not a missing feature.** The classifier had scored 8/8 earlier *precisely because it opened* a file named `SD #1720, 1721 INVOICE, PACKING LIST.pdf` and correctly called it a commercial invoice. Content inspection is the part that demonstrably works; letting the signal known to be unreliable in both directions short-circuit it inverted the design.

    **The rule now, stated so it cannot drift back:** a filename hint may **prioritise or deprioritise**; it may **never exclude**. Only content, or a file that will not open, excludes. Concretely, in `classify_attachments` every readable attachment goes to the content check (once per set of bytes: since migration 0011 a verdict already stored on the `attachments` row under the same SHA-256 is replayed instead of re-asked — see the gotcha in `CLAUDE.md`), and the name's remaining jobs are to seed a prior (overridden by whatever content says) and to order the survivors in `ClassificationResult.primary` — where a packing-named file wins over an invoice-named one, but the invoice-named one is still selected and still available as a cross-check. `AttachmentClassification.filename_hint` keeps the name's claim as the audit trail for the disagreement.

    **The one exception stands:** the inspection-report ban still short-circuits before any content read. That is keyed on document **type** and is Paula's ruling (2026-08-11), not a filename heuristic — and it is exactly why it does not generalise to the word "invoice".

    Cost of the fix: one preview per readable attachment instead of per suspicious one, in the same single API call. A few thousand tokens against discarding a vendor's only size-level source.
16. ~~**NEW 2026-09-02 — the size-header detector recognised only LETTER sizes, so every numerically-sized sheet looked sizeless.**~~ **FIXED 2026-09-02.** `_find_size_header_row` compared cells against a hand-written set of `XS`…`4XL`. It therefore could not see the footwear sheet's `K28='8'`…`Q28='14'` (strings) or Tainan's `I7=30.0`…`O7=42.0` (floats). Both sheets classified as "packing list but no per-size quantities" and were excluded. **This was the real numeric-size blocker** — canonicalising the token set earlier fixed full-width `２Ｘ` but did nothing for numbers, and item 4 above had already established that **39 of the account's 46 sizes are not letter sizes**.

    A bigger hand-written set would have been the same bug again, so the vocabulary is now **read from the live `customlist_psgss_product_size`** and cached in a generated snapshot: `size_vocabulary.py`, `netsuite_size_list.json` (46 values, `python size_vocabulary.py --refresh` to rewrite, `--check` to report drift without writing). Recognised forms: bare integer strings (`'8'`), integers arriving as floats (`30.0` → the label `30`, **not** `'30.0'`), decimals (`9.5`, `10.5`), and waist-inseam pairs (`32-34`) matched whole against the list rather than parsed.

    **Bare numbers need one test more than letters**, because a row of quantities is also a row of bare numbers. Two things separate them, both measured against the real sheets: **list validity** (Tainan's net-weight row `0.39`…`0.48` yields zero valid labels; the footwear carton row yields two, under the threshold of three) and **monotonicity** (a size scale is printed ascending; Tainan's quantity row `30 | 30 | 3 | 90 | 6` has three valid labels but does not ascend). Monotonicity is required only when *every* hit is a bare number — a row containing `S` or `32-34` has already identified itself, and a descending letter row is still a size row.

    Residual, accepted knowingly: an adversarial row of ascending, all-list-valid quantities would still match. A hit only adds a preview region for the classifier to read, so a false positive costs a few hundred tokens while a false negative sends a whole shipment to manual entry. **`matcher.SIZE_ALIASES` was NOT touched** — every size on both new slips already exists in the NetSuite list, so there is nothing to alias.
17. ~~**NEW 2026-09-02 — legacy `.xls` was unreadable, blocking a vendor entirely on file format.**~~ **FIXED 2026-09-02.** Tainan's packing list begins `d0cf11e0a1b11ae1` — an OLE2/BIFF compound document, not OOXML. openpyxl cannot open one, so it raised `DocumentUnreadable` and triage excluded the file. It is the **only** size-level source for PO 1725.

    `xlrd>=2.0` now reads BIFF (recorded in `requirements.txt`), and **routing is by magic bytes, not by extension** (`claude_extractor.sniff_format`) so a renamed or mis-saved attachment still lands on a reader that can read it. Both readers produce identical `SheetGrid`s, so nothing downstream knows which ran. Two conversions earn that parity: BIFF dates are floats against a workbook epoch (an unconverted cell renders `46244` where the OOXML path renders a real date), and BIFF numbers are all floats (an integral `30.0` renders `30`, which is what the size list holds).

    **A trap worth knowing:** openpyxl validates the **extension** before looking at the file, so a genuine OOXML workbook saved as `.xls` is refused with `InvalidFileException` on the name alone. Signature routing does not hold end-to-end unless the bytes are handed to it directly — `open_workbook` does that for any suffix outside `.xlsx/.xlsm/.xltx/.xltm`. Found by a test, not by review.

    `open_workbook` itself stays openpyxl-only on purpose: its callers use the real openpyxl object, and imitating that API over xlrd is a lot of surface for one vendor. `read_workbook_grids` is the format-agnostic entry point, and it is what the classifier and the Claude extractor use.
18. ~~**NEW 2026-09-02 — `shipment_pos.po_number_key` was not canonical, so the same document ingested differently run to run.**~~ **FIXED 2026-09-02.** One extraction of the footwear workbook returned `'1624'` for two of its three sheets and `'PO0001624'` for the third, and which sheet got which **varied between runs**. `po_tranid` normalises both for lookup, so PO *resolution* never noticed — but the raw strings were also dict keys and were written to the database, so one PO became **two `shipment_pos` rows**, its lines split across two parents, and the PO was read from NetSuite twice. Same class as the `NEW  INDIGO` double-space nondeterminism (§7, "Row identity must be the canonical key").

    `netsuite_client.po_number_key` is now the single grouping and storage key (`'1624'`), derived **through `po_tranid`** so there is one digit-extraction rule rather than two that can drift. Applied in `ingest` (grouping, colour lookups, the DB write) and in `matcher.build_proposed_changes` (so the matcher's `colour_lookups` keys line up with what ingest stores). A reference `po_tranid` refuses — no digits, or more than one distinct number — falls back to the canonical form of the text: deterministic, without inventing a PO number, and resolution still reports `NOT_FOUND`.

    **A second, quieter instance of the same bug in the same row**, found by the test rather than by inspection: `po_number_printed` took the *first* matching line's rendering, which is also whichever came first that run. It now stores **every distinct rendering, sorted** (`1624 / PO0001624`) — deterministic, and more truthful, since the column exists so a reviewer sees what the vendor wrote and the vendor wrote two things.
19. ~~**NEW 2026-09-02 — the size can be split across TWO axes, and reading either alone collapses two real sizes into one.**~~ **FIXED 2026-09-02.** Tainan's sheet `ACT` puts the **waist** across the column headers (`I7=30.0` … `O7=42.0`, floats) and the **inseam** in a row-block label several rows above the rows it governs (`H11='INS 32'`, then `H24='INS 34'`). The same column therefore means a different size in each block: column J beneath `INS 32` is `32-32`, and beneath `INS 34` it is `32-34`. NetSuite's PO 1725 keys its 28 lines on exactly those pairs, so **neither axis identifies a size on its own** and the pair appears in no single cell.

    Before this, every line came out keyed on the waist alone with the two inseams **summed** — `22` where NetSuite holds `16` and `4` — and none of the 29 extracted lines matched any of the PO's 28.

    **This was never a parser failure.** The extractor read the structure correctly and said so unprompted: *"Each colour is shipped in two inseam lengths (INS 32 and INS 34 carton sections, with a separate recap block for each), but the printed size labels are…"*, and it warned that the lines would look like duplicates. What it lacked was permission to combine the axes and knowledge of the target spelling. So the fix is a prompt change plus a constraint, not a new parser:

    - **`PACKING_SYSTEM_PROMPT` rule 8** (and rule 9 on the multi-doc prompt) describes the layout and asks for the combination, one line per combination.
    - **The account's 46 size values are shown to the model** as a second, cached system block (`claude_extractor.size_vocabulary_block`), so `30-32` versus `30/32` is a lookup rather than an invention. Deliberately a separate block from the pinned prompt text: a `size_vocabulary.py --refresh` would otherwise change `prompt_fingerprint()` and look like a forgotten `PROMPT_VERSION` bump.
    - **The guarantee is in code, not in the prompt.** `extraction_schema.enforce_size_composition` accepts a composed size **only** if it exists in `customlist_psgss_product_size`. "This is a real size in this ERP" is a checkable claim, and anything checkable should not rest on a generation.

    **What a rejection does, and does not do.** It flags: confidence forced to `low`, both printed axes preserved, and the size left **exactly as emitted** — not blanked, not rewritten. **No separator is ever guessed.** A `30/32` against a list holding `30-32` flags rather than being "corrected", because a separator rule inferred from one document would be applied silently to the next, and the account's own spelling is the only authority on how a size is written.

    **The gate is the SECOND axis, and that is what keeps it inert elsewhere.** A row counts as composed only when it declares `size_axis_secondary`. Four of the five corpus vendors compose nothing and are untouched — which matters more than it sounds: Inprotex prints `XXL`, which is **not** in the account's list at all (NetSuite spells it `2X`), so validating single-axis sizes here would break a vendor that has been correct for months. `matcher.SIZE_ALIASES` still owns vendor-label-to-NetSuite mapping and was not touched.

    Provenance is persisted (migration 0003: `size_composition_method`, `src_size_axis_primary`, `src_size_axis_secondary`, with a check constraint that a composition must carry **both** axes). Same reasoning as the colour columns: `32-34` on its own does not say which column header and which block label produced it, or that the vendor never wrote `32-34` anywhere.

    **Result, live against sandbox 2026-09-02.** 56 lines, **56 of 56 composed and all 56 accepted** — zero rejections — producing exactly the 14 real pairs. **All 28 lines of the authoritative `ACT` sheet matched their NetSuite line 1:1 and correctly** (`30-32`→line 1, `30-34`→line 8, `32-32`→line 2, `32-34`→line 9), up from **0 of 29**. Colour resolved alongside (`NIN`→New Indigo, `SLV`→Silver) on 2 item reads.

    Worth recording how the model handled a wrinkle nobody had specified: **the recap blocks are not labelled with their inseam.** `INS 32` sits at `H11` and `INS 34` at `H24`, governing the *carton* sections; the recap tables at rows 46–49 and 52–55 carry no inseam label at all. The model attributed each recap to an inseam by matching its `ACTUAL` row against the carton rows, and said so: *"Recap block at rows 46-49 is unlabelled for inseam; identified as INS 32 because its ACTUAL row matches the INS 32 carton rows exactly"* — then marked those lines `medium`, which is the correct call.

    **So the 28 matched lines are still `NEEDS_ATTENTION`, and the reason is `extraction confidence medium` — nothing to do with size.** That is the already-documented §7 finding ("the confidence signal is INERT for triage") firing again, this time for a defensible cause. Sizes are solved; the flag is the known uncalibrated signal, and these 28 lines are good calibration rows: a correct match, a stated reason, and a human verdict still to record.
20. ~~**NEW 2026-09-02 — the Tainan file's two sheets, `ACT` and `REV`, are two versions of ONE shipment.**~~ **RESOLVED 2026-09-02, by comparing the numbers rather than the structure.** They are not two versions of one document; they are two **different kinds** of document. `ACT` is the packing **RECORD**. `REV` is an 8%-target **PLAN**.

    **The deciding evidence is that `REV`'s "ACTUAL" figures are calculated.** `REV` carries fractional rows the `ACT` sheet does not have at all:

    ```
    REV R45  INS 32   17.28  91.80  90.72  71.28  28.08  20.52  4.32   = 324
    REV R51  INS 34    4.32  14.04  22.68  38.88  16.20   9.72  2.16   = 108
    ```

    Those are **`ORDER x 1.08`, with the arithmetic left on the sheet**, and `REV`'s ACTUAL row is that row **rounded** — 7 of 7 cells on both NEW INDIGO blocks (5/7 and 6/7 on SILVER, the deviations adjusting the totals down). `ACT`'s ACTUAL matches the same uplift on only 2/7, 3/7, 2/7 and 4/7 — no better than chance for small integers — and reconciles instead with its own irregular carton detail. **An "actual" equal to order x 1.08 is a plan; an "actual" that is not derivable from the order is a count.**

    | ACTUAL vs `round(ORDER x 1.08)` | NIN INS32 | NIN INS34 | SLV INS32 | SLV INS34 |
    |---|---|---|---|---|
    | **REV** | **7/7** | **7/7** | 5/7 | 6/7 |
    | **ACT** | 2/7 | 3/7 | 2/7 | 4/7 |

    **What the two sheets agree and disagree on.** Every one of the 28 `ORDER` cells is **identical** across both sheets, totalling 800 on each — and both reproduce PO 1725's 28 NetSuite lines exactly (NIN `30-32`=16, `32-32`=85 … SLV `42-34`=2). The `ACTUAL` figures differ in **18 of 28 cells**: `ACT` 865 pcs in 34 cartons (+8.125%), `REV` 860 in 33 (+7.5%), **net −5 pieces**. So whatever `REV` revised, it was not the order.

    **RECENCY IS MOOT, and that is why this is resolved rather than waiting on Paula.** You do not post a plan, whenever it was written. A newer plan does not override an actual count — the two sheets are different kinds of document, not two drafts of one, so "which is newer" is the wrong question. (For the record, nothing in the file answers it anyway: both headers read `2026-08-10` on all four pages, there is no version cell, and the only `REV` text is the sheet's own label at `D40`/`D114`. The filename's `Correction on Aug.10 from Aug.07` refers to *file* versions.)

    Supporting detail, all consistent with a plan: `REV` also holds a **blank `KETERANGAN` production block** (CUTTING / SEWING / WASHING / PACKING, no values), **intended pack ratios** (`30-32=34`, `34-36=32`, `38-40=30`), and two real data-entry errors (`R17`: `GW 1.15` / `NW 0.00` for 27 pcs; `R85`: carton range reads `'18-'` where `ACT` reads `'19-20'`). Its lines also came back **`high`** confidence against `ACT`'s **`medium`** — not a vote for `REV`, but the shape of confidently extracting the wrong document.

    **Behaviour is now deliberate rather than accidental.** `ACT` won because its style matched PO 1725 and `REV`'s `50144-2` did not — the right outcome by coincidence, with nothing recording it. `matcher.describe_sheet_selection` now states the choice on the shipment (*"this document contained 2 sheets with different style codes; ACT (50144) matched PO 1725 on 28 of 28 line(s); REV (50144-2) did not"*), it lands in the audit detail, and a test pins it so the non-matching sheet cannot later be made to win silently. Note the headline extraction total (1725 units) is still the sum of both sheets and means nothing on its own — read the per-style split.

    **SUPERSEDED 2026-09-28 — `REV` is a HIDDEN worksheet, and hidden worksheets are no longer extracted** (`claude_extractor.visible_grids`; each skip is named on the shipment as *"sheet 'REV' NOT extracted — hidden worksheet (state: hidden)"*). The vendor sent one visible sheet; the style-code coincidence above is no longer what keeps the plan out, and the 28 `REV` proposals (all `NEEDS_ATTENTION` on style `50144-2`) no longer exist. Carton backing could not have done it: `REV` carries its **own** 26 carton rows at the same row numbers as `ACT` (12-19, 25-29, 84-91, 98-102), 22 of them different, summing to its own 860 against `ACT`'s 865. Both recaps are backed, each by its own sheet.

21. **Two retracted findings from the ACT/REV work, named by value so they cannot be requoted** (same reason as the retracted "51 codes" figure in item 12).

    **RETRACTED: "the carton rows sum to 202 against a recap of 324, so they do not reconcile."** Wrong, and the reconciliation is exact. The carton grid's waist cells hold quantity **per carton**; the carton count is in column **T** and the extended total in column **U** (`U = S x T`). Row 13 reads `A='2-3'` (two cartons), `J=32` (32 per carton), `S=32`, `T=2`, `U=64` — 64 pieces, not 32. Summing the waist cells directly is what produced 202. Corrected, `ACT`'s NIN INS 32 cartons total **324**, matching its recap to the unit, and all eight carton sections across both sheets reconcile exactly with their recap blocks. **Do not quote 202.**

    This also upgrades the inseam attribution from inference to measurement: recap **block 1 = INS 32** and **block 2 = INS 34**, confirmed on all four blocks of both sheets by extended carton totals (NIN 324 / 110, SLV 323 / 108 on `ACT`; 324 / 108 and 322 / 106 on `REV`). Earlier notes describing that attribution as "inferred from position" are superseded.

    **RETRACTED: "the recap blocks are not labelled with their inseam."** True of `ACT` only. `REV` **does** label them — `H45='INS 32'`, `H51='INS 34'`, and again at `H119`/`H125`. `ACT` carries `INS` labels only on its carton sections (`H11`, `H24`, `H83`, `H97`). The original claim was made while looking at `ACT` and generalised without checking `REV`. The practical consequence is the opposite of a problem: it is why the extractor had to derive `ACT`'s attribution and honestly marked those lines `medium` (see §7), and it is one more asymmetry consistent with `REV` being the planning worksheet.

22. **NEW 2026-09-02 — the empty-size line is a vendor data-entry error, not a composition or a MIXED-carton problem.** It comes from `REV!R85`, where `CTN NO` reads `'18-'` — a truncated carton range, with cartons apparently skipped — and the extractor emitted a quantity-0, low-confidence placeholder rather than dropping the anomaly. **Unrelated to the `MIXED` rows** (`H19`, `H28`, `H29` on `ACT`), which are ordinary multi-size cartons that spread their quantities across several waist columns and read correctly.

    Behaviour is right as-is and is now pinned by a test: a blank size is not a size, so it is never used as a merge key, never matched, and stays flagged. Worth noting only because it is on the `REV` sheet, alongside that sheet's other data-entry errors, which is one more asymmetry consistent with item 20's conclusion that `ACT` is the packing record and `REV` the plan.

23. ~~**NEW 2026-09-09 — a slip with several transport-mode recap rows lost all but one of them.**~~ **FIXED 2026-09-09 (change 8, transport modes).** *Label collision worth knowing: item 9 also records a "change 8" — the tranId transformation of 2026-08-31. Two unrelated changes carry that number, so cite them by subject rather than by number.* The footwear slip for PO 1624 splits each size across a `By Sea` row and a `By UPS` row, and NetSuite holds a separate PO line for each. The tool took `By Sea` only — **not by decision**: the extractor picked one row and nothing downstream looked for others, so the UPS portion vanished silently.

    **SUPERSEDED IN PART 2026-09-23 — Paula ruled PO 1624's `By UPS` quantities a LATER shipment** that the factory should have put on its own packing slip. The general rule that replaced "propose both": a quantity row is shipment data only if cartons in the same document back it (`carton_backing.py`, no label matching). On this slip only the `By Sea` rows are carton-backed, so the `By UPS` and `Ordered Qty` rows are removed with a `NOT SHIPMENT DATA` warning, and footwear drops from 44 proposals to 28. The recap-label key and the assignment machinery below stay: a slip whose several transport-mode rows are ALL carton-backed is still proposed row by row for Paula to assign. The account below is the history of the 2026-09-09 fix.

    **EXTENDED 2026-09-28 — carton backing now spans the attachments of one shipment.** PO 1720/1721's primary is the covering PDF: recap rows, no cartons, so all 25 lines were `UNVERIFIABLE` and held for review. The carton-detail PDF in the same email prints the missing half — 76 single-carton rows — and its colour blocks sum exactly to the five recap rows (cartons 1720 #1–28; 1721 W520005 #1–9 and #10–18; W600001 #1–15 and #16–30). Those 25 lines are now `BACKED`, citing the other document's rows. The cross-document pass only upgrades: a recap no other attachment backs stays flagged, never dropped. Inprotex's and Legendz's workbooks, in the same email but for other POs, back none of the 25 (tested). The same day, the summary walk-up began passing through a refused subtotal, so the PDF's `PO TOTAL` rows stopped counting as cartons (0 of 924 stored workbook verdicts moved).

    Paula's ruling: **propose both, she assigns.** Implemented as extraction emitting one line per size per recap row tagged with that row's label verbatim (`recap_label`), the label joining the extraction-side canonical key, aggregation grouping on it, and a new `NEEDS_ASSIGNMENT` state that surfaces both sides and pairs nothing.

    **THE ASSIGNMENT IS PERMANENTLY MANUAL, and the reason is measured, not assumed** (73 duplicate-key groups across six POs — see item 24 for the full survey). `_assignment_payload`'s docstring carries it so it cannot be re-litigated from memory:
    - **No per-line transport-mode column exists** — 49 line fields, none of them mode, carrier, incoterm, freight or vessel.
    - **`rate` and `leadTime` are identical on both lines in all 73 groups.** If mode were modelled per line, those two are exactly what would differ; their agreement is the strongest available evidence that it is not.
    - The header's `shipMethod` is per-PO, empty on 3 of 6 surveyed, and reads `BOAT` on the very PO carrying a UPS portion.
    - **Quantity equality is not a discriminator.** It appeared to work on PO0001624 only because the receipts were already posted there, so both lines already reflected the shipment and one side matched exactly. On a PO awaiting the update — the only kind this tool acts on — both lines carry ordered quantities and match neither row.

    **NEVER key the pairing on `custcol_override_expected_receipt` or `custcol_sd_updatedreceiptdate`.** They differ in 31 of 73 groups, so they look like signal. They are an **echo**: this tool writes both fields, so pairing on them would let its own past writes decide its future pairings, and the correlation would strengthen with every run whether or not it was ever right. The most convincing-looking candidate here is the most dangerous one. (`custcol_sd_fg_excluderepspark` differs in 51 of 73 — the most of any custom column — and is out of scope entirely.)

    **Adding the label to the key is not a reversal of item 10's finding.** Item 10 established that a key collision on the **NetSuite** side cannot be fixed by improving the key, because the information does not exist there. Here it does: **the slip labels its own rows.** Reading a label the document prints is not the same act as inventing a distinction NetSuite does not record. Opposite situations, opposite answers.

    **Migration 0004** widens `ux_proposed_changes_canonical_key` to include `key_recap_label` — un-widened it *forbade the second row*, rejecting in the database what should reach a human — and adds a guard the schema never had: **`ux_proposed_changes_one_line_per_shipment`**. That is the mirror image of `ux_change_candidates_one_selected`, which stops one change selecting two lines while nothing stopped **two changes selecting one line**, whose second write silently overwrites the first. Unreachable while every key produced one row; reachable the moment two rows share a key; so it ships with the change that creates the risk. Scoped per shipment, because a later shipment updating the same line is normal. **Mis-scoped, and fixed by migration 0017 (2026-11-09):** line numbers restart on every PO, so keying on the shipment made a multi-PO email fail outright. It is now `ux_proposed_changes_one_line_per_po` on (shipment_po_id, ns_line_id); see §8 lesson 34.

    **Result, live 2026-09-09.** Footwear went from 28 proposals to **44** — **16 assignment groups covering 32 changes, plus 12 unambiguous singles** — and the arithmetic reconciles exactly against the sheets: 6 dual-row sizes on `20138` (size 14 has `By UPS` 0), 5 × 2 colours on `20139`, and `20140`'s 7 sizes are unlabelled singles. All four single-recap vendors are unchanged and report **zero** recap labels and **zero** assignment cases: **Inprotex 6,387 units / 77 lines, 77 of 77 targeted** (all six POs resolved this run, against 53 of 77 previously when two of them hit sandbox read timeouts), Legendz 1,049 / 8, Symmetry 1,669 / 25, and Tainan 1,725 / 56 with 28 targeted.
24. **NEW 2026-09-09 — the duplicate-line survey, and what it rules out.** Kept in full because it is the evidence base for item 23's "permanently manual", and because every field in it *looks* like a discriminator until measured. 73 duplicate-key groups across PO0001624 (16), PO0001620 (4), PO0001514 (1), PO0001649 (1), PO0001555 (41) and PO0001366 (10).

    **Identical on both lines in all 73 groups**, so carrying no signal whatsoever: `rate`, `leadTime`, `units`, `item`, `itemType`, `matrixType`, `isClosed`, `isBillable`, `matchBillToReceipt`, and every `custcol_ava_*`, `custcol_scm_*`, `custcol_sd_tmpl_*` and `custcol_product_*`.

    | Field | Differs | Why it is not a discriminator |
    |---|---|---|
    | `isOpen` | 16/73 | **All 16 are PO1624.** Elsewhere 0/4, 0/1, 0/1, **0/41**, 0/10. Means closure state |
    | `quantityBilled` | 73/73 | Tracks quantity. "Exactly one line unbilled" is 16/16 on 1624 and **0** on the other four |
    | `expectedReceiptDate` | 30/73 | **Identical on all 41 PO1555 groups**; where it differs nothing labels which date is sea |
    | `custcol_override_expected_receipt` | 31/73 | An echo of this tool's own writes — see item 23 |
    | `custcol_sd_updatedreceiptdate` | 31/32 | Same |
    | `custcol_sd_fg_excluderepspark` | 51/73 | Out of scope by standing instruction; a RepSpark flag, not a mode |
    | `description` | 21/73 | **Identical within every PO1624 group** (it is the item description) |
    | `line` number | 73/73 | The higher line number carries the smaller quantity on 1624/1620/1555/1366 — but that is a *quantity* observation, silent about mode, and it inverts the moment an air shipment is the larger one |

    **And most duplicate-key pairs are not transport splits at all.** On PO1555 — the largest set at 41 groups — both lines share one date, both are fully received, both fully billed, neither has an override. Same on 1620, 1514 and 1366. Only PO1624 shows the asymmetric one-open/one-closed shape. So a rule of "two recap rows means update both lines" must not be generalised into "a duplicate key means a transport split"; the two are different phenomena that happen to coincide on one PO. Worth asking Paula what these pairs mean on the other POs before anything keys on them.

25. **NEW 2026-09-09 — the footwear workbook's ACTUAL labelled figures, because a wrong set has been circulating in this project's briefs.** Read off the sheets cell by cell, not from any prior note:

    | Row | Sheet `20138` | Sheet `20139` (twice — two colour blocks) | Total |
    |---|---|---|---|
    | labelled `By Sea` | 256 | 592 + 592 | **1,440** |
    | labelled `By UPS` | 44 | 8 + 8 | **60** |
    | **unlabelled** recap (sheet `20140` R39) | — | — | **600** |

    `1,440 + 600 = 2,040`, and **2,040 is the document grand total** — printed on sheet `20140` at R41 beside `255` cartons. The extractor reproduces every one of these figures exactly.

    **The previously-circulated "By Sea 2,040 / By UPS 140 / Ordered 2,180" is WRONG.** Named here so nobody re-derives it from an old note:
    - **2,040 is the grand total, not the By Sea subtotal.** It is the three labelled `By Sea` rows *plus* sheet `20140`'s unlabelled 600.
    - **140 appears nowhere in the workbook.** It is `2,180 − 2,040`, subtracted from a figure that was itself mis-read. The labelled `By UPS` rows sum to **60**.
    - **2,180 appears nowhere either.** There is no document-wide `Ordered` row; sheet `20138` alone prints `Ordered Qty`, at 300.

    The error was self-reinforcing, which is why it lasted: `1,440 + 600 = 2,040` makes the wrong reading arithmetically satisfying, and the subtraction then manufactures a plausible companion figure out of nothing.

    **Sheet `20140`'s 600-unit recap row carries NO transport-mode label, and it stays unlabelled.** Its `recap_label` is empty, its 7 lines take the ordinary single-row path, and they account for 7 of the 12 non-assignment changes. **Do not attribute it to a mode.** The temptation is real — 1,440 + 600 reconciling to the grand total makes "so the 600 must be sea" feel obvious — but the sheet does not say so, and extraction rule 2b exists precisely to stop the tool inventing a label the document withholds. If that 600 needs attributing, Paula attributes it.

26. **NEW 2026-09-09 — the Graph credential chain is live, and one thread is still open with IT.** Recorded because it is the state Phase 2's intake job assumes, and because the *way* each part was established differs.

    | | State | How |
    |---|---|---|
    | Certificate on the app registration | **working** | `scripts/probe_graph_auth.py` mints a token with it — observed, not reported |
    | `Mail.Read` granted **and** admin-consented | **working** | the target mailbox read returns `200`; an unconsented application permission returns `403` on the call itself, so the read proves both |
    | Mailbox scoping (RBAC for Applications) | **OBSERVED** | a second, populated mailbox in the same tenant returns `403 ErrorAccessDenied` at step (d). Previously only asserted by IT |
    | A second certificate alongside ours | **UNKNOWN — open** | see below |

    **The open thread: ask IT to list the thumbprints currently on the registration.** This tool cannot see them. Listing an app registration's own credentials needs `Application.Read.All`, which this app does not have and should not be given for reading mail. IT did state in the morning that ours was the only certificate — but that was *before* the upload that actually put ours there, so it describes a registration state that no longer exists. Any thumbprint other than `E05CF5DB8EBFC7CAF259FD5EA6678B966353F016` is an **unclaimed public key**: nobody here holds its private half, so it cannot serve this pipeline, and its presence means Entra would accept an assertion signed by whoever does.

    **The certificate took two attempts to land, and the failure mode is worth knowing.** The first probe run got `AADSTS700027` (*the key was not found*) despite that morning's confirmation that the thumbprint was correct — it was correct, and it had not been uploaded. Re-verifying the local pair immediately afterwards is what isolated the fault to the Entra side rather than leaving it ambiguous. `GRAPH-SETUP.md` carries the timeline; the general lesson is §8 lesson 11.
27. **NEW 2026-09-14 — the write-back test re-ran under the current SEVEN-permission role and passed.** Recorded because the previous pass was a claim about a role that had stopped existing.

    **What was wrong with the old evidence.** `test_phase1_writeback.py` passed on **2026-08-04** against a **five**-permission role. The role then gained `Reports > SuiteAnalytics Workbook` on 2026-08-12 and `Setup > Custom Lists` after it, and `netsuite_client.py` changed across seven commits. Nothing re-ran the test. The sentence "the write path works under the least-privilege role" stayed in the build plan and quietly changed meaning underneath itself.

    **The re-run, 2026-09-14, sandbox `1321665-sb2`, PO internal id 8489541 line 18** (`M120246 : M120246-Waterman Polo-TID-3X`, style/colour/size confirmed before writing):

    | Field | Before | Written | Read back | Reverted to |
    |---|---|---|---|---|
    | `quantity` | 2 | 99 | 99 | 2 |
    | `expectedReceiptDate` | 2026-07-15 | 2026-06-27 | 2026-06-27 | 2026-07-15 |
    | `custcol_override_expected_receipt` | False | True | True | False |
    | `custcol_sd_updatedreceiptdate` | None | 2026-06-27 | 2026-06-27 | None |

    All four in **one** PATCH — `HTTP 204` — then verified individually, reverted, and **each revert verified too**. Exit 0. Auth was M2M/JWT with no browser, token in ~4s.

    **It also rules out the quiet failure, which is the reason the test reads back field by field.** NetSuite can accept a PATCH with `204` and **silently discard** a field the role is not permitted to write — no error, no indication, the old value simply still there. A test that checked only the status code would pass on a role that wrote nothing. Both custom fields, the two most likely to carry field-level access restrictions independent of record-level Edit, came back changed.

    **The rule this produced, now written into `NETSUITE-M2M-SETUP.md` and the build plan's Phase 4 role procedure: ANY change to the role's permission set — add, remove, or re-level — re-runs this test, and the result gets dated here.** The gap existed because nothing connected a permission change to the test that had proven the write; they were related only in someone's memory. Linking them in both documents is what stops it drifting again. It costs under a minute, it reverts what it writes, and it verifies the revert.

    Note what this does **not** cover: the test targets an internal id directly, so it passes on a role with no collection access at all. That is why a five-permission role would pass here and still fail on every real vendor document — see §6 item 2 and the `400 USER_ERROR` signature in the setup doc.


28. **NEW 2026-09-14 — the first live extraction found four defects, and not one was visible in its output.** Kept in full because the shape repeats: every one produced a plausible result, and all four were found only by instrumenting the run rather than by reading `proposed_changes`.

    | # | Defect | What it looked like |
    |---|---|---|
    | 1 | the content-addressed store passed a SHA-256 as the filename, so every filename rule in `attachment_classifier` silently stopped working | nothing — one warning string naming a hash |
    | 2 | `doc_type` was computed and discarded; `_upsert_attachment` wrote it only on INSERT and the poller inserts first | seven attachments `UNCLASSIFIED` after a run that excluded three of them |
    | 3 | a usable packing list that is not parsed had its lines dropped with only prose to say so | a warning naming two SHA-256s |
    | 4 | no usable NetSuite client, so nothing resolved | *"resolved to a NetSuite line: 0 of 25"* — reads as a matching failure |

    **Defect 1 is the one to remember, because the store was right and the wiring was wrong.** Content-addressing is correct: the filename IS the hash, which is what makes the store agree with the database by construction. But the classifier takes **two** inputs — a display name and a byte source — and they had been the same object for so long that nothing noticed when they stopped being. The inspection-report ban, the payment-request rule, the rollup preference and the Inprotex trap were all inert against stored attachments. **A signal does not announce its own absence.**

    **Defect 4's root cause was one line further down**, and it is why the zero was believable: `NetSuiteClient` takes `account_id` first and `config` third, so `NetSuiteClient(cfg)` binds a `NetSuiteConfig` to `account_id` and yields a **mock client with no data**. It now raises. A constructor that accepts the wrong thing in the right position is a defect generator, not a convenience.

    **What the run got right, and it is worth recording as the control:** `SYMMETRY_EXPECTED` reproduced **exactly** — 25 keys, 1,669 units, zero differences against committed ground truth. Both inspection reports and the payment request were excluded on **content**, with **zero** extractor calls, verified by counting invocations rather than by observing absence — which is the only way to tell *"excluded before the call"* from *"called, returned nothing"*, and for a document carrying real bank details that difference is the whole point.

    **The backfill cost five cents.** Re-classification is 2 calls over previews; re-extraction would have been dollars. Separating the two stages is what made fixing defect 2 cheap.

29. **NEW 2026-09-14 — the first clean end-to-end run against the live mailbox, with numbers.** Recorded in full because it is the first time every stage ran in sequence on real mail, and because two of its figures answer questions that had been open on assumption.

    **7 messages in → 4 shipments.** Two were duplicate forwards of one Symmetry notice (21:41 and 21:43) and were **short-circuited on `shipments.primary_attachment_sha` before any model call** — `INGEST_SKIPPED_DUPLICATE` in `audit_log`, both pointing at the rollup's hash. One message carried no attachments and retired from the queue. The re-forward dedup was previously proven only in a test; this is it firing on real mail and saving two full extractions.

    | | |
    |---|---|
    | Messages polled | 7, zero `poll_error` |
    | Attachments | 30 joins over **18 distinct contents** — 12 deduped by hash |
    | Bytes fetched / stored | 10.1 MB / 4.9 MB |
    | Shipments | 4 |
    | `proposed_changes` | **118** |
    | `PENDING_REVIEW` with a NetSuite line id | **10** |
    | `NEEDS_ATTENTION` | 108 |
    | `NEEDS_RESOLUTION` / `NEEDS_ASSIGNMENT` | 0 / 0 |
    | Resolved to a real NetSuite line | **53 of 118** |
    | Cost | **$14.45** (849K in / 408K out) |

    **PO resolution ran end to end for the first time and got 5 of 5:** `1720`→`PO0001720`, `1721`→`PO0001721`, `511`→`PO0000511`, `533`→`PO0000533`, and **`0001725`→`PO0001725`** — a zero-padded printed form, which is `po_tranid` doing the work it was built for (§6 item 9).

    **Both documents with committed ground truth reproduced EXACTLY:** Symmetry 25 keys / 1,669 units against `SYMMETRY_EXPECTED`, Tainan ACT 28 keys / 865 units against `TAINAN_ACT_EXPECTED`. Zero differences.

    **The 108 `NEEDS_ATTENTION` are not matching failures**, which matters because the raw number reads like one: ~40 matched a PO line that is **closed** (`isClosed` ≠ `not isOpen`, §6), 28 are Tainan's **REV** sheet whose style `50144-2` is not on PO 1725 — the ACT/REV design working as intended — and ~24 are `extraction confidence medium`, the signal §7 already records as inert for triage.

    **The rollup preference fired**, for the first time since the store was introduced: `SD Actual Packing Covering` became PRIMARY rather than the carton detail. It could not before, because the classifier was being handed a SHA-256 as the filename (§8 lesson 20).

    **MULTI-VENDOR-PER-EMAIL WAS AN ARTEFACT OF THE TEST DATA, and the design question is therefore still deferred rather than demonstrated.** The one message mixing Inprotex, Legendz and Symmetry is `2026-09-14 20:31:08`, subject **"Shipment updates"** — the seeded test message, the only one with no `Fw:` prefix and the only one present before Paula's historical forwards arrived. **Paula's five real forwards each carry exactly one vendor**: Symmetry (twice, the duplicates), CMG footwear, the PL0730 vendor, Tainan. One shipment per email is what real vendor mail looks like, which is what `ingest_shipment` already assumes.

    The cost of that artefact was real, though: three cross-checks were parsed in full and none of their lines proposed — Inprotex's 77 (free, deterministic parser), the Symmetry detail's 25 (a genuine corroboration, agreed exactly), and Legendz's 8 (paid and discarded). **110 lines extracted and thrown away against 118 kept**, almost all of it caused by the seeded email rather than by the design.

30. **NEW 2026-09-16 — Paula ruled on the four questions Phase 3 was blocked on, and one of them turned out to be a live data-loss bug rather than a design question.** Recorded together because the fourth is the reason the other three matter less than it does.

    | Question | Ruling | Needed code? |
    |---|---|---|
    | Approval unit | **Per PO** | no — `shipment_po_id` was already the grouping key |
    | Partial failure | **Successes stand, failures flagged with the reason and retried individually. No rollback, no all-or-nothing** | no — matched the schema's §6 mechanics exactly |
    | Approver | **Paula only. No delegation, no backup. Work queues until she returns** | no |
    | Multi-batch quantity | **ACCUMULATE** — *"The vendor's packing slip only shows the new shipment's quantities"* | **yes** |

    **The first three confirmed what the schema already assumed.** The state machine needed no new transition: `APPROVED → WRITTEN`, `APPROVED → WRITE_FAILED`, `WRITE_FAILED → WRITTEN`, `WRITE_FAILED → APPROVED` and `WRITE_FAILED → DISCARDED` already express "some succeeded, some failed, retry those", because state is per `proposed_changes` row and `write_attempts` is unique on `(change_id, scope, attempt_no)`. No rollback edge exists, which is the ruling rather than a gap — the only outbound from `WRITTEN` is the additive `WRITTEN → APPROVED` for a date supplied late.

    **The fourth was filed as "low urgency" and was silently losing units.** §4 of this runbook had carried it since 2026-08-10 as *"Low urgency, worth asking Paula before this goes further"* — on the reasoning that it only affects a PO shipping in two separate batches weeks apart. But the failure it produces is not a mis-flag or a wrong status: a line already written to 128 that receives a second slip for 100 would be **written down to 100, losing 28 units, with nothing anywhere recording that it happened**. The urgency of an open question is not how often it fires; it is what happens when it does. "Rare and silently wrong" ranks above "frequent and visibly wrong".

    **What was built.** `matcher._accumulated_quantity` and `ingest._line_history`, plus migration 0007 (`accumulation_basis`, `accumulation_base_quantity`, both surfaced on `v_review_lines`).

    **The base is this tool's own audit trail, and that is the whole design.** The obvious implementation is `line.quantity + slip`, and it is wrong: `quantity` is in `WRITABLE_LINE_FIELDS` (the only field there since 2026-11-02), so reading it back as a base lets the tool's own past output decide its next output — §8 lesson 13, applied to arithmetic rather than to matching. An error would compound instead of correcting, and every run would confirm the previous one. The base therefore comes from `proposed_changes` in `WRITTEN` state joined to a **successful** `write_attempts` row. A proposal rejected, discarded, still pending, or whose write failed contributes nothing, because none of them moved the line.

    **NetSuite's value is a consistency check, and a disagreement is a full stop, not a reconciliation:**

    | | |
    |---|---|
    | Line matches our record | `ACCUMULATED` — propose base + slip |
    | Line differs from our record | `DISPUTED` — **nothing proposed**, both numbers and the citing change go to Paula |
    | No history, nothing received | `FIRST_SHIPMENT` — base zero |
    | No written history, goods already received | `PRE_EXISTING_RECEIPT` — **not a dispute**; slip and ordered are COMPARED with received, never added (2026-10-21): all agree → `NO_CHANGE`, kept off the reviewer's page; any disagreement → **nothing proposed**, flagged with the figures |
    | Seen before, never written, line has moved | `DISPUTED` — edited outside the tool |

    **Why the test suite proves this rather than merely exercising it.** Accumulating 128 + 100 = 228 is the same answer a NetSuite-based implementation gives, so that case cannot distinguish the two. The discriminating test is the disputed one: history says 128, the line reads 150. A base read from NetSuite returns 250 and looks entirely reasonable; a base read from our own record cannot, because the two sources disagree and **that disagreement is the signal**. Five tests, 49 checks, and the one that matters asserts `proposed_quantity IS NULL`.

    **THE DAY-ONE CASE IS ITS OWN BASIS, NOT A DISPUTE.** `PRE_EXISTING_RECEIPT` covers "no history, and the line already carries receipts from before this tool existed". Nothing contradicts anything there — there is simply nothing to add to — so it is not an alarm. **Rebuilt 2026-10-21 (Kiko): a PO split across deliveries is rare, so the tool never adds a slip on top of existing receipts and never suggests a combined total.** It compares instead: ordered = received = slip means nothing to do (`NO_CHANGE`; the review app keeps the line off the reviewer's page and lists it only on `/no-action`) — even when the extraction was medium/low confidence, because NetSuite's received count is an independent warehouse figure agreeing with it; that flag stays recorded and is shown on `/no-action`, and it is the ONLY flag that yields; any disagreement is `NEEDS_ATTENTION` with **nothing proposed** and the figures stated (*"already shows 52 received, from before this tool tracked it, but its ordered quantity is 44"*). The earlier "confirm the total once" prompt is gone — it invited exactly the combined total now ruled out — and with it the idea that the case retires itself: a line the tool never writes never gains history. The same comparison applies to a line SEEN before but never written; without that, a re-run of the same email (which records an observation) took the seen-before path and proposed the slip's figure outright onto a received line. `DISPUTED` is reserved for the two cases where our record and NetSuite genuinely **contradict**: we wrote one number and the line holds another, or the line moved since we last looked. Migration 0008 splits them.

    **Why they cannot share a label.** `PRE_EXISTING_RECEIPT` is guaranteed to arrive in a batch on first contact; `DISPUTED` must never be routine. One label for both means a predictable wave of expected rows wearing the word that is supposed to mean "someone changed something behind us" — and a reviewer who sees that word on hundreds of unremarkable lines learns within a week to skim it. The case she then skims past is the alarming one. **This is the same failure the extraction-confidence flag already demonstrated on this project** (§7): `needs_review` fired on 19 of 29 correctly matched lines, and a signal that fires on expected conditions carries no information however honest each individual firing is. It is worth recognising as a class — *a signal is worth exactly as much as the cases it does NOT fire on.*

    **The wave, measured rather than guessed — 426 open PO lines across 33 POs** (sandbox, 2026-09-16, `scripts/estimate_pre_existing_receipts.py`). That is a ceiling: a line is only judged once a slip actually touches it, so the real wave is the part of those 426 that ships in the coming weeks — and since 2026-10-21 only the lines whose figures disagree reach the reviewer at all. They do not retire: a disagreeing line is flagged each time a slip touches it until someone fixes it in NetSuite. **Re-run against production before cutover** — sandbox receipt state can diverge and nothing would say so (§8 lesson 16).

    **Getting that number right took three attempts, and the first two were plausible.** `transactionLine` in SuiteQL exposes `isclosed` but **no `isopen`**, so the obvious query filters `isclosed = 'F'` and returns **23,981** lines — **56x** the truth. It is the `isClosed` ≠ `not isOpen` trap from §6 item 10 resurfacing somewhere new: on a Fully Billed PO every line has `isClosed = F` *and* `isOpen = F`, so that filter counts every settled line ever received against. A second attempt sampled the 25 most recent POs and got **0**, which is true and useless — selecting recent POs selects for POs not yet received against, the same sampling trap as the duplicate-key survey (§8). A third narrowed to not-fully-received lines and got **41**, still short, because a line can be fully received and still open while its PO waits on billing. **0, 41, 426: where you draw the net IS the result.** The script narrows with SuiteQL and then confirms every candidate through the same `POLine.is_open` the matcher actually branches on, rather than trusting a proxy for it.

    **DO NOT BACKFILL `write_attempts` TO SUPPRESS THE WAVE.** It is the obvious optimisation and it must not be done. Writing "this tool wrote N" for a quantity this tool did not write is **fabricating an audit record** — and not a harmless one, because that fabricated number becomes the base every later accumulation on that line is computed from. One wrong invented base is wrong forever, compounding with each shipment, and indistinguishable afterwards from a real write. The wave is at most 426 flags, and fewer since agreeing lines need nothing; a bad backfill is a permanent, silent, unfalsifiable error in the arithmetic. Accept the flags.

    **Residual gap, named rather than hidden:** a line this tool has never seen, with nothing received, whose quantity was edited by hand, is indistinguishable from an untouched line. NetSuite carries no separate "originally ordered" figure to compare against — `quantity` is both the ordered value and the field this tool overwrites. Every line the tool has seen once is covered from then on.


31. **NEW 2026-10-19 — on a dropped database connection the review app keeps the data consistent but tells Paula the wrong thing, or nothing.** Both gaps are in what the user is told; neither leaves a bad row.

    `review_app.data.approve` does everything in ONE transaction: re-read the PO and check its fingerprint, then per line update `proposed_changes` and insert the `REVIEW_APPROVED` audit row. A drop anywhere before COMMIT rolls all of it back, so an approval can never exist without its audit row (`reject` is built the same way).

    - **(1) A drop shows a generic server error that does not say whether the approval was saved.** `review_app/app.py` catches only `ReviewRefused`; a dropped connection is any other exception, so it becomes FastAPI's generic error page. In the usual case nothing was saved and approving again works, but the page does not say so, and reloading the PO is the only way for Paula to find out.
    - **(2) A drop DURING the commit can report the opposite of what happened.** If the server committed but the client lost the connection before hearing so, the approval and its audit rows ARE saved while the browser shows an error. If Paula then clicks Approve again from the same page, the stored state no longer matches the page's fingerprint and she is told *"Something on this PO changed since you opened it, so nothing was saved"* -- when it was in fact saved, by her, a moment earlier. No double approval results (the fingerprint check refuses the second click), but the message is wrong.

    **No test kills a connection mid-ingest or mid-approve. This safety analysis is from reading the code, not from a test.** The same reading covered ingest: `ingest_shipment` commits in separate steps (attachment and message bookkeeping; per-sheet verdicts; then the shipment and every row under it in one transaction), and `extract_pending` marks the message extracted in a further transaction afterwards. A drop leaves either no shipment, so the next run re-ingests it, or a complete one, so the next run's duplicate check skips it -- never a partial shipment. A test that drops the connection at each of those points would turn this from a reading into a result.

32. **NEW 2026-11-11 -- the judgement this system turns on rests on one person's experience, and nothing written down.** The final-count exception (§4) decides when the tool may LOWER an order. That is the one quantity decision that can lose units permanently: a line written down to a partial shipment is closed by NetSuite once those units arrive, and no later slip can add the rest. The rule's only source is Paula's answers of 2026-11-09:
    - a slip well under the order is a partial shipment;
    - a line a few units short is the factory's final count.

    **She has no explicit test for it. She judges by experience, and it is not a documented rule.**
    - **What follows.** The thresholds in code (95% group coverage, and at most 3 units and 5% short for the line and for every other line of its group) are this project's translation of that judgement. They were calibrated on two staged emails, not validated against her decisions. Nobody else at Straight Down is recorded as able to make the call, and nobody can check the translation against a written source, because there is none.
    - **Where it would show.** Her absence would leave a system whose most consequential rule nobody can confirm or adjust. A vendor whose short lines mean something different (a planned split, say, of a few units) would be handled wrongly, and nothing would say so. The flag text puts the call back in front of the reviewer on every proposed reduction, but only a reviewer with her experience can answer it.
    - **What would reduce it:**
      1. Track what happened after each final-count proposal. Her approve or reject is already recorded per line, but whether more units arrived later is not. Joining the two (from a later slip on the same line, or a receipt above the written figure) turns her experience into data the thresholds can be checked against.
      2. Ask her to write down, even roughly, the cases where a short line is NOT final (vendors, product types, sizes of shortfall).
      3. Name a second person who can make the call when she is away.

    None of these is built or arranged. **Until one is, treat the thresholds as provisional.** That matters most at production cutover (§12), the first time a proposed reduction would be written to a real PO.

33. **NEW 2026-11-18 -- what a forwarded email changes, and what it does not.** Checked against the code on 2026-11-18.
    - **The envelope decides nothing.**
      - The sender (`from_address`) and the subject are stored on the `messages` row, and only the subject is shown, on the PO page.
      - Neither identifies the vendor, routes a document or picks a parser. The vendor name comes from the document, and the parser is chosen by the workbook's content (`document_parsers.looks_like_inprotex`).
      - The email body is never fetched (`graph_client.MESSAGE_FIELDS`), so anything a vendor writes only in the email text is invisible to the tool.
    - **`messages.forwarded_by` is a column nothing ever fills.** Its schema comment says it is "set when Paula forwards", but the poller never writes it and `extract_pending` never passes it, so it is NULL on every row. Do not read it as "this message was not forwarded". If the forwarder is ever needed, it has to be built.
    - **Processing order follows the FORWARD's received time, not the vendor's send time.**
      - The watermark runs on `receivedDateTime`, and `extract_pending` works the queue oldest-received first. `received_at` and `sent_at` are the forward's.
      - Nothing reads the vendor's original date, which sits in the body or the forwarded headers, and neither is fetched.
      - **So a batch forwarded out of order is processed out of order.** That can make the wrong slip count as a line's FIRST shipment.
      - **It decides whether the final-count exception applies (§4).** The exception is for a first shipment on a line the tool has never seen. The slip processed first gets it; a slip seen later is "seen before" and never does. It also decides which slip's figure is proposed first.
      - Forward a split shipment's slips in the order the vendor sent them. A batch already forwarded out of order needs a person to check which slip came first before approving.
    - **A forwarded email attached AS AN ATTACHMENT (.eml/.msg) is now an unprocessable message, recorded and shown** (2026-11-18, migration 0018).
      - Graph has no file bytes for an item attachment (or a cloud link), so the message's intake failed on every poll and held the watermark behind it forever.
      - Permanence is decided by the attachment's TYPE (`graph_client.NON_FILE_ATTACHMENT_TYPES`). A file attachment that arrives without bytes stays an ordinary, retried failure.
      - It is now recorded with its reason (`messages.unprocessable_reason`, `MESSAGE_UNPROCESSABLE` audit event). None of its attachments is stored.
      - It is never retried and never extracted, and it does not hold the watermark.
      - **It is shown on every review-app page until a person clears it** (§9).
      - If recording it fails, it falls back to an ordinary, retried `poll_error` that holds the watermark. It is never silently skipped.
    - **A normal forward is fine.** It re-attaches the files, so their bytes are unchanged and re-forwarding the same slip is still caught as a duplicate. Signature images the forwarder's mail adds arrive as extra attachments, and are excluded as unreadable.


## 7. Design constraints discovered by testing

These are not open questions — they are settled constraints that later phases must respect. Each was found by measurement, not design review.

**Row identity must be the canonical key, never a digest of the whole row.** Verbatim display text varies between runs *by design*: the extractor may render a colour `NEW INDIGO` on one run and `NEW  INDIGO` on the next, and the pipeline deliberately preserves what was printed rather than rewriting it. In one five-run comparison, 6 of 25 rows differed in displayed text while keys, quantities, counts and row order were identical. A row-digest idempotency check on `proposed_changes` would therefore see spurious changes on every re-parse. Key on the canonical form (`canonical.py`).

**The confidence NOTE carries real information even where the LEVEL does not. Surface the note; do not lean on the level.** First hard evidence on 2026-09-02, and it separates two things that had been treated as one.

On Tainan's `ACT` sheet the extractor returned `medium` on all 28 lines with this reason: *"Recap block at rows 46-49 is unlabelled for inseam; identified as INS 32 because its ACTUAL row matches the INS 32 carton rows exactly."* Every part of that was independently verified afterwards. The recap blocks really do lack an inseam label on `ACT` — `H45`/`H51` carry `INS 32`/`INS 34` on `REV` and are **absent** on `ACT` — so the difficulty was real, not imagined. The stated method was the correct method. And the answer was right: the carton rows reconcile to 324 and 110 exactly, matching recap blocks 1 and 2. **A true statement, correct reasoning, right answer, and an honest downgrade for a genuine ambiguity.**

Set that against the level, which flagged 19 of 29 correctly matched lines in the same corpus. The level is unselective and stays that way. But **a reviewer reading the note learns something specific and actionable; a reviewer reading "medium" learns nothing.** So as a Phase 3 review-UI requirement: **the note is a first-class field on the review row, not a tooltip on a badge**, and queue ordering must not be built on the level alone. *(AMENDED 2026-09-30: the review row now leads with a plain sentence saying what to check, generated from the reason; the note itself is behind the row's Details toggle — the reviewer needs to know what to check, not the parser's phrasing. The second half stands: nothing orders the queue by the level. See `PO-Update-Automation-Phase3-Requirements.md` §5.)* This is also the first datum for calibrating them separately — note quality and level quality are different measurements, and only the level is known to be uninformative.

**The confidence signal is INERT for triage, and now measurably so.** After change 7 resolved colour matching, the real corpus produces 29 matched lines of 33 — and **`needs_review` fires on 19 of those 29 correctly matched lines.** The flags are *honest*: the extractor really did infer the PO, style or colour from a block recap row or carry it forward from the row above, and it said so. They are simply **unselective**, and a reviewer learns within about a week that a flag firing on two thirds of correct work means nothing.

Those 19 are also the first calibration rows with a **target line attached**, which is what makes them usable: the tool's claim, the line it matched, and space for the human verdict. See the Phase 3 acceptance criterion in the build plan — without a verdict recorded on *every* line shown, including the accepted-unchanged ones, this corpus has no negatives and the flag can never be calibrated.

The original observation, kept because the shape of the problem has not changed: `needs_review` came back `True` on all four real documents — including the ones that were subsequently hand-verified as flawless. A flag that always fires carries zero information. Two things follow: Phase 3 must **not** build its review queue on `needs_review` as-is, and the signal is **uncalibrated rather than proven safe** — zero extraction errors were observed across 20/20 hand-verified line items, so the false-negative rate is unmeasured, not zero. Calibrating it needs a corpus with known-bad documents.

**A shipment is not 1:1 with a PO, and the fan-out is larger than assumed.** One Inprotex sheet interleaves **six** POs (1640, 1645, 1650, 1662, 1667, 1704); the Symmetry set spans two (1720, 1721). Consequences for Phase 2/3:
- the `shipments` / `proposed_changes` schema must model one email spanning many POs,
- ~~the Phase 3 **approval unit** must be defined deliberately — per PO, per shipment, or per line~~ **RESOLVED 2026-09-16: per PO.** Per line is 118 separate acts for one morning's mail; per shipment fires writes across six unrelated POs from one click. §6 item 30.
- ~~**write-back needs partial-failure semantics**: one approval can mean six PO writes, and the fifth can fail. What the audit log records, and what Paula sees, when three succeeded and one didn't~~ **RESOLVED 2026-09-16: successes stand, failures are flagged with the reason and retried individually. No rollback, no all-or-nothing.** Already expressible on the existing state machine; no transition added. §6 item 30.

**A fractional quantity in a shipped column is not a count — and a recap row that is a clean multiple of an order row is a plan wearing a count's clothes.** This is the part of the ACT/REV forensics (§6 item 20) that outlives the file. You cannot ship 17.28 pairs of trousers, so a fractional value in a size column is *derived*; and a tally of cartons does not come out as a constant multiple of the order, so a row that does is a target. Either signal identifies a plan on sight, with none of the cell-by-cell comparison it actually took to establish.

Both are implemented as **extraction NOTES, not gates** (`claude_extractor.derived_quantity_notes`). A derived quantity is not wrong — a vendor is entitled to plan an 8% overship — it is just not evidence of what shipped, and the distinction vanishes the moment the figure is rounded to an integer and put in a column headed `ACTUAL`. Nothing branches on the notes; they go to a reviewer.

**Making them selective was the whole job, and it took three measured passes** — worth recording, because the naive version of each is useless in a way that only shows up against real documents:

- Unrestricted, the fractional signal fired **47 times on one clean footwear document**. Every hit was a weight or CBM row. The rule's own wording carries the fix — *"in a shipped column"* — so both signals are confined to the size grid (`attachment_classifier.quantity_columns`).
- Confined but uncoupled, it still fired **24 times on Inprotex**, whose size grid legitimately carries a per-unit weight row per block. So a fractional row must now **round to** a neighbouring whole-number row — which is what made `REV`'s row 45 meaningful in the first place.
- The multiple check reported a weight row against a quantity row as **"x 0.00198"**, so the factor must be a plausible over/under-ship and the base row whole numbers. It also has to look **both directions**: `REV` puts its uplift row *above* the order row it derives from, so a forward-only scan never saw it.

Final behaviour across the whole corpus: **6 notes, all 6 on `REV`**, naming both the rounding coupling and the `x 1.08` factor; **zero** on `ACT`, Inprotex, Legendz and Footwear. Compare that with the `needs_review` flag above, which fires on everything and therefore says nothing — a note is only worth adding if it stays quiet on correct documents.

**A uniform overship is a document-level fact, and per-line review hides it.** Tainan's slip ships **865 against an ordered 800 — +8.125%, with every single size over** (the sheet states this itself at `ACT!R63`). While the sizes did not match, this was invisible: all 29 lines flagged on size, so the overship never surfaced. Now that they match it surfaces correctly as a `PENDING_REVIEW` quantity change per line, per ruling 6 — but that is 28 individually plausible small increases (`16 → 17`, `85 → 91`, `84 → 90`), each of which reads as an unremarkable rounding when seen alone. The pattern only exists in aggregate.

This is a Phase 3 review-screen requirement, not a diff-engine one: **the approval unit needs a document-level summary alongside the lines** — ordered versus shipped for the whole PO, and whether the variance is one-sided. A reviewer who sees "+8% on every size" asks the vendor a question; a reviewer clicking through 28 rows of `+1` approves them. Nothing in the pipeline should *gate* on this (a uniform overship can be entirely legitimate), but it must be *shown*. The five-vendor run script reports it explicitly for this reason.

**A cheap signal may rank; only an authoritative one may reject.** Two of the four defects found on 2026-09-02 were the same shape: a cheap proxy for a fact was allowed to make a *terminal* decision about that fact. A filename was allowed to exclude an attachment from ever being opened, and a file extension was allowed to decide which reader ran. Both proxies are usually right, which is why both survived review — and both were wrong on the first genuinely new vendor, in the direction that discards data silently. The rule that follows applies well beyond these two: rank on the cheap signal if it helps, but route rejection through the authoritative one — content for what a document is, magic bytes for what a file is. A proxy that can only reorder work is safe; a proxy that can end it is not.

**When the model already understands the document, the fix is permission plus a target — not a parser.** The two-axis size layout (§6 item 19) looked like the hardest parsing problem in the corpus and turned out not to be a parsing problem at all: the extractor had described the structure correctly, in its own words, in a warning nobody had acted on. What it lacked was permission to combine the two axes and knowledge of how this account spells the result. So the fix was three things — a prompt rule, the account's real vocabulary shown to the model, and a code-side membership check — and no new parsing logic whatsoever.

The generalisable part is the division of labour. **Reading an unfamiliar layout is a judgment call and belongs to the model; "the value I produced is a real value in this ERP" is a checkable fact and belongs to code.** Wherever the model is asked to produce a value from a controlled vocabulary, show it the vocabulary *and* validate membership afterwards. Showing it alone is not enough (nothing stops an invention), and validating alone is not enough (a model that has never seen `30-32` will invent `30/32` and every line will flag). Read the extractor's warnings before writing a parser: it flags what it could not do, and that list is a work queue.

**A hand-maintained vocabulary of someone else's data is a latent bug with a delay on it.** The size-header detector's hardcoded letter-size set was not wrong when written; it became wrong when Straight Down's footwear and bottoms lines made numeric sizes the majority of the account's 46 values. Nothing failed loudly — the sheets simply read as sizeless. The same trap exists anywhere the pipeline compares vendor text against "our" vocabulary, and the answer is the one now used for sizes: read the list from NetSuite, snapshot it for offline use, and provide a drift check (`python size_vocabulary.py --check`). Note that `matcher.SIZE_ALIASES` is a different thing and is legitimately hand-maintained: it maps *vendor spellings onto* NetSuite labels, so it is a translation table, not a copy of NetSuite's data.

### SuiteQL is unreliable in specific ways — prefer REST paging and per-row queries

Four separate instances, one habit. Each was found the hard way, and **every one of
them fails without raising an error** — which is why they belong together rather
than scattered as curiosities: the shared lesson is that a SuiteQL result looking
plausible is not evidence that it is complete or correct.

**1. `OFFSET` is SILENTLY IGNORED.** `FETCH FIRST` is honoured; `OFFSET` is not, so
`... ORDER BY id OFFSET 1000 ROWS FETCH FIRST 1000 ROWS ONLY` returns the **first**
page every time. A paging loop written that way never advances and never
terminates. Ours was still cheerfully fetching page one at **offset 505,000** when
a ten-minute timeout killed it. Nothing errored at any point.

**Page with the endpoint's own query parameters instead** —
`POST /query/v1/suiteql?limit=1000&offset=1000` — which pages correctly and returns
`totalResults` and `hasMore` to loop on. Keyset pagination
(`WHERE id > :last ORDER BY id FETCH FIRST 1000`) also works and is the safer habit
for a long-running job, since it cannot drift if rows are inserted mid-scan. Both
verified: 1,659 POs in two pages either way.

**2. `totalResults` is capped and wrong at small limits.** Verbatim, because it is
the clearest instance we have:

```
GET /purchaseOrder?limit=1  ->  totalResults=1000, hasMore=true
GET /purchaseOrder?limit=5  ->  totalResults=1659, hasMore=true
```

A caller trusting `totalResults` at `limit=1` concludes there are exactly 1,000 POs.
There are 1,659. **Follow `hasMore` to completion; never treat `totalResults` as a
count.**

**3. `GROUP BY` returns 500s.** `GROUP BY status` and
`GROUP BY (tranid, id, item) HAVING COUNT(*) > 1` returned **HTTP 500 with three
distinct error ids** across repeated attempts, while per-status `COUNT(*)` and a
narrower `GROUP BY t.tranid` succeeded instantly. The failure is about query shape,
not load or permissions. **Compute aggregates client-side from narrow reads.** One
thing that worked exactly as designed: the change-3 transient-retry handler retried
the 500s with backoff and then **reported** the failure rather than silently
returning an empty result set — demonstrated on a real fault rather than a
simulated one.

**4. `transactionLine.isclosed` is NOT the complement of `isOpen`.** The per-line
Closed checkbox is effectively unused in this account — nobody ticks it — so
`isclosed = 'F'` reports the lines of a **Fully Billed** PO as fully open. That
produced a stated count of **~1,024 "open POs"** which was simply wrong, and wrong
in the most dangerous direction: a plausible number, quoted with confidence, that
nobody would think to question. **Use PO status for the business meaning of "open",
and REST's per-line `isOpen` as the usable flag** — present on all 367 lines of the
25 most recent sandbox POs. `POLine` models both fields separately, with the trap
named on the field itself, because a line can be **neither** open nor closed.

**Also worth knowing:** a `LIKE 'PO%'` scan over the whole `transaction` table with
no `type` filter does not return in ten minutes. Filter by `type` first.

### Paging: the pipeline is clean today, and Phase 2 is where that changes

A silent-truncation audit (2026-08-31) checked every NetSuite read in the pipeline
against the two traps above.

| Call site | Shape | Verdict |
|---|---|---|
| `_lookup_via_record_query` | `?q=... &limit=5`, reads `items` | **Safe by design** — it wants exactly one match and raises on more than one, so ignoring `hasMore` is correct here |
| `get_purchase_order_record` | `expandSubResources=true` → `record["item"]["items"]` | **Now guarded** — see below |
| `_fetch_sublist_the_long_way` | `/purchaseOrder/{id}/item` collection | Same guard; fallback path, has never fired live |
| `verify_connection` | `?limit=1` | Diagnostic only, does not consume `items` |

**No SQL `OFFSET` appears anywhere in the pipeline** — the only uses were in
throwaway probe scripts.

**The structural finding, which is forward-looking rather than historical: no
pipeline code paginates a collection to completion, because none needs to yet.**
The single collection read is the one-PO lookup. Every bulk enumeration so far has
lived in a probe script that was deleted afterwards. **Phase 2's polling job is
where this first becomes real, and any enumeration it does MUST follow `hasMore` to
completion** — a mailbox listing, a "which POs are open" sweep, a backlog replay.
Getting that wrong processes a subset and reports success.

**The PO sublist is the one place a real PO could truncate, and it is now guarded.**
The sublist reports `totalResults` but **no `hasMore` and no `offset`**, so counting
is the only available signal. `_assert_sublist_complete` compares `len(items)`
against `totalResults` on every PO read and raises `SublistTruncated` on a
mismatch. Fatal rather than a warning, deliberately: a truncated read stages
proposals for the lines it saw and stays silent about the rest, Paula approves what
she is shown, and the missing lines never appear anywhere — no error, no flag, no
row. A partial PO looks complete, which is what makes it worse than a failed read.
Zero false positives on current data: the largest PO in the account is **380 lines**
(`PO0001497`) and **no PO has 1,000 or more**, so the guard raises on nothing today
and exists for the PO that eventually does.

### `recap_label` is in the EXTRACTION key and NOT in the NetSuite-side key

Two keys, deliberately asymmetric, and the asymmetry is the design rather than an oversight:

- **Extraction side** — `(PO, style, colour, size, recap_label)`. Used by `aggregate_lines`, stored as `proposed_changes.key_recap_label`, and enforced by `ux_proposed_changes_canonical_key`. Two recap rows for one size are two rows.
- **NetSuite side** — `(PO, style, colour, size)`, unchanged. `matcher._find_matching_lines` does **not** filter candidates by recap label, and `_sibling_key` deliberately drops it so sibling rows can see each other.

**Why they differ: the slip labels its rows and NetSuite does not.** A PO line carries no transport-mode field at all — 49 line fields, none of them mode, carrier, incoterm or freight, and `rate` and `leadTime` identical on both lines in all 73 duplicate groups (§6 item 24). On the extraction side the distinction is *read from the document*; on the NetSuite side there is nothing to read.

**This is not a reversal of §6 item 10** ("you cannot fix this by improving the key"). That finding was about the NetSuite side specifically and still holds: adding a column there would mean inventing a distinction the record does not make. Adding a label the vendor printed to the extraction-side key is reading the source. Opposite situations, opposite answers — and the mistake to avoid is applying either conclusion to the other side.

The consequence worth holding onto: **an assignment case exists precisely because the extraction key splits while the NetSuite key does not.** N rows meet N lines and neither key resolves which goes with which, which is why the outcome is `NEEDS_ASSIGNMENT` and a human — not a cleverer key.

### `ls -l` lies about Windows ACLs, so never audit file permissions from Git Bash

`C:\dev\po-agent-secrets\po-agent-graph.key` is locked to a single user — inheritance stripped, `icacls ... /inheritance:r /grant:r "$($env:USERNAME):(OI)(CI)F"`. From this project's Git Bash shell it reports as:

```
-rw-r--r-- 1 kiko.barroso 1049089 1704 Sep 9 11:17 po-agent-graph.key
```

**World-readable, apparently.** It is not. MSYS synthesises POSIX permission bits for a security model that has no POSIX bits in it, and when it cannot express a Windows ACL it emits a plausible default rather than an error. The private key was correctly protected the entire time the `044` group and other bits were being displayed.

This is not academic: **it produced a false finding in this very repo.** A permissions audit on 2026-09-09 reported the Graph key as world-readable and recommended tightening an ACL that was already correct, and it took the person who ran `icacls` to say so. The report was wrong in the *safe* direction, which is the more insidious case — a false alarm costs a cycle, but the same tool would equally happily render a genuinely open file as `-rw-r--r--` and hide a real problem.

**Check Windows permissions with a Windows tool:**

```powershell
icacls C:\dev\po-agent-secrets
```

Same class of mistake as §8 lessons 11 and 12 (a confirmation is only as good as the question it answered; do not gate a verdict on evidence you cannot read): the output *looked* like evidence, so nobody asked what produced it. The general rule — **when a tool translates between two models, its output describes the translation, not the thing.** MSYS on ACLs, `git status` on case-only renames, and `stat` on a network share are all the same shape.

### The layout renderer can double a space INSIDE a value, and that is not a bug to fix

`render_pdf_page_layout` places every word at a character column derived from its x-position, which is what preserves column alignment on a numeric table (see the size-column reasoning in its docstring). A consequence: when one logical cell holds two words, the x-gap between them maps to **two** character columns. The Symmetry packing list prints `NEW INDIGO` with a single space; the model is shown:

```
   1720       1      M650022     NEW  INDIGO            22
```

**The model resolves this one way per document, self-consistently, and both readings are defensible** — the doubled space is either part of the value or a layout artefact, and nothing in the rendered text settles it. Measured over 10 runs of the Symmetry pair: 9 returned `NEW INDIGO`, 1 returned `NEW  INDIGO`, and in that run **all six** of that colour's lines carried it while the other document in the same run carried none.

**`canonical()` absorbs it completely, so nothing downstream can distinguish the runs.** `extraction_schema.aggregate_lines` keys on `canonical(color)` and merges the two spellings into one line; `matcher._sibling_key` and `_find_matching_lines` canonicalise both operands; `proposed_changes.key_color` stores the canonical form with the verbatim text preserved beside it in `src_color_text`. Change 4 exists for exactly this class of input — its worked example is literally `NEW  INDIGO` against NetSuite's `NEW INDIGO`. The two runs produce byte-identical database rows and byte-identical NetSuite proposals.

**The renderer was deliberately NOT changed, and the reason is that the gap IS the signal.** Collapsing runs of spaces would require distinguishing an intra-cell gap from an inter-cell one, and the renderer does no column detection — it has no notion of where a cell starts or ends, only where words are. A blanket collapse would flatten the column structure this function exists to preserve, misfiring across every vendor to solve a problem one vendor has and the pipeline already handles. Same shape as the rule in §8 lesson 12 about proxies: fix the thing that actually decides identity, not the thing that happens to be easy to edit.

**What this cost, and where it surfaced:** only the *tests*, which keyed on raw strings — see §8 lesson 17. The pipeline was never affected.

### Cross-check disagreement only means something between documents describing the SAME shipment

Nothing enforces that precondition, and the live run of 2026-09-14 logged this against a shipment built from Symmetry's rollup:

```
cross-check against Invoice_Packing.xlsx        : DISAGREES on 102 key(s)
cross-check against Legendz PL0801- 26ctns.xlsx : DISAGREES on 33 key(s)
cross-check against SD Actual Packing ...pdf    : agrees exactly (25 keys)
```

**Every one of those statements is true and only the third is meaningful.** Inprotex's packing list and Legendz's are different vendors, different POs, different shipments — they were in the same email, which is the only thing they had in common. Of course they disagree on every key; they describe different goods. The comparison is arithmetically sound and semantically empty.

`_compare_line_sets` takes two line sets and reports key-by-key differences. It has no notion of whether the two documents are about the same consignment, and **the count scales with how UNRELATED they are** — 102 differing keys is not a big conflict, it is two documents with almost nothing in common. The signal is inverted from how it reads.

**Before treating a disagreement as a conflict, check the two documents share a PO.** A cross-check between documents covering the same PO and style set is real evidence — Symmetry's rollup and its carton detail agreeing exactly on 25 keys is precisely the corroboration the mechanism exists for, and it is worth having. Between unrelated documents it is noise wearing the costume of a finding, and a large number makes it look like an important one.

Not fixed here, deliberately: the shape that produced it — several vendors' documents in one email — was an artefact of a seeded test message, and Paula's real forwards each carry one vendor (§6 item 29). Constraining the comparison is worth doing when multi-shipment emails are designed for, not before. **Recorded now so nobody reads `DISAGREES on 102 key(s)` as a conflict in the meantime.**

### Migrations freeze their data as literals and import no application code

**The rule, now enforced by a test rather than by discipline:** a migration writes only literals spelled out in the migration itself. `schema.py` is the *runtime* declaration and the thing tests compare against; it is never a source a migration reads. Any edit to it that changes seeded data requires a paired migration carrying its own frozen literal.

**Migration 0001 violated this for three imports** — `CHANGE_STATES`, `CHANGE_STATE_TRANSITIONS` and `VIEWS` — and wrote whatever those held at the moment it ran. **FIXED 2026-09-09**: replaced with literals recovered from git history at 0001's own commit (`11b2817`) — 11 states, 28 transitions, both view definitions as they stood — generated programmatically and verified to round-trip against that commit exactly rather than transcribed.

**The drift that had already happened was self-correcting, and that was luck, not design.** By 2026-09-09 `schema.py` held 12 states and 32 transitions against 0001's historical 11 and 28. A database at 0003 converged on upgrade because 0004's inserts are conditional — but **0004 was written to make change 8 work, not to repair 0001**. Nothing had been designed to reconcile the two, and the next state-adding migration written without that conditional would have diverged silently.

**No reconciliation migration was added**, deliberately: there is nothing to reconcile (both paths reach 12/32 today), and a reconciler that read `schema.py` to learn the intended set would be the identical time-dependence bug at a higher revision number. If one is ever needed it carries a frozen literal like anything else.

**Two things worth knowing if you ever freeze a literal from history:**
- **Do not wrap long strings across adjacent literals.** The first generator did, and dropped a space at each join (`'may still be'` `'wanted on the line.'` → `bewanted`), which would have silently changed the seeded descriptions. The frozen block is deliberately unwrapped however long the lines run.
- **Check view coverage before freezing, or the freeze can create the divergence.** Freezing 0001 to historical DDL would leave a fresh build at head with a stale view *unless* a later migration recreates it from its own literal. Here both views are recreated by 0002, 0003 **and** 0004, and 0004's literals are whitespace-identical to `schema.py`'s current ones — so head produces today's views on every path. Verified rather than assumed, including that 0002's `VIEW_REVIEW_LINES_0001` downgrade literal matches the real historical DDL, so upgrade-to-0001 and downgrade-to-0001 agree.

`test_schema.test_migration_seed_matches_schema` migrates an empty database to head and compares every row and both view definitions against `schema.py`, **in both directions**; `test_migrations_import_no_application_code` parses each migration's AST and rejects any project import. The second is the one that stops the pattern returning.

One historical note kept because it explains why 0004 looks the way it does: while 0001 still imported live, a state-adding migration could not simply `INSERT` — that succeeded on a fresh build (where 0001 had already seeded the new state) and raised `IntegrityError` on a database upgraded from an older revision. 0004 therefore uses `INSERT ... SELECT ... WHERE NOT EXISTS`, which is now belt-and-braces rather than load-bearing. Found by running the migration, not by reading it: the failure appears only on one of the two paths.

### Migrations: autogenerate cannot see views, and SQLite will not alter under one

This will recur on every future migration, so it is worth knowing before writing
one rather than after.

**Alembic's autogenerate does not track views** — they are not in the metadata — so
any view change has to be hand-written into the migration.

**And on SQLite, EVERY view over a table must be dropped BEFORE a batch `ALTER`,
not just the view being changed.** Batch mode rebuilds the table (create tmp, copy,
drop original, rename), and dropping a table that any view references fails
outright: `error in view v_calibration: no such table: main.proposed_changes`. In
migration 0002, `v_calibration` had to come down and go back unchanged purely
because `proposed_changes` was being altered underneath it. Cost two failed
round-trips to find, because the first failure names the *view*, which is not the
thing being changed.

Two habits that follow: drop every dependent view first and recreate them after,
and spell the previous definition out **in the migration** for the downgrade rather
than importing the live one from `schema.py` — importing it would silently
reinstate the new shape and make the downgrade a no-op.

**Two values for one thing, deliberately: `PROMPT_VERSION` and `prompt_fingerprint()`.**
The version is a human-readable string (`2026-08-31.1`) stored on
`shipments.extractor_prompt_version`, because a calibration query sliced by prompt
revision has to be legible to whoever reads it. The fingerprint is a 16-character
hash of all four prompt texts, pinned by a test — so editing a prompt without
bumping the version fails loudly, with both values shown.

The hash is **not** used as the stored value: an opaque string in a database column
tells a reader nothing. That is the same separation already in force between
verbatim vendor text and canonical keys — display and identity are different jobs,
and collapsing them loses whichever one you did not choose.

**`ns_line_is_open` and `ns_item_internal_id` describe the MATCHED line**, so when
change 5 selects no target they stay NULL and the per-line open state is on
`candidate_lines` instead. The review screen therefore reads open state from two
places depending on outcome: the row when a line was chosen, the candidate payload
when none was. Deliberate rather than denormalised — a copy on the row would be a
second source of truth for something change 5 explicitly refused to decide — but
whoever builds that screen needs to know it up front.

**Not yet exercised against a real document:** the merge-note path (`color printed as 'X' and 'Y' in the source`) is covered by unit tests, but in every live run so far each individual run rendered a value consistently — the variation was *between* runs. So that code path has never fired on real input.

### Testing policy: which engine a change is tested on (Kiko, 2026-11-09)

Decided, not proposed. Apply it by category, as written, rather than deciding case by case.

**1. Every change: the full suite on SQLite.** `.venv\Scripts\python -m pytest -q`. This is the default, and for pure Python logic it is the whole requirement.

**2. SQL Server only for the categories below, and then only the affected test modules, not the full suite.** For example, `.venv\Scripts\python -m pytest -q --mssql test_schema.py test_ingest.py`. Connection setup is in CLAUDE.md, "Dual-dialect runs".

A change **requires** a SQL Server run if its diff does any of the following:

| # | Category | What counts | Run on SQL Server |
|---|---|---|---|
| A | **Schema** | Any table, column, type, length, nullability, default, constraint, index or view definition in `schema.py` | `test_schema.py`, plus the test module of every database module that reads or writes the changed table (see map below) |
| B | **Migration** | Any file under `migrations/` (`versions/` or `env.py`) | `test_schema.py` (its round trip covers upgrade AND downgrade), plus as in A |
| C | **Raw SQL** | `text()`, `exec_driver_sql`, a SQL string, DDL, or a view body | The test module for that source module |
| D | **Dialect-sensitive SQLAlchemy** | In a database module (map below), any line that builds or executes a statement: a `select` / `insert` / `update` / `delete` or its `where`, `join`, `order_by`, `group_by`, `values` or `returning`. This specifically includes Boolean comparisons, `func.*`, `cast`, `limit` / `offset` / `first()`, `distinct`, string comparison or `like`, NULL ordering, Numeric/Decimal and date/time values, and transactions or locking | The test module for that source module |
| E | **Connection or harness** | `dialect_target.py`, the database parts of `conftest.py`, engine or connection creation (`schema.connect`) | All seven database-backed modules: `test_config.py`, `test_schema.py`, `test_ingest.py`, `test_poller.py`, `test_write_path.py`, `test_review_app.py`, `test_write_worker.py` |

**Database modules and their test modules:**

| Source module | Test module |
|---|---|
| `schema.py`, `migrations/` | `test_schema.py` |
| `ingest.py` | `test_ingest.py` |
| `poller.py`, `extract_pending.py` | `test_poller.py` |
| `write_path.py` | `test_write_path.py` |
| `write_requests.py`, `write_worker.py` | `test_write_worker.py` (and `test_review_app.py`, which reads the same rules) |
| `review_app/data.py` | `test_review_app.py` |
| `dialect_target.py` | `test_config.py` |

**Does NOT require SQL Server:**
- Pure Python logic in any module, including the database modules when the edited lines only work on rows already fetched (wording, arithmetic, branching).
- Everything outside the database modules: `matcher.py`, the parsers and extractor, the classifier, `carton_backing.py`, `canonical.py`, `size_vocabulary.py`, `netsuite_client.py`, `graph_client.py`, `review_app` templates, `wording.py` and routes.
- Test-fixture data.
- Documentation.

**The tie-break, so it never needs a judgement call:** does the diff touch a line in a database module that builds, renders or executes SQL? If yes, it requires SQL Server; if no, it does not.

**3. The full SQL Server suite once, before a branch is merged, and not during development.** `.venv\Scripts\python -m pytest -q --mssql`. It takes about 30 minutes on the Basic-tier test database (§8 lesson 33).

**A run with re-runs is not a clean run** (CLAUDE.md gotchas). Re-run each test the harness lists on its own under `--mssql`. A clean pass there is accepted as a dropped link. A failure there is a real failure.

**Why.** The full suite on SQL Server costs about 30 minutes and drops connections on this tier, while SQLite takes about 40 seconds. Most changes are Python logic, where the engine cannot matter. The categories above are where it has mattered:
- four filtered unique indexes compiled to FULL indexes (§8 lesson 22);
- downgrade-only DDL failures (CLAUDE.md, definition of done item 5);
- `.is_(True)` rendering `IS 1`;
- tests that never reached the server (§8 lesson 33).

**Applies from 2026-11-09.** The never-below-ordered change (§4) was the first change under it. It is pure Python: `matcher.py`, `wording.py`, a branch on fetched rows in `review_app/data.py`, and test fixtures. So it needed SQLite only; its in-progress full SQL Server run was stopped, and the full run was owed before the branch merged. **Discharged 2026-11-11:** the full `--mssql` suite ran on `phase4-write-path` at `3e99aac`, before the merge into `main`, and was clean (231 passed, 6 skipped, 0 connection retries, 0 tests re-run). The branch was merged on that result. The run's figures are logged under §8 lesson 33, "Full `--mssql` runs".

## 8. Lessons learned — debugging and validating against NetSuite

Written up because the permission investigation cost far more cycles than it should have. Items 5 and 6 are about *analysis* rather than permissions, and were added after two conclusions turned out to be artifacts of how the data was chosen.

### 1. A permission can read as "tested and eliminated" while never having been applied

In NetSuite's role permissions editor, **selecting a permission and a level does nothing until you click `Add` to push the row into the sublist, and then `Save`.** A selection left sitting in the dropdown looks correct on screen and is silently discarded.

**`SuiteAnalytics Workbook` sat at `None` through five probe cycles that all believed it was on.** Every probe returned a byte-identical error, which was reported as "this permission is not the cause" — and was wrong, because the permission had never been applied. That produced a **false elimination** and sent the investigation after `Find Transaction`, `Perform Search`, and the `Web Services Only Role` checkbox.

Second-order damage worth noting: **those earlier eliminations are themselves not sound.** `Web Services Only Role` was verified in the UI, so that one holds. `Find Transaction` and `Perform Search` were not — they may have been silently discarded the same way. Once one save is found to have failed silently, every earlier elimination in that run becomes suspect.

**First move for any future NetSuite permission problem:**

> **Setup > Users/Roles > Show Role Differences** — Base Role = `Administrator`, Compare To = the target role, check **Only Show Differences**, export CSV.

It shows **actual** state, not intended state, and it found in about 30 seconds what five probe cycles missed. Requires `Bulk Manage Roles` on the admin's own role. Run it *before* probing, and again after any change you are about to draw a conclusion from. The REST API cannot substitute: a role cannot read its own permission list.

### 2. Batch candidates when searching; isolate only when confirming

Probing upward one permission at a time from a broken state is O(N) in save-and-verify cycles, and most cycles return zero information. Add several plausible candidates at once to establish *whether* the problem is permissions at all, then bisect to find *which*. That is exactly how the real cause was finally pinned: a batch, then removals proving the others irrelevant.

### 3. Tripwire: two consecutive changes producing byte-identical errors

Identical output across a supposedly-changed system is evidence **the change did not land**, not evidence about the system. That signal appeared repeatedly here and was read as information about NetSuite when it was information about the save workflow. Stop probing and change method.

### 4. Assert on intent, not on incidental behaviour

Three tests in this codebase asserted incidental behaviour and had to be rewritten when *correct* changes landed:

- an **index-based lookup** (`result.lines[2]`) that passed only because row ordering happened to cooperate — deterministic sorting moved the index and exposed that it was never testing what it appeared to test;
- a **`BLACK` / `black` separation** asserting the two must not merge, which protected nothing: the matcher already compared colour case-insensitively, so keeping them apart only ever produced two proposed changes for one NetSuite line.

Neither was a regression; both were tests encoding accidents. Assert on **identity and intent** — "the row with an empty PO number", "the write contains only quantity" — not on position or incidental state. A test that breaks when a correct change lands is a cost, not a safety net.

### 5. Choose the denominator that matches the decision

The first duplicate-key analysis sampled POs by **surplus line count** — the worst offenders — which felt like going where the signal was. It was not. Selecting for the most surplus lines selects for POs that accumulated the most amendments, which selects for the **longest-lived**, which selects for **closed**. The resulting headline — "93% of duplicate groups have no open line" — was therefore close to **tautological**, and the entire practical conclusion rested on the single live PO that happened to fall into the sample.

Re-running against **currently-open POs** — the population a packing slip can actually act on — inverted the picture: 24 of 25 groups had exactly one open line, and **every** live group had at least one. Same data, opposite operational reading.

The lesson is not "sample randomly". It is: **the denominator has to be the population the decision applies to.** The decision here was "what should the matcher do when it meets one of these", so the denominator is POs the matcher can still meet.

### 6. One validation target cannot prove a general case, however thoroughly it passes

The whole parsing/matching phase was validated against **PO 8489541 (PO0001662)**. That PO has **41 lines, 41 distinct keys, one delivery date, and every override flag `False`.** It is a clean single-delivery PO — which means it **could not have surfaced the duplicate-key problem** no matter how carefully it was tested. The 77/77 and 20/20 results against it were real, and they said nothing whatsoever about the general case.

Worth being precise about the failure: it was not insufficient rigour, it was **rigour aimed at one specimen**. A structural property of the corpus (does any PO have duplicate keys? do dates vary within a PO?) has to be checked **across** the population — one cheap aggregate query would have found this at the start of the phase rather than at the end of it. Before trusting a validation corpus again, ask what shapes it **structurally cannot contain**.

### 7. A change that requires mass-rewriting correct assertions is probably wrong

A guard was proposed for change 6: compare each slip line's quantity against the
matched PO line's outstanding quantity (`quantity - quantity_received`), and refuse
to propose anything — quantity or date — unless they were equal. The reasoning was
sound in isolation: a NetSuite line holds one quantity and one date, so a line
whose quantity arrives in two batches cannot be represented, and writing a date on
it over-promises stock to RepSpark.

Running it against the suite before committing produced **22 failed checks across
7 test functions, 5 of them crashing mid-run** — and **not one was a real
regression.** Every fixture in the suite used a slip quantity that differed from
the line's ordered quantity, because that difference was the thing being tested.
The guard turned all of them into flags.

That number was the finding. Twenty-two assertions of correct behaviour cannot all
be wrong at once, so the change was. Two errors surfaced by looking at *why* each
one failed, neither visible from the rule itself:

- **It contradicted a settled ruling.** Over-shipment flags under the guard, while
  Paula's ruling 6 (*"there are always extra units that we accept"*) says it is
  normal and must not be flagged. Some of those failing tests asserted that ruling
  by name.
- **It removed the tool's main job, arithmetically.** With `quantity_received = 0`,
  outstanding equals ordered, so "slip equals outstanding" means "nothing to update
  but the date". The tool could only ever have proposed a quantity change on a line
  that already had receipts against it. `demo_matcher.py`, built on the real PO 1662
  case, went from 2 proposals to 0.

And the premise did not hold either: the guard existed to stop a date being written
before Paula saw the slip, but nothing is written without her approval, so there was
no race to prevent. She knows a line split is coming because she arranges the air
shipment herself.

**The habit worth keeping:** when a change makes many tests fail, read the failures
before fixing them. If they were all testing correct behaviour, the blast radius is
telling you about the change, not about the tests. The temptation is to see 22 red
lines as 22 chores. Here it was one piece of evidence, and rewriting the fixtures
would have destroyed it — the tests would have gone green around a rule that had
quietly disabled the feature. What shipped instead was the same numbers with no
gate: `line_balance` on every change, so the review screen shows "ordered 300,
received 0, this slip 128" and the human who can judge it does.

**Revisited 2026-11-09 (Kiko), and narrowed rather than reversed.** The PO 1657 rehearsal showed what "propose the slip's figure" costs on a split order. The line is written down to the first batch, NetSuite closes it once those units arrive, and the remainder can never be added (§4). The rule now in `matcher._accumulated_quantity` is **never below what is ordered**. It is not the gate above. It blocks reductions only, so over-shipment (ruling 6) and an exact match are untouched. And it reads "a short-ship and a partial delivery look the same" as a reason to refuse to decide, as the tool already does between two matching PO lines. The lesson still applied to that change: 24 tests failed, and each was read before any was changed. Three asserted the old rule by name and were rewritten to assert the new one (`test_line_balance_context`, `test_first_shipment_proposes_the_slip`, `test_mock_mode_unchanged`). The other 21 used PO 1662's 12→9 / 71→50, or a similar reduction, as "a change" whose direction was incidental. Their ordered figures were moved below the slip, so each still tests its own concern. Fifteen of those were the review app's, and one shared fixture fixed all fifteen. What showed the feature was not quietly disabled this time was the real corpus. All 51 changed proposals across `rerun10*.db` are increases, and none is a reduction. The cost is named, not hidden: `demo_matcher.py`'s own example, a genuine final short-ship, now flags instead of proposing. **Narrowed again 2026-11-11** (§4, the factory's final count). A reduction is proposed when the slip covers the line's whole style/colour group, the line is short by at most 3 units and 5%, and no other line of the group is short by more, which follows Paula's answers of 2026-11-09. It is still not the cancelled gate: it never blocks a proposal, it only lets through a reduction the floor had refused.

### 8. Validate a configured rule against the whole population, not the setting

The tranId transformation was blocked for weeks on reading three checkboxes in
Setup > Company > Auto-Generated Numbers: Prefix, Minimum Digits, **Allow
Override**, and **Use Subsidiary / Use Location**. Two of those were never captured.

Querying the data settled it in one pass and settled it better: **1,659 of 1,659 PO
tranIds match `^PO\d{7}$`** — one distinct shape, spanning 2021-06-16 to 2026-07-31
and every status, zero non-conforming, zero duplicate numbers, and `"PO" + zfill(7)`
reproduces every one exactly. The 112 gaps in the sequence are ordinary deletions,
not a second format.

**A checkbox says what is permitted; the data says what happened.** The second is
what the code has to handle. And the data answered a question the checkboxes could
not: even if Allow Override *is* enabled, nobody has used it in five years — which
is a stronger statement than "the setting is off", and it came free.

The habit: when a rule comes from configuration, spend the one query to check it
against the whole real population before building on it. It converts a config
reading into a measured fact, it is usually cheap, and it occasionally tells you the
configuration is lying. Keep the pattern check in the code regardless — `TRANID_PATTERN`
stays, because 100% conformance today is not a guarantee about tomorrow, and
re-running the survey against production is a Phase 4 item precisely because
sandbox conformance is not production conformance.

### 9. A new vendor is the only real test of a generalisation

Three vendors were validated, hand-checked, and passing — 8/8 on attachment triage,
77/77 on Inprotex, 100% tranId conformance across 1,659 POs. Then two new vendors
arrived and produced **four** defects before the matcher was reached at all: a
filename that excluded a file unopened, a size detector blind to numbers, a file
format that would not open, and a database key that was not canonical.

None of these was subtle in hindsight, and none was findable from the first three
vendors, because all three happened to be apparel-only, letter-sized, `.xlsx`/PDF,
and single-rendering. The passing tests were not wrong; they were **describing a
narrower population than the one being claimed** — which is the same point as
lesson 6 above, arriving with a bill attached.

Two working consequences:

- **Run a new vendor end to end before writing any code for it.** The diagnostic
  pass on these two files (classify → extract → check sizes against NetSuite →
  hand-verify five lines per document) cost one session and found all four defects
  in one go, including the two that had nothing to do with the vendor's layout.
- **Expect the defects to be upstream of the interesting part.** The layout
  question everyone anticipated (Tainan's two-axis waist/inseam grid) is still
  open and correctly scoped separately. The four things that actually blocked
  these vendors were all in triage, file reading, and key derivation — the parts
  already considered settled.

### 10. A runtime-authoritative table seeded from live code makes behaviour depend on WHEN a database was built

Migration 0001 seeded `change_states` and `change_state_transitions` by importing `schema.py` at migration time. `schema.assert_transition` then reads `change_state_transitions` **at runtime** to decide whether a state change is legal. Put those two together and **a database's behaviour is a function of the date it was migrated, not of its revision** — two databases both reporting `0004` could disagree about what the state machine permits.

**The symptom is that there is no symptom.** `alembic current` reports the same revision on both. `alembic check` compares the metadata to the *table shapes* and is silent about row contents. Nothing in the schema, the migration history, or any drift check distinguishes a correct database from a stale one. The divergence surfaces only as a transition being refused on one machine and allowed on another, arbitrarily far from the cause.

Three properties make a bug this shape, and it is worth recognising the combination rather than the instance:

1. **data written by a migration** (so it is fixed at build time),
2. **sourced from code that keeps changing** (so what gets fixed varies),
3. **read at runtime to make a decision** (so the variation changes behaviour).

Drop any one and it is merely untidy. A migration that imports a *column list* is caught by `alembic check`. A seeded table nobody reads at runtime is dead weight. This had all three.

**The fix is the test, not the freeze.** Freezing 0001's literals stops the drift already in flight; what stops the next one is `test_migration_seed_matches_schema`, which migrates an empty database to head and compares every row against `schema.py` **in both directions** — the reverse direction being the one that catches a *deletion*, which is the case that makes two databases genuinely disagree. Plus `test_migrations_import_no_application_code`, which rejects the pattern at the source rather than detecting its consequences later.

**Generalisation for the Azure move:** anything a migration writes and the application later reads must be a literal in the migration. Seed rows, enum tables, default configuration, lookup values. If it is worth writing once at build time, it is worth pinning to that build.

### 11. A confirmation is only as good as the question it answered

**Three instances now, and in all three the report was honest and the state was wrong.** That is what makes this worth a lesson rather than a grumble: nobody was careless or misleading. Each confirmation answered exactly the question it was asked, and the question was narrower than what the reader took from it.

- **"Is this the right thumbprint?"** IT confirmed on 2026-09-09 that `E05CF5DB…F016` was the certificate for this application, and it was. Hours later the auth probe got `AADSTS700027` — *the key was not found* — because the certificate **was not yet on the registration**. The confirmation established that a string matched. It could not establish that an upload had happened, because that was never the question. (`GRAPH-SETUP.md`, *Certificates on the registration*, carries the timeline.)
- **`SuiteAnalytics Workbook`.** The permission read as set in the role editor across five probe cycles. It had never been *committed* to the role. Every cycle honestly reported what the screen showed; the screen showed intent, not saved state. (Lesson 1.)
- **The footwear totals.** "By Sea 2,040 / By UPS 140 / Ordered 2,180" travelled through briefs into a change specification, read as verified because it had been stated confidently and repeatedly. The workbook says 1,440 / 60 / an unlabelled 600 (§6 item 25).

**Ask for an observation, not an assurance.** "Read X and tell me what it says" rather than "is X correct?" — the first has a wrong answer that shows up, the second returns the answerer's belief. And prefer a probe to either: **`scripts/probe_graph_auth.py` found the missing certificate on its first run**, which is the whole argument for building it standalone *ahead* of the pipeline instead of discovering the same fault inside one. Inside the polling job it would have been one candidate cause among several; standalone it was the only thing that could have failed.

Corollary from the footwear case: **when the code and the spec disagree, check the source before assuming the code is wrong.** The implementation had reproduced the document faithfully; the specification had not.

### 11a. And re-derive, rather than re-quote

The mechanic behind all three: a figure or an elimination repeated from an earlier report **inherits that report's confidence without inheriting any of its evidence**. So when one matters, re-derive it from the source — and say in the report which of the two you did. The tells are cheap to watch for: a figure nobody can point at a cell for, a difference that is suspiciously round, an elimination whose only evidence is another elimination, a confirmation whose subject is a string rather than a state.

### 12. Do not gate a verdict on evidence you cannot read

The auth probe's step (b) checked the token's `roles` claim for `Mail.Read`. **Microsoft Graph access tokens are opaque to the client** — they carry a `nonce` in the JWT header marking Graph's protected format, and the payload a client can decode holds 29 claims with no `roles` and no `scp` at all. The claim is absent **by design**, on a healthy system, always.

So the probe reported a **fully working credential chain as `NOT CLEAN`**: token minted, target mailbox read, second mailbox correctly refused — and a red verdict, because one input to it could never be true.

**A check that cannot pass when the system is healthy is worse than no check.** It gets ignored, which is the best case. Then it gets *trusted* on the day it happens to matter, and by then nobody remembers it was always red. A missing check leaves a known gap; a permanently failing one manufactures a false gap and hides the real state behind it.

**The behaviour was already proving what the proxy was asking.** Step (c)'s `200` establishes that `Mail.Read` was both granted *and* admin-consented, because an unconsented application permission returns `403` on the call itself. The claim inspection added nothing even in principle — it was a worse instrument aimed at a question already answered one step later.

The general form: **prefer a check that exercises the behaviour over one that inspects a proxy for it.** Read the mailbox rather than reading the token that authorises reading the mailbox; write the row and read it back rather than asserting the column exists. A proxy can be unreadable, stale, or renamed by a vendor without notice — and when it disagrees with the behaviour, the behaviour is what is true.

Related: this is the same shape as §7's note that `ls -l` lies about Windows ACLs. In both cases the instrument sat one translation away from the thing being measured, and its output described the translation.

### 13. A signal the tool itself writes is an echo, not evidence

The sharpest trap found so far, and it is invisible unless you ask where a field's value comes from. When the tool needed to pair two shipment rows with two PO lines (§6 item 23), `custcol_override_expected_receipt` and `custcol_sd_updatedreceiptdate` differed within 31 of 73 duplicate groups — the second-best correlation of any field, and semantically plausible: an already-updated line looks like the settled one.

**But this tool writes both fields.** Pairing on them would mean the tool's own past writes decided its future pairings, and the correlation would *strengthen with every run* regardless of whether the first pairing was ever right. A validation set drawn from live data would confirm it beautifully. That is the failure mode: a self-fulfilling discriminator looks better the longer it runs.

The check is one question, and it generalises to anything learned from live data: **would this field have this value if the tool had never run?** If not, it is not evidence about the world; it is a record of what the tool already did. Fields this tool writes — those in `WRITABLE_LINE_FIELDS`, `quantity` alone since 2026-11-02 — are permanently disqualified as matching or pairing inputs, and the docstring says so at the point of temptation rather than here.

Corollary worth keeping: **the most convincing-looking candidate deserves the most suspicion**, because plausibility is exactly what stops anyone checking provenance.

### 14. Describe removed sensitive data by CATEGORY, never by value

**The hygiene commit is the likeliest place for the data to survive, because you are writing about exactly what you took out.** This is not a hypothetical: the 2026-09-02 commit that moved four third-party files out of the working tree **transcribed all four categories verbatim** into its own commit message *and* into the RUNBOOK entry recording the move — a retailer's name, a MID code, a bank account number and a SWIFT code. The tree was clean and the permanent record was not. Caught only because a later audit grepped the unpushed commits rather than trusting the earlier "moved it out" report; fixed by rewriting all seven unpushed commits before anything was pushed.

The rule, and it costs nothing: write **"a US retailer as consignee"**, **"a MID code"**, **"the freight agent's bank, account number and SWIFT"**. Every operational point survives — which file, which category, which party role, why it matters — and no identifier does. The entry exists to establish a *pattern*; the digits were never the point.

Two corollaries, both learned the same day:

- **Grep the messages, not just the trees.** `git log --name-only` says nothing about content, and a commit message is as permanent as a blob and is not covered by `.gitignore`, a file move, or a cell-level scan of the working tree. The audit that found this ran `git log origin/main..HEAD --format=%B | grep -i` over every unpushed commit.
- **A scan for third-party data must cover PARTY NAMES as well as ACCOUNT IDENTIFIERS.** The same audit initially reported the fixtures clean because its needles were numbers, SWIFT codes and MID codes. A second pass for company names found the freight forwarder's name sitting in a `Shipped Per` header cell on all three footwear packing sheets — `B22`, well outside the bank block anyone would think to check. An invoice hides its identifiers in an obvious place and its names in ordinary fields.

The unpushed window is the whole of the cheap-fix opportunity, so **audit before pushing, not after**. Rewriting seven local commits took minutes; the same content on a shared remote is a coordination problem plus a disclosure question.

### 15. Provenance stays true; a prediction goes stale

A sweep for outdated cross-references found ~35 mentions of "Phase N" across the tracked Python. **Five needed changing. The other ~30 were correct and had to be left alone.** The distinction is not how old the line is or how confident it sounds — it is what kind of claim it makes:

- **Provenance** — *which phase built this, and why it exists.* `"Persist a parsed shipment into the database (Phase 2, item 4)"`; `"There is no Graph client yet (Phase 2 item 2)"`; `"For Phase 1 this is the specific finding we're hunting"`. These stay true as the project moves, because they describe a fact about the past that later work does not alter. They are also the useful ones: they tell a reader *why* a thing is shaped as it is.
- **Prediction** — *what happens next.* `"Next: Prompt 2 in Claude-Code-Kickoff-Prompts.md (the parsing layer)"` — printed on every pass of the write-back test, pointing at a parsing layer built a month earlier. `"Resolve with your NetSuite admin before Phase 2; do not widen the role unilaterally"` — advice for a problem solved in August, which would send a reader to re-derive a known answer. `"has not been run against a single real vendor document"` — false since the day it was written into a green run.

**A prediction has an expiry date it does not carry.** Nothing in the line says when it stops being true, and nothing fails when it does — the write-back test kept passing while printing a stale next step, and the parsing suite printed its false warning on a green run for weeks.

**This is what makes the sweep possible without being mechanical.** A blanket find-and-replace on "Phase" would have touched all 35 and damaged the 30 that were right; reading all 35 closely is affordable exactly once. The grammatical tell does the filtering: *past tense about why this exists* → keep; *imperative or future tense about what to do next* → check it, and delete it if the thing it points at has happened. A line that names a phase as the **reason for a decision** is documentation. A line that names a phase as a **destination** is a to-do that nobody scheduled.

Corollary, and the reason this is a lesson rather than a tidy-up: **the stale ones concentrate in output**, not in comments. Banners, closing lines, and "next step" hints are written once at the end of a task, when the next step is vividly in mind and least likely to stay true. Comments explaining a design decision get re-read whenever the code is touched; a print statement at the bottom of a passing test is read by nobody who is in a position to notice it is wrong. Same shape as §8 lesson 12 — a check that cannot pass on a healthy system — and the two were found in the same sweep.

### 16. Ask of every sandbox-derived fact: if production disagreed, would anything say so?

Three facts in this pipeline were learned from sandbox, baked into matching, and are re-checked nowhere at runtime:

| Fact | Learned from | Where it decides something |
|---|---|---|
| tranId is `'PO' + zfill(7)` | 1,659 sandbox POs, 100% conforming | every PO-number-to-internal-id lookup |
| Colour resolves via `custitem_psgss_product_color_desc` | 2,390 of 2,393 sandbox items populated | every colour match |
| The size vocabulary | `netsuite_size_list.json`, 46 sandbox values, one day in September | what counts as a size header at all, and whether a composed `30-32` is accepted |

**All three fail the same way, and it is the worst available way: silently, as a non-match rather than an error.** That is not a coincidence — it follows from where they sit. Each is an input to *matching*, and matching's failure mode is producing **fewer rows**, never raising. A size absent from the vocabulary is indistinguishable from a cell that was never a size. A colour that does not resolve looks exactly like a line the vendor did not ship. Nothing in the output says "I could not read this"; the tool simply proposes less and reports success.

**The test is one question: *if production disagreed with this, would anything say so?*** If the answer is no, the fact belongs on the Phase 4 re-verification list. It is deliberately not "is this fact likely to be wrong" — likelihood is exactly what nobody can assess about an account they have not read, and the colour list has already been shown to differ between the two accounts in **both** directions.

**Recognising the fourth is the point of naming the shape.** Three separate warnings read as three pieces of trivia; one named shape is something a reader can apply to a fact discovered next month. The pipeline learns something new about this account's data every time a vendor arrives, and each new thing learned from sandbox joins this list by default until someone checks it against production.

Related: this is the same failure geometry as §8 lesson 12, approached from the other end. There, a check was red on a healthy system and so got ignored. Here, the system is green while silently doing less work. **Both are cases where the absence of an error was read as evidence, and in neither case was it.**

### 17. A test that compares raw strings where production compares canonical forms is testing a different system

It is not a stricter test or a looser one. **It is an assertion about a system that merely shares code with the one shipping**, and it will disagree with reality in both directions: failing on differences the pipeline erases, and — the half nobody notices — passing on differences it would not.

**How it presented.** `test_live_symmetry` asserted `detail == rollup` on a dict keyed by raw `(po, style, colour, size)`. It failed about once in ten runs, reporting **twelve quantity disagreements**. Every quantity was identical. Both documents totalled 1,669 in all ten runs, 25 keys each. The entire difference was `NEW INDIGO` versus `NEW  INDIGO` — a dict comparison renders one respelled colour as six missing keys and six extra ones, and the failure output looks exactly like a numeric catastrophe (§7 has the whitespace mechanism).

**Nine passing runs made it look like noise**, which is the dangerous part. A flake that fires 1-in-10 gets re-run rather than read; the second run is green and everyone moves on. It was on a direct path to §8 lesson 12 — a check that fails on a healthy system gets ignored, and then gets trusted on the day it matters. The only reason it was caught is that ten deliberate runs were cheaper than the uncertainty.

**The fix is to key on what production keys on**, and it is *stricter*, not looser: `po_number_key` for the PO and `canonical` for style, colour, size and recap label — the key in `extraction_schema.aggregate_lines`. The raw renderings stay under test **separately**, as a set that must all collapse to the expected canonical forms, so a genuine colour change, truncation or dropped word still fails while whitespace does not. Same split the PO number already used for the same reason: its printed form varies between runs (`1624` / `PO0001624`) while its identity does not.

**Deliberately not `matcher._size_key`.** That resolves `SIZE_ALIASES` first, which is a vendor-to-NetSuite mapping rather than an identity function — an extractor emitting `XXL` where the sheet prints `2XL` would key alike and pass. An extraction test mirrors the extraction side of the pipeline; a matcher test mirrors the matcher's. **Pick the layer you are testing and use that layer's identity, not the most forgiving one available.**

**The latent exposure is the real lesson.** Three other fixtures were keyed the same way and escaped only by accident: Legendz's and footwear's colours (`DFK`, `MLT`, `PAT`, `WHT`) are single tokens with no internal gap, and Tainan's `NEW INDIGO` arrives from `.xls` **cell values**, which never pass through the PDF layout renderer. Not one of them was safe by design. Any future PDF vendor with a two-word colour walks straight into it — so all four were converted, including the three that could not currently fail.

The general question, worth asking of any equality assertion: **what does the system consider these two things to be?** If the answer is "the same", and the test says otherwise, the test is wrong even while it is red.

### 18. A check that cannot fail is worse than no check, and this project has now produced three kinds

**No check withholds confidence. A check that cannot fail manufactures it.** That is the whole difference, and it is why this keeps earning entries: the failure mode is not a gap in coverage, it is a green light attached to nothing. Three instances now, each a different way of arriving there:

| | The check | Why it could not do its job |
|---|---|---|
| §8 lesson 12 | the auth probe's `roles` claim | **Red on a healthy system.** Graph tokens are opaque to the client, so the claim is absent by design; the verdict could never be clean |
| §8 lesson 17 | the live tests' raw-string keys | **Measuring something production does not.** It compared byte-for-byte where the pipeline compares canonical forms, so it disagreed in both directions |
| **this one** | the whole pytest suite | **No failing path at all.** `check()` records and never raises, `main()` reads the results, and under pytest `main()` never runs — so 1,179 assertions could not fail a run |

**The third is the purest form.** `pytest -q` reported `87 passed` for weeks. What it actually established was that 93 functions ran without raising an exception. Every individual assertion — 687 in the parsing suite alone — was recorded to a list that nothing then inspected. The number was not wrong; it was answering a question nobody was asking.

**And it had just been wired into a Stop hook**, so it ran automatically after every session and gated the work. A gate that cannot fail is the most expensive kind of nothing: it costs a test run every time, it is believed, and it reports success in the one circumstance where you most need to hear otherwise.

**All three were written in good faith by someone competent.** None is a careless mistake, and that is the point — each is a reasonable-looking check whose *failing path* was never exercised. Inspecting a token claim, comparing two dicts, running a test suite: all three read as obviously sound.

> **The test that catches the family: for any automated check, ask what would have to be true for this to fail — then make it happen and confirm it does.**

Not "is this check correct" — all three were, in the sense their authors meant. The question is narrower and answerable: *name the input that turns this red, and produce it.* A check whose failing input you cannot name is not yet a check. One whose failing input you can name but have never run is a hypothesis.

Applied here, it took four lines of throwaway code: a module recording two deliberately-false checks, run under pytest. It reported `1 passed`. That settled it in under a minute, after weeks of the suite reporting green.

**And the fix has to be verified the same way, because a gate can be mis-wired as easily as it can be missing.** The first version of the enforcing fixture failed in teardown, which pytest reports as `4 passed, 1 error` — non-zero exit, but the failing test still counted in the `passed` tally. Re-introducing a misleading green while removing one. Judging at the end of the call phase instead gives an honest `1 failed`. **Then confirm the gate is attached to what you think it is**: an instrumented run showed it inspecting 1,179 checks across all five modules rather than silently skipping them, which is the difference between "nothing broke" and "nothing was looked at".

**What the enforcement must NOT do**, both rejected here for reasons that generalise:

- **Make `check()` raise.** That destroys the property that makes these scripts worth running — they collect *every* failure and report them together. Seeing fifty failures at once is the feature; stopping at the first is a downgrade dressed as rigour.
- **Add an assertion to the end of each test function.** Ninety-three chances to forget, and the ninety-fourth test written next month would not have one. **A gate you have to remember to attach is a gate that is eventually not attached.** An autouse fixture covers tests that do not exist yet, which is the only version that stays true.

**Postscript, found by the fix.** With the gate attached, `test_schema` inspected **105** distinct checks where the script reported **115**: `test_colour_provenance_columns` was listed twice in the script's own registration tuple, so it ran twice and its ten checks were counted twice. **Fixed 2026-09-14** — the duplicate registration is gone and every suite now asserts its own registration list holds no duplicates. Any "115/115" earlier in this RUNBOOK is inflated by ten; the schema suite is **106** (105 distinct plus the new guard). See §8 lesson 19 for what the divergence itself taught.

### 19. Two runners over one codebase disagreed, and the disagreement was the finding

The scripts said `test_schema` ran **115** checks. Pytest, once its gate worked, counted **105**. **Neither was wrong about itself.** The script faithfully reported what it ran; pytest faithfully reported what it collected. The gap was the answer: `test_colour_provenance_columns` appeared twice in the script's registration tuple, so it ran twice and its ten checks were counted twice, while pytest collects each function once.

Nothing failed. Both runs were green, both numbers were internally consistent, and the suite was correct throughout — the only casualty was a figure being quoted in briefs and commit messages. It surfaced **only** because two independent views of the same code were put side by side and the totals did not match.

**A second implementation is a cross-check you get for free.** Not a second test — a second *execution model* over the tests already written. It shares none of the first's assumptions about what to run, so anything it disagrees about is either a bug in one of them or a fact neither was stating clearly. Here it was the third thing: a true statement about a duplicated registration that no single runner had any reason to mention.

**Chase a divergence even when both sides look healthy**, and especially then. A disagreement between two green runs has no error message, no stack trace and no urgency — which is exactly why it gets rationalised. *"Different runners count differently"* is the plausible dismissal available in this case, and it happens to be true in general and false here; the only way to know which is to find the ten.

The cheap version of this is worth doing deliberately: when two things should agree — a script and a test runner, a total and the sum of its parts, a document's own printed subtotal and the figures above it — **compare them and look at any difference, rather than only at whether each is internally sound.** The Tainan `ACT`/`REV` sheets were caught the same way (§6 item 20), as were the footwear totals (§6 item 25). Three findings from the same move.

Guarded now rather than left to vigilance: every suite asserts its own registration list contains no duplicate entries, and the guard was verified by injecting a duplicate into a throwaway copy and watching the run go red — per §8 lesson 18, a check whose failing path has never been exercised is not yet a check.

**The two runners now agree on 1,179 per-test checks** — 687 parsing / 166 ingest / 151 client / 105 schema / 70 config, identical on both sides. The scripts report **1,184** because the five registration guards live in each `main()`, which pytest never runs. That difference is real, intended and explained here rather than left to be rediscovered: **a divergence you have accounted for is documentation; an unaccounted one is a finding waiting to happen**, and the two are indistinguishable to whoever meets them next.

### 20. A partial fix verified by reading outputs will always look complete

Because **the part you can read is the part you fixed.** Every surface that prints is a surface you checked while fixing it; the consumer that prints nothing is the one that stays broken, and nothing about the review distinguishes them.

**The instance.** Commit `b83a6fd` repaired the filename signal the content-addressed store had destroyed. It fixed `classify_by_filename`, the warning strings, the result `repr`, the exclusion reasons — every human-readable surface — and the classifier's own tests passed. It missed **two lines**:

```python
+ "\n".join(f"  {i}. {item.path.name}" for i, (item, _) in enumerate(usable, 1)),
"text": f"\n===== ATTACHMENT {i}: {item.path.name} =====\n{text}",
```

Those build the prompt. **The one consumer that weighs a filename for a living was still being handed a SHA-256**, while every part a person would look at had the real name. The fix reviewed as complete because the evidence available to review it was exactly the evidence that had been repaired.

It was caught only by asking a question the outputs could not answer: *does this document classify the same way through both paths?* Identical bytes, two routes, two verdicts — `PACKING_LIST` over the corpus copy, `SHIPPING_ADVICE` over the stored one. Nothing failed in either.

> **The check, and it is cheap: after fixing a signal, enumerate every CONSUMER of it and confirm each one — including the silent ones.** Not every *producer*, which is where the instinct goes. A grep for the old expression is usually the whole audit; here `path.name` still appeared four times and two of them mattered.

**Why this one was worse than a wrong label.** `ClassificationResult.primary` sorts over `self.selected`, so the rollup preference — prefer the style/colour/size rollup over carton-by-carton detail, cheaper and already in the target shape — can only rank documents that were **selected**. Misclassify the rollup and it never enters `selected`, so the preference cannot fire. **A rule that cannot run cannot fail**, and therefore cannot report. The pipeline produced correct figures from the more expensive document and said nothing.

**A fresh instance, found the same week.** `--from-beginning` satisfied the poller's cold-start guard and never set the window, so with a watermark present it read from the watermark and the flag did nothing. It hid a message on a live dry run and reported six where there were seven. Same shape: a control that is believed, does nothing under a condition nobody enumerated, and has no failing path to observe. The check that now guards it is one line — with a watermark present, `--from-beginning` must choose the same window as `--since <epoch>` — and it was verified by reverting the fix and watching it go red (§8 lesson 18).

Related: §8 lesson 12 (a check that cannot pass), §8 lesson 18 (a check that cannot fail). This is the third face — **a fix whose completeness cannot be observed**. All three are cases where the absence of a signal was read as the absence of a problem.

### 21. Estimate extraction cost from expected OUTPUT, not from file size

Twice, and ~2x low both times in the same direction:

| Estimate | Basis | Actual |
|---|---|---|
| $1–2 for ten `--live` Symmetry runs | input size | **$3.71** |
| $4–8 for the first full live extraction | input size | **$14.45** |

Same direction twice is a bias, not noise.

**Why file size predicts almost nothing here.** The work is output-dominated: the run that cost $14.45 billed 849K input and **408K output**, and output bills at 5x input, so output was 60% of the money on a third of the tokens. Worse, the input figure is not the documents — the six parsed documents render to about **24,000 characters** in total, against 849K input tokens billed. The overwhelming majority of billed input is the **prompt and system blocks re-sent on every call**. A document's size barely moves it.

**What does predict it:** lines expected out, and number of model calls. Tainan emits 56 lines from a 7,528-character workbook; the Symmetry rollup emits 25 from 1,722. A cross-check is a whole extra call. An email with four packing lists is four extractions whether the files are 10 KB or 1 MB.

> **The check: multiply expected lines by a measured cost-per-line from a comparable past run, times the number of model calls. Never scale from bytes.**

**This is the same error as classifying on the filename rather than the content** (§7, and the defect that hid in `b83a6fd`): reaching for the property that is easy to see instead of the one that determines the answer. A filename is visible and a document's type is not; a file size is visible and its token cost is not. In both cases the visible proxy is *correlated enough to feel reasonable* and wrong exactly when it matters.

**And the lesson was unmeasurable when first written, which is the §18 shape.** Nothing recorded per-document cost: `ParseResult.usage` was computed and discarded by `ingest`, so "which document cost the most of the $14.45" could only be reconstructed from character counts — a guess dressed as an answer. A lesson about estimating badly, with no way to check the next estimate against reality, is a lesson that cannot fail.

So it is paired with the fix. Migration 0006 adds `shipments.extractor_input_tokens` / `extractor_output_tokens` and `shipment_sources.input_tokens` / `output_tokens`, written where the parse happens. **NULL means unrecorded, zero means measured and free** — the deterministic Inprotex parser genuinely spends nothing, and collapsing those two would repeat the mistake `UNCLASSIFIED` exists to avoid (§6 item 28).

A second defect surfaced while wiring it, and it explains why the number was never recoverable: **`ClaudeExtractor.last_usage` is a misnomer — it ACCUMULATES for the life of the instance and is never reset.** Both call sites copied it wholesale into `ParseResult.usage`, so a document parsed late in a run reported the running total of everything before it. The figure was not merely unstored; where it was stored it was wrong. Now a delta across the parse boundary (`document_parsers.usage_delta`).

### 22. An API that accepts unknown keys without complaint will accept a typo the same way

SQLAlchemy lets you attach dialect-specific options as prefixed keyword arguments, and **silently ignores every one that does not match the dialect being compiled for**. That is the documented, intended design: it is what lets one `Index(...)` carry options for four engines at once.

It is also why four filtered unique indexes in `schema.py` — written as `sqlite_where` and `mssql_where` — compiled against PostgreSQL as **full unique indexes**, with no error, no warning, and nothing failing. Measured, not feared:

| | sqlite | mssql | postgresql |
|---|---|---|---|
| `ux_change_candidates_one_selected` | `WHERE selected = 1` | `WHERE selected = 1` | **predicate gone** |
| `ux_proposed_changes_canonical_key` | `WHERE key_size <> ''` | `WHERE key_size <> ''` | **predicate gone** |
| `ux_proposed_changes_one_line_per_shipment` (now `..._one_line_per_po`, 0017) | `WHERE ns_line_id IS NOT NULL` | same | **predicate gone** |
| `ux_shipments_primary_attachment` | two-clause predicate | same | **predicate gone** |

A full unique index is not a degraded partial one; it is a **stricter, different constraint**. Without its predicate `ux_change_candidates_one_selected` becomes `UNIQUE(change_id)` and permits **one** candidate row per change — while the entire purpose of `change_candidates` is to hold several for a human to choose between. `NEEDS_RESOLUTION` would stop working. And `ux_proposed_changes_canonical_key` without `WHERE key_size <> ''` starts rejecting the second sizeless row on a PO, which is real vendor data.

**The generalisation is not about SQLAlchemy.** Any configuration API that accepts unknown keys without complaining has this property, and the failure is never the key you thought about:

- a dialect kwarg for an engine you do not use — ignored, correctly
- a dialect kwarg for an engine you **do** use, misspelled — ignored, identically
- `sqlite_where` vs `sqllite_where`, `mssql_where` vs `mssql_wehre` — ignored, identically

The mechanism that makes the feature work is the mechanism that swallows the typo. You cannot keep one and refuse the other by being careful, because both arrive as "a key I do not recognise". **Where a permissive API meets a value that must not be silently dropped, the caller has to add the strictness the API declines to.**

**Cross-references, because this sits between two lessons already here.** §19 is two runners over one codebase disagreeing, and the disagreement being the finding; this is the same shape with two *engines* instead of two runners, except that nothing disagreed out loud — the second engine's answer was simply never checked. And §6 item 30 records that a signal is worth exactly as much as the cases it does *not* fire on. **This is the version where the signal was never emitted at all:** not a flag that fires too often to mean anything, but a flag with no code path that could ever raise it. There was no test to be wrong, because the condition was unrepresentable as an error.

**The fix is not `postgresql_where`.** Adding it would have fixed this instance and left the shape exactly intact — the next dialect, or the next dialect-prefixed kwarg anywhere in the file, fails identically and just as quietly. Instead `_partial()` now tags each index with `info["partial_predicate"]`, and a `CreateIndex` compiler hook **refuses to emit a filtered index on any dialect it has no predicate spelled for**, naming the index, the dialect and the predicate that would have been lost. Registered for every dialect rather than the ones we could think of, so an engine nobody anticipated is refused rather than assumed harmless. `test_partial_indexes_refuse_unsupported_dialects` asserts both halves: that sqlite and mssql still emit their `WHERE`, and that postgresql, mysql and oracle all raise — because a guard that refuses everything everywhere would also pass a one-sided test.

**And the deeper reason this went unnoticed for four migrations:** the test suite runs on SQLite, which is the one dialect where the predicates work. A schema change that has never been run against the dialect it will deploy on is untested against the thing it will run on, however green the suite is. Hence `dialect_target.py` and the opt-in `--mssql` run — and the standing rule in CLAUDE.md's definition of done: **any migration touching an index, a constraint or a view is run both ways before it lands.**


### 23. Redact structurally, never by literal — if your protection needs the plaintext, the protection is an exposure path

Two secret exposures in one session, 2026-09-21, from opposite directions. They look like separate mistakes and they are one lesson.

**The first: an exception carried a value nobody chose to print.** Diagnosing a connection string, `urlparse(url).port` raised `ValueError: Port could not be cast to integer value as '<the password>'`. Nothing in the code printed the password; the *parser* did, because a parse failure quotes the fragment it could not parse, and the fragment was the credential. **Every value passed to a library is a value some error path may quote back.** The only defence is not to hand it the plaintext at all.

**The second: the redaction filter itself was the leak.** The response to the first was to pipe every subsequent command through `sed -e 's/<the password>/<PW>/g'`. That filter **contains the plaintext as a command-line argument** — so it is written into the shell history, the tool log, and the transcript, once per command, deliberately, as the price of "protecting" it. A filter that knows the secret publishes the secret every time it runs.

**And it fails open, which is the part that makes it worse than useless.** A literal filter is stale the moment the value changes. That is not a slow drift; it is instantaneous and silent:

| | a literal filter | a structural mask |
|---|---|---|
| after the secret rotates | **stops matching** — new secret passes through unredacted | still masks: it keys on position, not value |
| what it carries | the OLD secret, into every log line | nothing |
| how you find out | you do not | n/a |

**Here it failed safe purely by accident.** The `.env` file had been edited 3.2 minutes earlier and the password rotated, so the literal in the `sed` was already dead — it leaked a value that no longer opened anything, and never matched the live one. **Had the rotation not happened in that window, the same code would have failed open**: publishing the live credential into every command line while silently failing to mask it in the output. The outcome was luck; the code was identical either way, which is the only thing about it worth remembering.

**What actually protected the live value was a structural mask** — `re.sub(r'(://[^:/@]+:)[^@]*(@)', r'\1<PW>\2', url)`. It redacts by *shape*: "whatever sits between the colon after the username and the next `@` is a credential." It never needs to know what the secret is, so it cannot go stale, cannot be wrong after a rotation, and cannot carry the value anywhere. It also masks a secret it has never seen — which is the property that matters, because the one you have not seen is the one you are not being careful about.

> **The check: does this protection require me to hold the plaintext? If yes, it is not protection — it is another copy.**

Same shape as §14, one level down. §14 says do not write the *value* into the permanent record, describe the category instead. This says do not write the value into the *machinery that hides values*, match on structure instead. Both are the same refusal: **the thing that handles a secret in order to protect it is a place the secret now lives.**

And the fail-open half belongs beside §18. A check that cannot fail is worse than no check because it reports success it did not earn; a redaction filter that silently stops matching is the same defect wearing a safety label — it keeps producing clean-looking output long after it stopped cleaning anything, and the output looks *more* trustworthy for having been filtered.

**Applied to this repo:** the connection-string masker in `dialect_target._redacted` is already structural and should stay that way. When diagnosing anything credential-bearing, parse with `sqlalchemy.engine.make_url` and print `render_as_string(hide_password=True)`, or mask by shape — never `grep`, `sed` or a comparison against a value read out of `.env`.


### 24. A validator running on a model simpler than production validates the model, not production

`alembic check` is the drift detector: it migrates an empty database to head and compares the result against `schema.py`. It works. On 2026-09-16 it caught migration 0007's two added columns **instantly**, before the migration existed, and refused to let the schema change land without one.

On 2026-09-23, **108 columns changed type** — every `String(n)` became `Unicode(n)`, which is `VARCHAR(n)` → `NVARCHAR(n)` on the deployment dialect and the entire point of the change. `alembic check` reported:

```
No new upgrade operations detected.
```

Not a bug in Alembic. SQLite has type *affinity* rather than types: `VARCHAR(64)` and `NVARCHAR(64)` both reflect back as the same thing, because SQLite does not distinguish them and never has. The detector compared two things that are genuinely identical **in the dialect it was run against**, and correctly found no difference.

**The property that matters is not that it missed this. It is that the same command, unchanged, is decisive in one case and blind in the other — and reports the identical output either way.** "No drift" after adding a column means the schema and the migrations agree. "No drift" after changing 108 types means SQLite cannot represent the question. Nothing in the output distinguishes them, and the person reading it cannot tell which they have without already knowing the answer.

**The general form, and it is not about Alembic or SQLite:**

> A validator running against a simpler model than production validates the model. Whether that tells you anything about production depends on whether the property under test survives the simplification — and the validator cannot tell you that, because the simplification is invisible from inside it.

Every cheap proxy for a production environment has this shape: an in-memory database for a real one, a mock for a service, a fixture for live data, a type checker for a runtime. Each is worth having. Each is silently inapplicable to some class of change, and **the class is never announced**.

**Third instance on this project, and the three together are the argument:**

| | the check | what it could not see |
|---|---|---|
| §19 | two runners over one codebase | the script runner and pytest disagreed; only running both showed it |
| §22 | the test suite, on SQLite | four filtered indexes silently becoming FULL unique indexes on another dialect |
| **24** | `alembic check`, on SQLite | 108 column types changing, because SQLite renders both spellings identically |

§22 was a dialect-specific *feature* vanishing. This is a dialect-specific *type distinction* vanishing. Same mechanism, one level down: the development engine is more permissive than the deployment engine, so everything compiles, everything passes, and the difference exists only where nothing is looking.

**What follows, practically.** Not "distrust the drift check" — it is cheap and it caught 0007. Rather: **know which of your checks can see the change you are making**, and say so out loud when one cannot. For a change whose whole content is a type distinction SQLite does not have, a green SQLite suite is not weak evidence — it is *no* evidence, and it will look exactly like strong evidence. That is why migration 0009 carries an explicit acceptance list verified against `sys.columns` on a real SQL Server, rather than resting on a round-trip test that structurally cannot fail.

**The tell to look for:** when a change is motivated by a difference between two environments, no check that runs in only one of them can confirm it. Write the acceptance criteria against the environment the change is *for*, before writing the change.


### 25. A variable serving two consumers with different safety requirements will eventually be set correctly for only one of them

`PO_AGENT_TEST_DB_URL` had two readers:

| consumer | what it does to the database | safe default |
|---|---|---|
| the test harness (`dialect_target.fresh_engine`) | **DROPS EVERY TABLE**, once per test, ~25 times a run | a database nobody minds losing |
| the migration tests, via `migration_url()` | runs `alembic upgrade head` against it | whatever you actually mean to migrate |

Those requirements are opposite. **The safe default for one is the unsafe default for the other**, so there is no value of the variable that is right for both — and a single name cannot express the difference, because a URL is a string and a string has no opinion about what it deserves.

**The near-miss, 2026-09-23.** Two Azure SQL databases were created, `sqldb-po-agent` and `sqldb-po-agent-test`. The instruction was explicit and repeated: *develop against the `-test` one*, and *"nothing touches sqldb-po-agent."* `PO_AGENT_TEST_DB_URL` was set to **`sqldb-po-agent`** — the ring-fenced one. Five characters missing from a hand-pasted line.

Nothing in the code could have noticed. The variable's NAME says test; its VALUE said production; and the harness would have cheerfully dropped every table on it roughly 25 times, reporting a clean green run. The name is not a check — it is a claim, made once, by whoever typed it.

**What actually caught it, and it is the transferable part.** The parsed `database` field was printed next to the database name written in prose in the instruction, and the two disagreed. That is the whole mechanism:

> **One statement cannot disagree with itself.** A check needs two independent expressions of the same fact — and a variable read back from the environment and echoed is one expression, not two, however carefully it is formatted.

This is why "print the config at startup" does not catch a wrong config. It restates the value; it does not test it. The comparison has to be against something derived separately — a written instruction, a naming rule, a second source of truth.

**Same shape as the `limit` that was not a limit** (§8, the SuiteQL paging parameter whose name promised a row cap while it carried a page size, and walked an entire transaction table three rows at a time). Both are **one name describing one role while carrying two**. There the two roles were "how many rows do I want" and "how many per request"; here they are "what may I destroy" and "what shall I migrate". In both cases the name documents the safe reading, and the dangerous one travels along silently underneath it.

**The fix is structural, in two parts, and neither is a convention:**

1. **Split the variable by role.** `PO_AGENT_TEST_DB_URL` is the harness target; `PO_AGENT_DB_URL` is what Alembic migrates. Neither falls back to the other, and `migrations/env.py` refuses outright if the two name the same database -- because setting them equal re-creates the exact hazard the split removed.
2. **Make the harness refuse a target it should not destroy.** `dialect_target` rejects any database whose name does not end in `-test`, checked before any connection is opened, with no override and no escape hatch. If the harness is ever genuinely needed elsewhere, **rename the database** -- deliberately more work than editing a variable.
3. **Refuse it one layer down as well (2026-10-01).** The harness check guards harness runs only; a hand-run `alembic upgrade head` never passes through it, and the test and production databases sit on the same server. `migrations/env.py` now refuses any non-`*-test` database too. Unlike the harness it has a way through, because real databases must be migrated -- production at cutover, `po_agent.db`, a run database -- and the way through names its target: `PO_AGENT_MIGRATE_CONFIRM` must equal that database's name for that run. A URL pointing somewhere unexpected is still refused, because the confirmation says where you meant to go. Offline `--sql` is not checked (it opens nothing), and the refusal prints host and database name, never the URL. `test_a_hand_run_alembic_refuses_a_non_test_database` drives Alembic by hand to prove it. **Set the confirmation for one command and clear it after:** an environment variable outlives the command, so a value left in a shell silently re-authorises every later run against that name -- the same shape of hazard as lesson 25 itself, which is why the value names a database rather than saying yes.
4. **Refuse the identity, not just the name (2026-10-01).** The test connection turned out to log in as `poagentadmin` -- the server admin, which is `dbo` in EVERY database on the server, production's included. So the `-test` name check was the only thing between a suite that drops every table and `sqldb-po-agent`. The fix is a contained user that exists only in the test database (created by hand, not by this tool). What the code adds is the tripwire for that fix being undone: `dialect_target` refuses to run connected as `dbo`, naming the login and user it found -- checked in `connect()` AND at the top of `_drop_everything` itself, because the migration tests build their engine with `sc.connect(url)` and never pass through `connect()` (a reviewer caught that; with the check only in `connect()`, `pytest test_schema.py` with the variable left set would have dropped every table as the server admin). `--mssql` turns it into one clear startup error. Verified against the real server: with the admin credential still in `.env`, `--mssql` refuses and names `poagentadmin`.

The suffix rule is doing something a comment could not: it moves the claim out of a value that one person types once and into a name that has to be created, which is a slower and more visible act.

**And the guards were made to fire before being believed.** `test_harness_refuses_a_non_disposable_database` asserts both halves -- that the production name, a bare SQLite file, and a name merely *containing* "test" are all rejected; and that the real test database, in-memory SQLite and a `-test` SQLite file are all still allowed. A guard that refuses everything would pass a one-sided test and break the suite instead of protecting it. **A guard nobody has watched reject something is a hypothesis.**


### 26. Stepping outside an abstraction to get one feature declines everything else it was doing silently

Migration 0004 needed a conditional insert -- `INSERT ... WHERE NOT EXISTS`, so the same migration could run against a database that already had the row and one that did not. Core had no obvious spelling for it, so the author dropped to raw `sa.text()`.

That bought the conditional. It also, in the same move, **declined identifier quoting** -- a service Core had been providing on every other statement in the file, silently, for free, to the point that nobody had ever had to think about it. `change_state_transitions.trigger` is a real column, `TRIGGER` is a reserved word in T-SQL, and the hand-written column list said `trigger` unbracketed:

```
[SQL Server]Incorrect syntax near the keyword 'trigger'. (156)
```

Core gets this right without being asked. Compiled the same statement:

```
mssql    INSERT INTO ... (from_state, to_state, [trigger], actor_kind) ...
sqlite   INSERT INTO ... (from_state, to_state, "trigger", actor_kind) ...
```

**The tell:** raw SQL in a codebase that otherwise uses an ORM or a query builder is a place where *every* service that library provides has been declined at once -- quoting, parameter binding, dialect dispatch, type adaptation -- almost always to obtain exactly one of them. The question to ask at the point of writing is never "does this SQL look right" but **"what was the library doing here that I am now doing myself, and have I noticed all of it?"**

**It stayed invisible for weeks because SQLite is lenient.** SQLite's own keyword list contains `TRIGGER` too, but its parser accepts a keyword as a column name in an unambiguous position, so the identical statement parsed fine on the development engine and was a syntax error on the deployment one. Same shape as §22 and §24: the permissive engine hides what the strict one refuses.

**The fix was Core, not brackets.** Typing `[trigger]` by hand would have repeated the original error -- the author doing the library's job -- and would have covered only the one identifier somebody happened to notice. The conditional insert is expressible after all: `insert().from_select()` with `~sa.exists(...)`.

**The full instance list, because the sweep is the point and not the case.** Of **227** schema identifiers, exactly one is reserved in either dialect: `change_state_transitions.trigger`. Hand-written SQL was then scanned for it:

| where | found |
|---|---|
| `migrations/0004` conditional seed | the original failure |
| `test_schema.py` seed-comparison query | a SECOND instance, in a test |

The second one matters more than the first: the initial sweep covered `migrations/` and `schema.VIEWS` and reported **clean**, and the suite then failed on SQL Server with the identical error from a file the sweep never opened. **A detector with an unmapped blind spot is worse than no detector, because it converts "not checked" into "checked and clean".** `test_no_unquoted_reserved_identifiers_in_handwritten_sql` now scans every `.py` in the repo -- 200 fragments rather than 60 -- and states in its own body what it still cannot see: SQL assembled at runtime, f-string interpolations, and SQL that lives outside this repository.

---

### 27. A declared length that contradicts the column's own CHECK constraint is valid on one engine and broken on the other

`proposed_changes.accumulation_basis` was declared **16** characters wide. Its CHECK constraint permits `PRE_EXISTING_RECEIPT`, which is **20**.

Both statements sat in the same table definition, four lines apart, contradicting each other, through migration 0008 and every test run after it. SQLite does not enforce a `VARCHAR` length -- it stores what it is given -- so every test wrote all 20 characters and read all 20 back. SQL Server enforces the declaration:

```
String or binary data would be truncated in table 'proposed_changes',
column 'accumulation_basis'. Truncated value: 'PRE_EXISTING_REC'.   (2628)
```

**Note which way the failure points.** SQL Server refuses the row loudly; the risk was never there. The risk was the engine that *accepted* it, because on any engine with silent truncation this becomes a column quietly holding `PRE_EXISTING_REC` -- which passes its own CHECK on no reading, matches no basis constant, and makes `accumulation_basis == BASIS_PRE_EXISTING_RECEIPT` false forever.

**A column and its CHECK are two statements of the same fact, and they can disagree.** That makes it mechanically checkable, the same shape as the reserved-word sweep: for every column whose permitted values are enumerated, is the declared length at least the longest permitted value?

| | |
|---|---|
| enumerated columns | **17** |
| too short | **1** (this one) |
| closest other | `size_composition_method`, 24 declared vs `COMPOSITION_REJECTED` at 20 |
| zero-headroom exact fits | none |

Extended to the other place the permitted values are known -- the seeded state machine, whose values are literals rather than a CHECK -- `change_states.state` is 32 against a longest of 21, `trigger` 64 against 51, `description` 500 against 287. All fit.

**Generalisation:** wherever two declarations in the same schema constrain the same value, they can contradict each other, and an engine that enforces only one of them will not tell you. Find the pairs and check them mechanically. Fixed by migration 0010, widening to 32 rather than 20 so the next value does not need another migration.

---

### 28. A change scoped to one consumer can land on another, and the tell may be a timing change rather than an error

`pytest --mssql` refused a correctly configured machine, saying `PO_AGENT_TEST_DB_URL` was unset. It was set -- in `.env`, which every other entry point loads explicitly and which pytest, alone, never did. The fix looked obvious: load `.env` in `conftest.py`.

That fixed `--mssql`. It also put `PO_AGENT_TEST_DB_URL` into the environment of **every** run -- so the DEFAULT `pytest -q`, the loop run on every edit, silently moved onto an Azure database across the network, doing roughly 25 full schema teardowns per run.

**Nothing failed.** The tests passed; they were simply running somewhere else. The only symptom was that an eight-second loop did not come back, and was still going at 120 seconds when the harness backgrounded it.

**The tell was the duration, not an error**, and that is the part worth keeping. A change that moves *where* work happens rather than *whether it succeeds* produces no failure to notice -- the suite stays green, the output looks identical, and the only evidence is a number nobody is watching. Had the loop been slow to begin with, this would have gone unnoticed indefinitely.

Same family as §25, the overloaded variable: **a change scoped to one consumer landing on another.** There the two consumers shared a variable; here they shared a config-loading side effect. The load is now scoped to the `--mssql` branch, with the reason written where someone would otherwise "simplify" it back:

> Loading `.env` unconditionally puts the connection string in every run's environment and quietly moves the default loop onto the network. SQLite stays the default precisely because a slow loop is a loop people stop running.

**The check to apply:** when a fix reaches for a module-level or process-wide effect -- an env var, a global, an import-time side effect -- ask which *other* consumers read it. The answer is rarely "none", and the ones that break quietly are the ones that keep passing.

---

### 29. "This is like the last one" is a claim that two things are the same in a respect you have not named

Migration 0009 changed 115 columns from `VARCHAR` to `NVARCHAR`. Its SQLite branch is `return` -- correctly, because SQLite has type affinity rather than types and cannot represent the difference at all. `alembic check` confirms it by reporting no drift (§24).

Migration 0010 widens one column from 16 to 32 characters. It was written by analogy to 0009, with the same SQLite no-op and a comment explaining that SQLite does not enforce lengths so there is nothing to do.

**The analogy was false, and the drift check said so within seconds:**

```
New upgrade operations detected: [('modify_type', None, 'proposed_changes',
                                   'accumulation_basis', ...)]
```

SQLite does not *enforce* a declared length, but it does **record and reflect** one. `VARCHAR(16)` and `VARCHAR(32)` are distinguishable there; `VARCHAR(16)` and `NVARCHAR(16)` are not. So 0009's no-op is right and 0010's was wrong, and the two migrations look like the same kind of change in every respect except the one that decides the answer.

**The reasoning error is specific and worth naming.** "0010 is like 0009" was doing real work in the decision, and the respect in which they were alike was never stated -- had it been written out ("both change a column type in a way SQLite cannot represent") the second clause would have been visibly false. An unstated analogy cannot be checked, which is exactly what makes it attractive.

> **When you catch yourself reasoning from the last case, write down the property you are claiming both cases share. If that sentence is hard to write, the analogy is doing more work than it can support.**

Related to §16's question in form -- *if production disagreed, would anything say so?* -- but the failure here was cheaper only by luck: the drift check happened to be able to see a length change. Had 0010 differed from 0009 in some respect SQLite could not represent either, nothing would have objected.

---

### 30. When documentation has failed repeatedly at the same point, the fix is structural

Every view over a table must be dropped before that table is altered and recreated afterwards -- SQLite's batch mode rebuilds the table and cannot drop one a view references. This has been written down since **migration 0002**, is restated in the docstring of every migration that does it, and appears in `RUNBOOK` §7.

It was omitted from migration 0010 anyway, by an author who knew the rule and had written that note into other migrations in the same session:

```
sqlite3.OperationalError: error in view v_review_lines: no such table: main.proposed_changes
```

**Third occurrence.** At that point the question stops being "how do we make the note clearer" -- the note is clear, prominent, repeated, and was read -- and becomes "why is this a thing a person has to remember at all".

Two structural options, and the choice is not obvious:

- **A helper** (`with view_dance(bind): ...`). Rejected, on this codebase's own grounds: `test_migrations_import_no_application_code` forbids a migration importing project code, because a migration must mean what it meant at its revision rather than following a module that keeps changing. A shared helper is exactly that dependency. And a helper you forget to call is as broken as the DDL you forget to write -- it lowers the cost of remembering without removing the need to.
- **A test that fails without it.** Built: `test_migrations_touching_a_viewed_table_do_the_view_dance` derives the viewed tables from the view SQL itself (so a view gaining a JOIN extends the check automatically), finds every migration that alters one of them -- via `batch_alter_table` or raw `ALTER TABLE` -- and asserts that it also drops and recreates the views. Static, so it covers downgrade-only paths no run happens to take. It asserts that **7** migrations alter a viewed table, so the check has something to fail on, and verifies against a synthetic offending migration that it actually rejects one.

**The general form:** a rule that has been documented and broken three times is not under-documented. Each repetition is evidence that the rule needs to live somewhere a person cannot walk past -- and the choice between "make it automatic" and "make it fail" should be settled by whether the automation itself can be forgotten. Here it could, so the answer was the check.

### 31. A stale copy does not make a check inconclusive -- it inverts it

PO 1624, lines 5 and 6 (20138 PAT sizes 12 and 13). The slip's carton-backed By Sea figures are **52** and **23**. What each account says:

| Line | Sandbox (quantity / received) | Production (quantity / received) |
|---|---|---|
| 5 -- 20138/PAT/12 | 44 / 44 | **44 / 52** |
| 6 -- 20138/PAT/13 | 22 / 22 | **22 / 23** |

In production the warehouse received exactly what the slip says shipped, and the line quantity was never raised to match. So the tool's proposal (52, 23) is a **genuine finding**: two lines under-stated against goods physically received. Read against the sandbox, which does not carry those receipts, the same proposal looks like the tool inventing 8 and 1 extra units on lines that are otherwise consistent. **Calibrating against sandbox would have scored the two real findings on this PO as false positives.**

The instinct to wave this off as "the sandbox is a bit old, so the comparison is noisy" is the mistake. Noise would scatter both ways. A stale copy is not random: it is systematically missing exactly the events that happened since it was taken. And the events that matter most here -- receipts, over-receipts, manual corrections -- are the ones that make a line disagree with its paperwork. The copy is most wrong precisely where the tool is most likely to be right, so a check against it does not lose power, it **flips sign**: true positives read as false positives, and a tool that faithfully reproduced the stale state would score as accurate.

**The rule:** any figure that grades the tool's output -- a false-positive rate, a calibration set, an "it matches NetSuite" check -- is taken against **production, read-only**, or it is not taken. A sandbox figure may show that code runs; it may not show that the code is *right*. `scripts/read_po_line_states.py --expect production` exists for this, and `--expect` is checked against the account id so a sandbox number cannot be printed under a production heading. Sandbox-derived figures already recorded -- the 426-line PRE_EXISTING_RECEIPT ceiling (`scripts/estimate_pre_existing_receipts.py`) among them -- carry the same exposure and are re-verification candidates. PO 1624 is the first case measured: in sandbox all 28 lines were open and flagged PRE_EXISTING_RECEIPT; in production none is open (the PO is Fully Billed).

### 32. Two documents agreeing is independent evidence only when their conventions differ

PO 1720/1721 arrived with two PDFs: a covering sheet (one recap row per style and colour) and a carton-detail sheet. Extracted separately, they **agreed exactly on all 25 keys and 1,669 units**, and that agreement looked like the obvious way to clear the 15 lines flagged for a carried-forward PO and style.

It is not corroboration. **Both documents print PO and style once and leave the rows below blank** -- the covering sheet prints `1721 W520005 COCONUT` and then a bare `BLACK`; the carton sheet prints `W520005` on its first carton and nothing on the BLACK block. So an extractor attributing `BLACK` to `W520005` in one document makes exactly the same inference, from exactly the same convention, in the other. If the inference were wrong it would be wrong in both, and they would still agree. Their agreement on those 25 keys was **one inference counted twice**.

Agreement between two documents is evidence of a fact only to the extent that the two could have disagreed about it. Where they share the step that produces the fact -- a layout convention, a template, a single upstream spreadsheet printed twice -- they cannot, and their agreement measures only that they share it. It does still count for what the documents state independently. The quantities, for example: the carton sheet's 76 cartons sum to the covering sheet's recaps, and a transcription error would show.

**What cleared the flags instead** is arithmetic that does not depend on the convention: the carton sheet's per-style subtotal (row 59 sums cartons 41-58, exactly) proves those cartons are one block, and that block names only `W520005`; the PO total (row 91) proves the same for PO 1721. `carton_backing.prove_attribution` requires every field of a line to be proven that way before a medium-confidence flag is discharged, never reads the extractor's note, and never accepts document agreement as evidence. When you next reach for "the two sources agree", first write down how they could have disagreed. If you can't, the agreement is not a second source.

### 33. An opt-in mechanism only records the cases that opted in

`--mssql` moves a test onto SQL Server by one route: the test asks `dialect_target.fresh_engine()` for its database. **A test that builds its own engine opts out of the switch, silently.** `test_poller.py` had a `fresh_db()` that called `create_engine("sqlite://")`; `test_review_app.py` had a `_build_db()` that opened a SQLite file. Until 2026-10-12, **29 of 177 tests reported green under `--mssql` while never reaching the server** -- 18 covering the poller's watermark and dedup, 11 covering every verdict the review app writes. The run header said `REAL SERVER`, and it was true of the run and false of those tests.

Nothing was wrong with the flag. It asserts that a target is configured and reachable, and it was. What it cannot do is say which tests used the target, because the only thing it knows about is the tests that came to it. The count of tests "on the harness" was the count of tests that had chosen to be, and an absence from that list looked exactly like a test with no database at all.

**What was hiding there.** Moved onto the harness, the review app failed on **every PO page**: `review_app.data.load_po` filtered on `is_open.is_(True)`, which renders `IS 1` -- accepted by SQLite, `Incorrect syntax near '1'` on SQL Server. The rule was already written down, as a comment in `test_schema.py`, beside the one query that had been bitten by it before. Ten of the eleven review-app tests would have caught it the day it was written, on the dialect the app deploys to. The poller's 18 moved cleanly, apart from one test with the shape below.

**The second way to be on SQLite without knowing.** In-memory SQLite gives each `fresh_engine()` call its own database; a server target is **one** database, emptied on every call. Two replay tests in `test_ingest.py` copied "run 1's rows" from the first engine *after* asking for the second, copied nothing on the server, and failed -- and the failure read as "a stored verdict is written but not found on SQL Server", a product defect, with four plausible dialect causes to investigate (column lengths, collation, NVARCHAR, transaction visibility). None applied. One of the two tests' passing checks was passing for the wrong reason: it read what "run 1 stored" at the end, by which time the row was the control run's. `test_poller.test_dry_run_touches_nothing` had the same shape and was found by reading, before it could fail. An earlier engine now raises `dialect_target.SupersededEngine` on a server, so the next one names its own cause.

**The fix is to list the opt-OUTS**, since the opt-ins list themselves. `test_no_test_builds_its_own_engine_unannounced` scans every test file for an engine built outside the harness and fails unless it is in `ENGINES_BUILT_OUTSIDE_THE_HARNESS` with a reason; `test_no_boolean_is_comparison_in_queries` fails on `.is_(True)` anywhere in the project (lesson 30: a rule documented and broken again needs to live where it cannot be walked past). Not covered, and stated. The engine scan misses: an engine built by product code that a test calls into (`review_app.app.create_app` falls back to `sc.connect(settings.db_url)` when no engine is passed); a call at module level or in `conftest.py`; `create_engine` or `schema.connect` reached through an alias the scan does not know (it matches the names `create_engine`, and `connect` on `sc`, `_sc`, `schema`, `sqlite3`); and a test file that simply never touches a database when it should. The boolean scan matches the literal `.is_(True)` / `.is_(False)` only -- not `.is_(true())`, a variable, or `IS 1` in raw SQL.

**The general form:** when a guarantee is delivered by things registering themselves -- a harness tests call, a hook modules install, a decorator functions wear -- the registry is a list of the compliant, and its length says nothing about coverage. Coverage needs the other list: everything that *should* have registered, enumerated independently, with the difference made to fail. Ask of any "N are covered" figure where N came from; if the covered things reported themselves, it is not a measurement of what is uncovered.

**Also recorded here, because it was the other half of that session.** `sqldb-po-agent-test` is **Basic tier, 5 DTU** (not serverless, so it never auto-pauses): 300 sessions, 30 concurrent workers, max DOP 1. During four full `--mssql` runs it peaked at 91% CPU, under 4% of sessions and workers -- no limit was reached, and a limit would have answered with error 10928/40501, not with what was seen, which was `08S01` link failures and TCP timeouts. A full run takes over eight minutes on it and lost 5 to 11 tests to dropped connections each time, a different set each run, with and without the harness changes. The harness now retries **opening** a connection (three attempts, backoff, never a statement on an established connection) and prints the retry count at the end of every server run, zero included. Most of the observed drops were mid-statement and are deliberately NOT retried at that level: replaying a statement inside a transaction can repeat work. They are handled one level up instead: a test that fails with a connection-class error (SQLSTATE 08001/08S01/HYT00/HYT01, reached through SQLAlchemy's `.orig` or an explicit `raise ... from`; `TargetUnreachable` counts only when that is its cause, so a refused login is not re-run) is **re-run from the start, at most twice**, which is safe where a statement retry is not because every database-backed test starts by dropping and rebuilding the schema and inherits nothing -- true while every fixture is function-scoped, which they all are. An assertion failure is never re-run: not a test whose own `check()` recorded FALSE before the link dropped, and not an `assert` raised *while handling* a link error. The first draft got the last case wrong -- it followed the implicit `__context__`, so `except <link error>: assert ...` classified as the link and would have been re-run, and a re-run that passed would have buried the assertion. Review caught it before it was committed; the classification now takes the top-level exception's word and follows only explicit causes. Both counts print at the end of every server run, zero included, and the test-level line names each test that needed it -- a run that needed six re-runs is a different run from one that needed none, and says so. The retry is on engines built by `dialect_target.connect()` only; the migration tests build theirs with `sc.connect(url)` and run Alembic in a subprocess, so a dropped link there fails with no retry and no count. `08001` also covers DNS and TLS failures at connect, which would be counted as link retries. The tier and usage figures are session measurements from `sys.dm_user_db_resource_governance` and `sys.dm_db_resource_stats` on 2026-10-12, not derivable from the repo.

**Full `--mssql` runs -- how the test database behaved.** One entry per full run. A run with re-runs is not a clean run (§7), so the two counts the harness prints at the end of every server run are recorded alongside the result.

| Date | Commit | Result | Wall time | Connection retries | Tests re-run | Notes |
|---|---|---|---|---|---|---|
| 2026-10-12 | (four runs) | 5 to 11 tests lost per run to dropped links | over 8 min each | -- | -- | Before the test-level re-run existed. The lost tests were a different set each run. |
| weeks before 2026-11-11 | -- | -- | -- | -- | **17-18 per run** | Recent history as reported by Kiko on 2026-11-11. The individual runs were not logged here, which is why this table now exists. |
| **2026-11-11** | `3e99aac` (`phase4-write-path`, before merging into `main`) | **231 passed, 6 skipped** | **22 min** (1,333 s) | **0** | **0** | **The first clean run in several weeks.** The 6 skips are the same 6 as on SQLite. |
| **2026-11-18** | `39e4d48` (`unprocessable-messages`, before merging into `main`) | 236 passed, 6 skipped, **2 failed, both on the link** | **38 min** (2,286 s) | **7** | **16 re-runs across 10 tests** | **Not a clean run; merged on the isolated re-runs (§7).**<br><br>**The two failures:**<br>- `test_schema::test_0018_downgrade_refuses_an_unprocessable_message` got `08S01` on a `DROP VIEW` in its setup, after two re-runs.<br>- `test_write_path::test_unexpected_errors_are_still_returned` got "This Connection is closed" (`ResourceClosedError`) while connecting. That is not classed as a link failure, so it was not re-run: a gap in the harness's classification, noted, not fixed.<br><br>**The isolated re-runs:** all 11 listed tests passed run on their own. `test_already_present_is_guarded_narrowly` needed re-runs in two isolated runs before a third was clean (0 retries, 0 re-runs).<br><br>**The link is degrading:** 0 retries, 0 re-runs and 22 min on 2026-11-11, against this, with only 7 more tests. |
| **2026-11-18, test database scaled to S1** | `a1693d2` (`main`, after the merge; run from Kiko's laptop like every row above) | 236 passed, 6 skipped, **2 failed, both on the link** | **33 min** (1,992 s) | **2** | **11 re-runs across 9 tests** | **Not a clean run. The listed tests were NOT re-run on their own** (asked to report only).<br><br>**Service objective:** Standard S1, read from the server before the run (`DATABASEPROPERTYEX`), up from Basic's 5 DTU.<br><br>**The two failures:**<br>- `test_0018_downgrade_refuses_an_unprocessable_message` got `08001` (login timeout, "could not open a connection") after two re-runs.<br>- `test_a_line_already_at_the_approved_figure_is_confirmed_not_sent` got "This Connection is closed" while connecting, reported as `TargetUnreachable`.<br><br>**What the two 2026-11-18 rows show together:** every failure in both was a link failure.<br>- On Basic: `08S01` mid-statement, and a connection closed during set-up.<br>- On S1: `08001` login timeouts, and a connection closed during set-up.<br>- Neither log has a resource-limit error (10928/40501/40613) or an assertion failure.<br><br>Quadrupling the tier reduced the counts but did not remove the failures. That points at the workstation's network path, which is the basis of Deployment Plan §8.5. |
| **Around 2026-11-30, `test_schema.py` ONLY (not a full run)** | Migration 0019, uncommitted at the time (before `0ee0396`) | **23 of 23 passed** | Not recorded | **0** | **0** | **Reported, not logged.** Recorded 2026-12-07 at Kiko's request from the previous session's report. No log of the run was kept, and its exact date and the service objective are not on record.<br><br>It predates one later edit to that module: the one-open-request test now requires the refusal to come from that index (code review, 2026-12-07).<br><br>The module had 23 tests at `0ee0396`, which fits the report.<br><br>It is in this table so the number is on file somewhere. It is **not** the pre-merge full run the policy requires (§7). |
| **2026-12-07** | `0ee0396` (`po-write-claims`) | **240 passed, 6 skipped** | **26 min** (1,569 s) | **0** | **0** | **Clean.** Run from Kiko's laptop. The service objective was not read before the run.<br><br>**Superseded before the merge:** 0019 was amended afterwards on the same branch. It gained `write_attempts.po_write_id`, `finished_by`, a FAILED finish reason and the history index. So this run does not discharge the pre-merge run. The next row does.<br><br>**The first clean full run since 2026-11-11.** The link behaved differently from both 2026-11-18 rows, with no code change to the harness. That is one more data point for §8.5, not a finding. |
| **2026-12-07** | `4ff83f0` (`po-write-claims`, the amended 0019, before merging into `main`) | **240 passed, 6 skipped** | **27 min** (1,600 s) | **0** | **0** | **Clean. This is the pre-merge full run for migration 0019** (§7; CLAUDE.md, definition of done item 5).<br><br>**Both directions ran on the server.** 0019 adds a foreign key, two indexes and two CHECKs, so the downgrade had to run there as well as the upgrade. `test_schema.py`'s round trip and `test_0019_downgrade_refuses_an_open_write` both did. The downgrade drops the attempt link's foreign key, then the column, then the indexes and the table.<br><br>Run from Kiko's laptop, straight after the row above. The service objective was not read. |
| **2026-12-07** | `e480ac9` (`portability`, stacked on `approve-rework` at `c3b5289`: the combined tip, before merging both into `main`) | **274 passed, 6 skipped** | **33 min** (1,984 s) | **0** | **0** | **Clean. This is the pre-merge full run for both branches** (§7): the Approve rework's steps 2-3 (the worker, its claim renewal, the sweeper and the status endpoint, `c3b5289`) and the five portability items (`e480ac9`). Neither adds a migration, so head stays 0019. Merged into `main` fast-forward on this result, with one docs-only commit on top (decision 6, the unrecorded-writes SAS corrections and this row), which the run does not need to cover.<br><br>**Run from the main checkout, detached at `e480ac9`, not from the worktree.** `test_config`'s two real-certificate checks read `.env` from beside the code, and the worktree has none, so there they fail for want of the files, not on the code. Here they ran and passed.<br><br>Run from Kiko's laptop. The service objective was not read. Third clean full run in a row on 2026-12-07, after the two unclean 2026-11-18 runs. |

- **`pool_pre_ping` was NOT enabled for the 2026-11-11 run.** It was proposed, and the proposer never confirmed it was applied, so this was checked in the code rather than assumed:
  - every server engine the harness builds comes from `schema.connect(url)`, which is a bare `create_engine(url)` with no pool arguments, and SQLAlchemy's default is `pool_pre_ping=False`;
  - the string appears nowhere in the code or its git history;
  - the only mention is the CLAUDE.md gotcha added 2026-10-12, which ruled it out alongside statement retries. **Corrected 2026-11-11:** the replay reason given there applies to statement retries, not to `pool_pre_ping`, which tests a connection before any statement runs. The rule is now conditional. `pool_pre_ping` may be enabled only if its silent replacements are counted and printed beside the connection-retry count, since otherwise a run reports zero retries while connections are being swapped.

  So the clean run is **not** evidence for `pool_pre_ping`. No connection, pooling or retry code has changed since the test-level re-run landed on 2026-10-12 (`ab4079b`):
  - `dialect_target.py` is untouched since then;
  - the later `conftest.py` change (`5f0eae9`) isolates the unrecorded-writes file and the NetSuite client;
  - the later `schema.py` changes are table and migration definitions.

  So the improvement most likely came from outside the code: the link, the server, or the time of day. One clean run is one data point. It does not show the link is fixed. **Keep logging runs here.** A table of runs is what will tell an improved link from a lucky one.
- **The duration also moved.** §7 budgets about 30 minutes for a full run, and this one took 22 with no re-runs. Each re-run costs a test's whole duration again, so part of the usual 30 minutes is likely the re-runs themselves. That is an inference from this one run, not a measurement.

### 34. A line number is not an identity without its PO -- and a constraint can wait two months for the one input that trips it

**What happened.** On 2026-11-04 the Sandbox 2 rehearsal ingested the Inprotex SD-219 email (`msg-inprotex-001`: one workbook, six POs -- 1640, 1645, 1650, 1662, 1667, 1704). The whole email failed: `UNIQUE constraint failed: proposed_changes.shipment_id, proposed_changes.ns_line_id`. There was no shipment row and no proposals. The error sat in `messages.extraction_error` of `e2e-sb2-20261104-test.db`.

**The cause.** `ux_proposed_changes_one_line_per_shipment` was introduced by **migration 0004 on 2026-09-09**, keyed on (shipment_id, ns_line_id). It was meant to stop two changes in one shipment from selecting the same NetSuite line, so that the second write could not overwrite the first. But `ns_line_id` is the sublist line NUMBER, and **NetSuite numbers every PO's lines from 1**. Line 18 on PO 1662 and line 18 on PO 1667 are different lines, and the index called them one. A vendor email covering several POs is the normal case, not an edge case, so this would have failed routinely in production.

**The fix: migration 0017, 2026-11-09.** The index is now `ux_proposed_changes_one_line_per_po` on (shipment_po_id, ns_line_id), with the same `ns_line_id IS NOT NULL` filter.
- `shipment_po_id` is one PO in one shipment (`uq_shipment_pos_key`), so the guard 0004 intended is exactly this. Nothing it caught before is let through: the transport-mode double-assignment test still refuses two changes on one PO's line.
- Tested upgrade and downgrade on SQLite and on the Azure SQL test database. The downgrade refuses a database that now holds the same line number on two POs of one shipment: those rows cannot be represented under the old guard.
- Re-run the same day on a migrated copy of the failed run database (`e2e-sb2-20261104-rerun0017-test.db`, Sandbox 2 reads only):
  - all six POs resolved and ingested, 77 lines, every one matched to a NetSuite line;
  - line numbers 1-15 are shared by up to four of the six POs in that one email, so the old index could not have accepted it at any line;
  - 65 lines are PENDING_REVIEW (all increases), 9 are NO_CHANGE, and 3 are NEEDS_ATTENTION. The 3 are never-below-ordered refusals (§4), each one unit short. (Since 2026-11-11 the matcher proposes all three as the factory's final count. These stored rows predate that.)

**Why it never surfaced in two months.** Tripping it takes three conditions at once, in one email:
1. at least two POs;
2. both resolved to NetSuite, with matched target lines, because the `IS NOT NULL` filter exempts every untargeted row;
3. overlapping matched line numbers.

Everything before 2026-11-04 met at most two of these:
- **The tests.** `test_multi_po_document` has six POs but resolves only two, on lines 18 and 4. They are different numbers, and every other ingest test uses one PO.
- **The rerun10 corpus (2026-09-28)** has two multi-PO emails:
  - 1720/1721 matched lines 1-6 and 24-42, disjoint by coincidence;
  - 511/533 targeted no line at all, so the filter exempted every row.
  - 1624 and 1725 were single-PO emails.
- **Earlier Inprotex runs** used the mock client with only PO 1662 populated, so the other five POs never had a target line.

The SD-219 email was the first input to meet all three conditions, and it is also the most ordinary email in the corpus.

**The lesson.** A key column has to be unique within the scope the constraint claims, not only within the data it has met. Read the column's meaning before using it in a key: "`ns_line_id` -- NetSuite sublist `line` number" said "per PO" from the start. And a constraint guarded by a partial filter is tested only by inputs that pass the filter. The corpus had exercised "several POs" and "matched lines", but never both at once with overlapping numbers. **The regression test now builds that exact shape** (`test_two_pos_in_one_email_may_share_a_line_number`). Against HEAD's schema it fails with the production error verbatim.


## 9. How to recover when something breaks

| Symptom | Likely cause | What to do |
|---|---|---|
| NetSuite auth fails (`invalid_client`, `invalid_grant`) | Certificate/role mapping issue, or a sandbox refresh wiped the Integration record | See `NETSUITE-M2M-SETUP.md` troubleshooting table — sandbox refreshes wipe Integration records and cert mappings; redo Steps 1-5, the keypair itself stays valid |
| NetSuite write returns 400 with `USER_ERROR` text | Permission problem, not a generic bad request — NetSuite doesn't reliably use 403 for these | Check the role's permissions; don't assume it's a malformed request |
| Anthropic API calls fail or stop working | Key revoked/expired, or spend limit hit | Check console.anthropic.com under the Straight Down org, Settings -> API Keys and -> Billing |
| A vendor's file produces low-confidence or no extraction | New/unfamiliar layout, or a corrupted/encrypted file | Check the flagged reason in the output — the system is designed to flag rather than guess, so a flag here is expected behavior, not necessarily a bug |
| Every review page says "N changes reached (or may have reached) NetSuite, but the tool couldn't record them" | A write landed, or timed out after sending, and its `write_attempts` row could not be written, usually the database link dropping mid-record. The entries are in the unrecorded-writes record (`PO_AGENT_UNRECORDED_WRITES`: a file, default `~/.po-agent/unrecorded-writes.jsonl`, or in hosting an https append-blob URL with a SAS), with a CRITICAL log line for each | Check each listed line in NetSuite against the entry's `new_quantity`. **Do not re-approve or retry it**: the retry is refused as "already shows". ALREADY_PRESENT (§11 decision 2) settles a line only when an EARLIER attempt of the same proposal, for exactly that value, is on record in `write_attempts`, and the attempt in the file is the one whose row is missing. If such an earlier attempt exists, retrying settles the line as ALREADY_PRESENT and is safe; if not, the retry is refused as "already shows". The file entry is not a substitute for a row, and a row must never be hand-inserted to make one qualify. A line no retry can settle has its next slip flagged DISPUTED, which is safe, and is resolved there, by a person, against NetSuite. Archive the file once every entry is dealt with; the banner goes with it. For an append blob, copy it aside, then delete it in the portal: the app's SAS deliberately cannot delete (it carries add, create and read only), so the tool never erases its own record |
| Every review page says "N emails couldn't be read, so their shipments aren't in this list" | The poller found an attachment it cannot read as a file, usually a forwarded email attached inside the email (an item attachment, .eml/.msg), sometimes a cloud link. The message is recorded as unprocessable (`messages.unprocessable_reason`, migration 0018; §6 item 33). None of it was taken in, and it is never retried | Ask the sender for the documents as ordinary attachments. When they arrive they are a new message and are processed normally. Then clear the old one: `python poller.py --db <url> --resolve-unprocessable <id> --by <name> --note <what was done>`. The id is in the banner's Details, or run `--list-unprocessable`. Clearing records who and why in `audit_log` and keeps the reason; only the banner goes. **Do not clear one whose documents have not arrived some other way:** that shipment is in no queue |
| Nothing has run in a while and you're not sure if it's broken or just quiet | No monitoring exists yet (this is flagged in the build plan as a hard requirement before production) | Currently must be checked manually — this is exactly the gap Phase 4's monitoring work is meant to close |

## 10. Access and ownership inventory

| What | Where | Who has it |
|---|---|---|
| NetSuite sandbox admin access | NetSuite `1321665-sb2` | Kiko, plus whoever has admin in that account |
| NetSuite "PO Update Automation (M2M)" role | Attached to Kiko's own employee record | Kiko only — see §6 item 6 |
| Anthropic Console org | console.anthropic.com | Whoever set up the Straight Down org — confirm who has admin/billing access |
| Azure subscription | Not yet used by this project | Brandon (assumed) — confirm before Phase 2 infrastructure work starts |
| This project's code and docs | `PO Agent` OneDrive folder | Anyone with folder access |
| Private key / API key | Kiko's local machine only, outside the synced folder | Kiko only — this is the single point of failure described in §6 item 6 |

## 11. What's left to build

See `PO-Update-Automation-Build-Plan.md` for full phase detail. **Restructured 2026-11-18.** This section used to say "Phase 4 — not started" directly above a list of Phase 4 decisions marked built. Both were true, of different things: the **decisions** of 2026-10-21 are made and mostly built, while **cutover** has not started. They are now separated.

### Decided and built

- **Phase 1: done.** The write-back test was re-run under the current seven-permission role (§6 item 27). The parsing and matching layer is validated live against **five** real vendors.
- **Phase 2: done.** Schema and migrations, `ingest.py`, and the mailbox intake job, which has:
  - a four-method Graph interface with a mock and a real client;
  - a content-addressed attachment store;
  - a watermark with overlap, and per-message failure isolation;
  - a separate extraction driver, `extract_pending.py`.

  Run against the live mailbox by hand on 2026-09-14 (§6 item 29) and 2026-11-18 (a dry run, then the September forwards re-run on current code, written up below). `.env` keeps `GRAPH_CLIENT=mock`, so live mail is read only when a single command sets `GRAPH_CLIENT=real`. Nothing polls on a schedule, because there is no hosting (below).
- **Phase 3: built (review UI v1 2026-09-30; Approve writes to NetSuite since 2026-11-02).** One gap remains: there is no picker for a line that matches several NetSuite lines (`NEEDS_RESOLUTION` / `NEEDS_ASSIGNMENT`). Those lines are left out of Approve, and §4 says what such a picker must apply. Its requirements are unusually complete but were scattered across **five** sources — the build plan, this runbook's §7, `PO-Update-Automation-Schema-Rationale.md`, `PO-Update-Automation-Architecture.md`, and several docstrings. **Consolidated 2026-09-16 into `PO-Update-Automation-Phase3-Requirements.md`**, which indexes all eleven and cites each back to its source; those sources stay authoritative. **Paula ruled on the last four open questions on 2026-09-16** (§6 item 30), so nothing in it is now pending a decision — the approval unit is per PO, partial failures retry per line, Paula is the sole approver, and multi-batch quantities accumulate. Only the fourth needed code. **The per-PO approval unit stands.** A 2026-10-21 decision to move to per-line approval was itself superseded on 2026-11-02 (Phase 4 decision 5 below); lines that can't be changed are left out of Approve instead. **Review UI v1 built 2026-09-30** (`review_app/`, local FastAPI on 127.0.0.1, no auth): the queue, the per-PO page, Approve / Reject per PO, and source documents served only through a proposal. A PO with no open NetSuite line when its slip was processed never appears to the reviewer; `/no-action` lists them for diagnosis, reachable by URL only and linked from nowhere (the setting that put them back in the queue was removed 2026-09-30). Every reviewer-facing message says whether anything is needed and what; internal detail sits behind a collapsed Details toggle, and `test_no_internal_detail_outside_the_details_toggle` enforces it. **Approve writes to NetSuite since 2026-11-02:** until 2026-12-07 it recorded the verdicts, called `write_path.write_po_batch` (one PATCH per PO; Phase 4 decision 2 below) while she waited, and showed a result page. Since 2026-12-07 it records a write request and returns at once, a worker thread writes, and the result page polls; the package imports nothing from the write side (tested). Lines that can't be changed -- blocked, or needing a choice between NetSuite lines (NEEDS_RESOLUTION / NEEDS_ASSIGNMENT, for which there is still no picker) -- are left out of Approve and listed, instead of disabling it or refusing the page. A PRE_EXISTING_RECEIPT line never asks for a total (2026-10-21): one whose figures all agree is hidden from the reviewer and listed on `/no-action`, and a PO with nothing else left to decide is parked there too; one whose figures disagree blocks Approve with the figures stated, and is fixed in NetSuite. Run: `set PO_AGENT_REVIEWER=<name>` then `.venv\Scripts\python serve_review.py --db sqlite:///<db>` to review with writes, or `python -m review_app --db ...` to view only.
- **The Phase 4 decisions (Kiko, 2026-10-21): made, and four of six settled.** Decisions 2, 3 and 6 are built, and 5 is superseded (approval stays per PO). **Not built:**
  - decision 1, the daily digest email, which is blocked on Graph `Mail.Send`;
  - decision 4, the reject reason picker, which needs a migration.

  Each decision is set out in full under "Phase 4 decisions" below.
- **Rehearsed end to end on Sandbox 2, 2026-11-09:** email, ingest, review app, Approve, batch PATCH and closing re-read, then confirmed independently (below).

### Not started: production cutover

**Cutover has not started** (build plan Phase 4). Specifically:
- **No hosting.** Azure SQL exists (§5), but Azure Functions and Key Vault are not provisioned. Every run is started by hand on Kiko's laptop: the poll, the extraction and the review app.
- **No monitoring or alerting** (build plan Phase 4 item 8).
- **Production NetSuite has been read and never written to.** Two things stop a production write today:
  - the production role's Purchase Order permission is View, as reported on 2026-10-21 and not re-read since (§12 items 5 and 6);
  - `write_path` refuses a production account unless `PO_AGENT_ALLOW_PRODUCTION_WRITES` names it, and that variable is not set in `.env`.
- **No sign-in on the review app.** The reviewer recorded on an approval is an unauthenticated label from `PO_AGENT_REVIEWER`. A sign-in that establishes who approved is a cutover prerequisite (§12 item 8; decision 2).
- **The hosting plan is drafted, not built:** `PO-Update-Automation-Deployment-Plan.md` (2026-11-18). It covers a Function App on Flex Consumption, the poller on a timer, and the review app behind Entra sign-in. It carries the code changes, the configuration map, the item 8 identity design, and what still needs checking in the portal.
- **The §12 checklist has one of its eight items ticked.** Item 4, re-reading every affected PO from production before anything is approved for real, is the gate. Sandbox 2's figures are known to disagree with production's (§8 lesson 31).
- **Three production re-verification items** (tranId, colour resolution and the size vocabulary; build plan Phase 4 items 3-5) share one shape: §8 lesson 16.

Cutover follows the checklist in §12.

### Phase 4 decisions (Kiko, 2026-10-21)

Decided, not proposed. **Built 2026-11-02: decision 2 (writes while she waits, one batch PATCH per PO, wired to Approve; since 2026-12-07 the write runs in a worker thread and the result page polls) and decision 3 (no undo; a result page with previous -> new that stays reachable from the PO). Built 2026-11-09: decision 6 (Reject confirms what it covers). Decision 5 is superseded: approval stays per PO (below). Decisions 1 and 4 are not built.** Where a decision reverses an earlier recorded ruling or collides with an existing guard, that is named under it, so whoever builds it changes the old rule on purpose rather than tripping over it.

**1. Notification is a once-daily email digest to the approver, sent when changes are waiting.**
- **Blocked** on the Graph `Mail.Send` application permission, requested on **2026-10-21**, to be scoped to the shared `shipments@` mailbox by application access policy. When it lands, prove the scoping by observation, as was done for `Mail.Read` (`scripts/probe_graph_auth.py` is refused on a second mailbox), not from the policy's configuration. Note that the existing `Mail.Read` scoping uses **RBAC for Applications** (§6 item 11), not an application access policy; confirm which mechanism the `Mail.Send` grant actually uses.
- **Until it lands there is no notification.** The approver checks the screen herself.
- **Reasoning:** none was stated beyond the blocker when this was decided. Record it here when it is.
- **Supersedes** the architecture doc's "confirms success/failure back to Paula -- email or Teams" and the build plan's Phase 3 "confirmation notification on success/failure". Success and failure are now shown on screen at the moment of approval (decision 2); email carries only the waiting-changes digest.

**2. Writes start at once, and she sees each line's outcome before she leaves.** *As decided on 2026-10-21, and as built until 2026-12-07:* Approve pushed to NetSuite synchronously and showed a per-line result -- **written, refused, or failed** -- before the page returned. *Amended 2026-11-30 and changed in the code on 2026-12-07* (both below): the outcome now reaches her by polling, not in the Approve response. Writes are still not queued for a later run.
- **AMENDED 2026-11-30 (Kiko), for the hosted app.** She still sees each line's outcome before she leaves, but it reaches her by polling, not in the Approve response. Approve returns immediately with a result page, and the write proceeds. The page polls a short status endpoint until the outcome is known, so no single connection lasts more than a second or two.
  - **Why.** On Flex, Azure's front end cut HTTP responses at 240 s, observed four times. Separately, two 60-second responses never reached the client at all, with no explanation established. All eleven invocations measured ran to completion anyway. So the risk is a response that does not arrive, not a write that runs too long. A deadline inside the write would not have fixed that (`PO-Update-Automation-Deployment-Plan.md` §6.2).
  - **Unchanged:** writes start at once and are not queued for a later run; one batch PATCH per PO; the reasoning below; decision 3's result page. If the write is handed to a queue-triggered function to keep it running after Approve answers, that function starts within seconds. It is a mechanism, not a later run.
  - **New requirements it brings** (Deployment Plan §6.2): a durable "write in progress" marker that suppresses "send again" while a write runs, and a per-PO claim or message-derived idempotency keys so that two writes for one PO never run at once. Today a fresh key is minted for every PATCH request, so a derived key has to be per request, not per run. The marker is written in the same transaction as the verdicts. A background write that raises must also still reach the reviewer, and a lost Approve response must lead back to the result page, not to a second approval.
  - **It confirms the write path's safety design; it does not change it.** The idempotency key, the re-read before writing, `write_attempts` and ALREADY_PRESENT exist because a write can land while the caller never learns of it. That is now observed behaviour on this platform, not a precaution.
  - **Built 2026-12-07 (Kiko; Deployment Plan §9 step 2), locally.** Hosting is not.
    - **Approve** records the verdicts and the write-started marker (a `po_writes` row, migration 0019) in ONE transaction. The request is **unclaimed**: `claimed_at` NULL means no worker has it yet. It then hands the request to the dispatcher and returns the result page without waiting.
    - **The worker** (`write_worker.run_request`):
      - it runs in a thread started by `write_worker.dispatch`, never FastAPI's `BackgroundTasks`;
      - it takes the claim with the conditional UPDATE, runs `write_po_batch` under it (each attempt row names the request), renews the claim while the write runs, and finishes the request COMPLETED, fenced on its token;
      - a write that raises is logged at ERROR, and its claim is let go at once.
    - **The sweeper** (`write_worker.sweep_once`, every minute) does three things:
      - it hands on a lost dispatch (unclaimed past the dispatch threshold) and an expired claim, while under three claims;
      - at three claims it finishes the request FAILED, logs it at ERROR, and stops;
      - the page then says the write was attempted three times, has stopped, and nothing more will happen automatically.
    - **Every "now" is the database's clock**, inside the statement (`write_requests.py`; CLAUDE.md gotchas).
    - **The result page** polls `/po/{id}/status`, rebuilt from `po_writes` and `write_attempts`: in progress, done, refused or failed, FAILED included. **Not started** never wears in progress's look or wording.
    - **Send again** re-dispatches the open request, or after FAILED opens a new one. It and "leave as they are" are refused while a write runs.
    - **A repeated Approve** leads back to the result page, never to a second approval.
    - **To run it with writes:** `serve_review.py`. It wires the dispatcher and the sweeper from outside `review_app`, which may import neither. `python -m review_app` is view only. The sentence at the head of this decision described the app until 2026-12-07.
- **Why:** one approver and low volume, so there is nothing to queue; and the re-read-before-write guard (the write path re-reads each line and refuses one that has closed since processing; CLAUDE.md gotchas) only helps if she is there to be told what it refused.
- **One batch PATCH per PO, not one request per line** (Kiko, 2026-11-02, from the measurements below). About 7 s per PATCH regardless of line count and about 2 s per full PO read, so about **11 s for a PO of any size** (read, PATCH, read). Written line by line it would be about 9 s a line, **about 6 minutes for a 40-line PO**.
- **The sequence:**
  1. Re-read the PO.
  2. Exclude blocked lines, and any line the re-read refuses: closed, not open, gone, or edited since the proposal.
  3. Send **one** PATCH carrying every remaining changed line.
  4. **Re-read the PO again and report what actually landed**, line by line. Never infer success from the 204.
- **On a 400:** NetSuite rejects the **whole** batch, applies nothing, and names the offending line in the error path (`o:errorPath`, e.g. `item.items[?(@.line==3)]`), all in under a second. Drop that line, record it as failed with NetSuite's message, and resend the rest. **Fall back to per-line writes only if the error names no line.** This satisfies the 2026-09-16 partial-failure ruling (below): the lines that can be written stand, and the failing one is handled on its own.
- **Timeouts:** a 60-second timeout occurred on roughly **1 request in 15** on 2026-11-02. It hit production reads as well as sandbox writes, so it is a NetSuite or network characteristic, not a sandbox one.
  - The client's retries reuse the idempotency key (`_request` keeps the caller's headers).
  - A timed-out attempt may still have landed. The closing re-read is what establishes the truth.
  - **The screen must show progress and a timeout message**, never appear frozen. A whole PO can legitimately take over a minute when one request times out.
- **Built 2026-11-02, and wired to the review app's Approve the same day:** `write_path.write_po_batch(engine, shipment_po_id, *, client=None, now=None)`, the review app's one entry point. The pinned signature in `test_review_app_never_imports_netsuite_client` was moved to it deliberately; the per-line `write_approved_quantity` became its internal fallback and is now among the imports the test refuses.
  - The per-line refusals are shared (`_reread_refusal`), so a line is refused in the same words either way.
  - One PATCH goes through `NetSuiteClient.update_po_lines`, quantity only per line.
  - A `write_attempts` row per line, all lines of one request sharing its idempotency key.
  - After a 204 **and** after a timeout, the closing re-read decides each line: the line holding the value just sent is WRITTEN, anything else FAILED.
  - A 400 naming lines records each named line REFUSED, with what was sent for it and NetSuite's sentence about it. All the lines one response names are dropped together, then the rest is resent, capped at `MAX_BATCH_REQUESTS = 3`. A 400 naming no line falls back to the per-line helper. A permission refusal fails every line, with no resend. **So does a 401 whose token refresh failed** (`NetSuiteAuthError`, classified PERMISSION since 2026-11-04, Kiko): NetSuite applied nothing on that try, so there is no closing re-read and it can never justify ALREADY_PRESENT. A 401 that survives a *successful* refresh was already a permission refusal. **Except when an earlier try of the same request may have landed** (`netsuite_client.request_may_have_applied`: it timed out or dropped after sending, or got a 5xx). A final 401, 403 or 400 speaks for the last try only, so that request is treated as unconfirmed, the closing re-read decides, and the attempt is recorded TRANSIENT. Otherwise a write that landed would be recorded "nothing was changed" and the line stranded (caught in review, 2026-11-04).
    **Two consequences, accepted deliberately and open to revisiting:**
    - A 400 that follows a timed-out try no longer drops the lines it names and resends the rest. The whole request goes to the closing re-read; lines that did not land are recorded TRANSIENT and wait for "send again", where a clean 400 is then dropped as REFUSED in the usual way.
    - Those TRANSIENT rows carry what was sent. If someone later types exactly the approved figure into such a line by hand, a retry settles it as ALREADY_PRESENT, though the 400 may mean the tool's request never applied. It takes a timeout, then a 400, then that exact hand entry. The alternative, excluding any row whose final answer was a 4xx from the guard, would instead strand a write that landed on the timed-out try. The RUNBOOK's standing preference is to not credit what can't be proven, so this is the one to revisit first if it is ever seen.
  - **A line already at its approved figure is not sent** (Kiko, 2026-11-04; migration 0016). If the opening re-read finds it unchanged since the proposal and equal to the approved figure, compared as numbers, it is recorded CONFIRMED with nothing sent. It is never a write and never shown as "5 → 5" under Written. It settles the line (WRITTEN) and counts as the accumulation base, the same way ALREADY_PRESENT does. A PO whose lines are all confirmed sends no PATCH.
  - **A refusal before NetSuite is contacted is recorded in `audit_log`** as `QUANTITY_WRITE_NOT_SENT`, with its reason (Kiko, 2026-11-04): no live connection, production writes off, or a database precondition. It gets no `write_attempts` row, because that table holds attempts that reached NetSuite, and the line stays APPROVED and sendable. The result page reads the reason from the audit, so a restart no longer turns it into "approved, but not sent yet".
  - The closing read is tried `CLOSING_READ_ATTEMPTS = 2` times, each already retried by the client on a timeout. If it never answers, every sent line is recorded FAILED with "check the line in NetSuite before trying again". It is never inferred from the 204.
  - **A recording failure is surfaced, not only returned** (2026-11-02). If writing a line's `write_attempts` row fails, the line's result says so, a CRITICAL or ERROR line is logged, an entry goes to the unrecorded-writes file, and the review queue shows a banner while a write that reached NetSuite is listed. Recovery is in §9. **The writer and the review app must see the same file**: run them as the same user, or set `PO_AGENT_UNRECORDED_WRITES` for both in the hosting configuration, or the banner never shows. In hosting it is an append blob (2026-12-07, `config.append_unrecorded_write`), so every instance appends to and reads one record; its SAS carries add, create and read, never delete or write-over. This catch is also what hid a dropped SQL Server connection in `test_the_closing_read_is_retried_before_giving_up` on 2026-11-02. Tests now re-raise a swallowed recording failure (`test_write_path.guarded`), so the harness re-runs a link drop instead of reporting it as an assertion.
  - **DECIDED 2026-11-02 (Kiko): the dead end is closed by a third outcome, ALREADY_PRESENT** (migration 0015).
    - **The dead end it closes:** a line that did land but was recorded FAILED (a closing read that never answered, or the per-line path after a timeout) was refused on every retry as "already shows". It stayed WRITE_FAILED for good, and the next slip on it was flagged DISPUTED.
    - **What happens now:** a retry whose re-read finds the line holding exactly what an earlier, unconfirmed attempt of the SAME proposal sent records ALREADY_PRESENT. That means "the line holds the intended value; the tool cannot prove it made the change". It is not SUCCESS and not FAILED.
    - **What it settles:** the line goes to WRITTEN, `ingest._line_history` counts it as the accumulation base, and the next slip accumulates onto it rather than being flagged DISPUTED.
    - **What says which outcome it was:** the audit event is `QUANTITY_WRITE_ALREADY_PRESENT`, and the per-line result message says the change is unproven.
  - **The guard is narrow, and a matching value alone never qualifies** (`write_path._proven_earlier_attempt`). All of these must hold:
    - the line is open and not closed;
    - it has moved off the proposal's base onto exactly the approved value;
    - a `write_attempts` row exists for the same `change_id` that sent exactly that value;
    - that row **failed after the request was sent** (narrowed 2026-11-04, Kiko). Precisely: outcome FAILED, with a non-empty `payload_json`. The write path records the payload only when the client could not rule out that the PATCH reached NetSuite. `netsuite_client.request_was_sent` is False -- and the payload recorded is `{}` -- when, on every try, the failure came before a connection to NetSuite was established:
      - a local error: mock mode, no configuration, no access token, a payload `normalize_line_fields` refused, an empty batch, resolving the PO number;
      - a connect-phase failure: a connect timeout, a DNS failure, a refused connection.

      Anything not ruled out counts as sent: NetSuite answered with any status, a read timed out, the connection dropped after it was made, TLS failed. The batch also skips its closing re-read after a request that was never sent, so a value someone else typed meanwhile is not credited to the tool as SUCCESS.

    A 400 (VALIDATION), a permission refusal, a REFUSED row, an attempt that sent nothing (a local error or a connection that was never made included), an attempt aimed at another PO or line, or a row from another proposal on the same line never qualifies. Someone typing the same number by hand, with no such attempt on record, is still refused as "already shows". **Deliberately kept:** a 204 whose closing re-read disagreed (FAILED/OTHER with the payload). NetSuite said it accepted the write, which is stronger evidence that it landed than a timeout, not weaker. Tests: `test_a_request_that_never_left_is_not_evidence`, `test_client_offline.py::test_request_was_sent_is_precise`, and the 204 case in `test_already_present_is_guarded_narrowly`.
  - **The ambiguity accepted:** an attempt can time out without landing, and someone can then type the same number by hand. The retry records ALREADY_PRESENT, and its message credits the earlier attempt. The tool cannot tell those two cases apart. That is the meaning of "cannot prove it made the change", and it is why the outcome is never SUCCESS. Tests: `test_already_present_is_guarded_narrowly`, `test_the_batch_settles_an_already_present_line_without_sending_it`, and the retry half of `test_a_failed_write_is_retried_per_line`.
  - Tests: `test_write_path.py` (clean batch, refused lines left out, a bad line dropped and resent, the cap, the no-line fallback, a timeout that landed and one that did not, a closing read that disagrees with a 204, permission, production, an empty PO) and `test_client_offline.py::test_batch_payload_shape`.
- **The evidence (2026-11-02, sandbox PO 1662 / internal id 8489541, 41 lines; scratch scripts, nothing committed):**

  | Request | Measured |
  |---|---|
  | Single-line PATCH, 10 runs (5 write + 5 revert of line 18) | 6.90, 7.21, 7.11, 7.11, 7.16, 7.07, 7.29, 7.56, 8.20, 10.15 s (median about 7.2) |
  | Same, earlier in the day | 31 s once (the outlier); one revert attempt timed out at 60 s and its retry succeeded |
  | Three-line PATCH (lines 1-3) | 8.51 s write, 7.71 s revert; all three changed, no other line moved (all 41 compared) |
  | Full PO read (`GET ?expandSubResources=true`) | 1.71-3.93 s normally; once 8.70 s; once a 60.01 s timeout, retry 2.30 s |
  | Batch with a nonexistent line 9999 | `400 USER_ERROR`, path `item.items[?(@.line==9999)]`, 0.87 s, **nothing applied** |
  | Batch with a non-numeric quantity on line 3 | `400 INVALID_VALUE`, path `item.items[?(@.line==3)]`, 0.84 s, **nothing applied** |
  | Production read of PO 1662 (account 1321665, GET only, enforced in code) | 60.01 s timeout, retry 2.50 s |

  Timeouts: 3 in about 45 sandbox requests that day, plus the production read. One production sample cannot show production is faster than sandbox. Its quick answer (2.5 s) matches sandbox's.
- **Holds unchanged:** the partial-failure ruling (Paula, 2026-09-16; Phase 3 requirements §7). Successes stand, each failure is reported with its reason and retried per line, with no rollback. With no background run, a retry is one she triggers from the screen.
- **Requires the "review app must not import the NetSuite client" rule to be NARROWED, not removed** (Kiko, 2026-10-21). Today the app must never import `netsuite_client` (or `matcher`/`ingest`), and `test_review_app_never_imports_netsuite_client` fails if it does. Under this decision the app may call **one write function with a defined signature, and nothing else** from the write side. `test_review_app_never_imports_netsuite_client` is **rewritten to enforce exactly that**: the one permitted call is allowed, and any other import or use of the client, matcher or ingest still fails. Deleting the test, or loosening it to "imports allowed", does not satisfy this decision.
- **Built 2026-11-02, now the batch's per-line fallback:** `write_path.write_approved_quantity(engine, change_id, *, client=None, now=None)`. Per line it re-reads the line from NetSuite; refuses a line that is closed, not open, gone, or whose quantity no longer equals the proposal's `current_quantity` (someone else's edit); sends `quantity` and nothing else (no date field, `expectedReceiptDate` included; Kiko, 2026-11-02); and records every attempt that reached NetSuite in `write_attempts` as SUCCESS, ALREADY_PRESENT (migration 0015), CONFIRMED (migration 0016), REFUSED or FAILED, with the re-read value in `previous_quantity` (migration 0014). Refusals and NetSuite errors are returned as a displayable per-line result, never raised; a write NetSuite accepted but the database could not record comes back as `WRITTEN_NOT_RECORDED`. Two calls racing on one line cannot drop a real write from the accumulation base. A production account is refused unless `PO_AGENT_ALLOW_PRODUCTION_WRITES` names it (§12 item 5). A refusal or failure leaves the line WRITE_FAILED, retryable without re-approval. The import rule is narrowed as above: `test_review_app_never_imports_netsuite_client` pins the import, the call's keywords and the signature. Tests: `test_write_path.py`, run on SQLite and on the Azure SQL test database.
- **Settled 2026-11-02:** the receipt date was removed from Approve, so no new line carries a date scope. An older row that does is written to WRITTEN on a successful quantity write, and its date is left unused (§4, "The receipt-date columns are unused").
- **The approval record is not yet trustworthy** (Kiko, 2026-11-18). This decision makes Approve write to NetSuite, so who clicked it now matters as much as what was written. Today neither system can show who it was:
  - **The review app has no login.** `verdict_by`, and the actor on the approval's audit events, is whatever `PO_AGENT_REVIEWER` was set to when the app started. It is an unauthenticated label, not an identity.
  - **NetSuite attributes the write to the integration's employee record**, not to the approver. Observed in Sandbox 2 on 2026-11-18: the system note on PO 1640 line 91 names Kiko Barroso, with role PO Update and context REST Web Services (§12 item 7).

  **A sign-in that establishes the reviewer's identity is therefore a cutover prerequisite, not a convenience of hosting the app:** §12 item 8, which says what "done" means. Until it lands, an approval recorded by this tool says what was approved and when, but not, verifiably, by whom.

**3. No undo button.** The previous quantity is stored and shown in the line's history. A reversal is done by editing the PO in NetSuite directly, and the screen tells her what the value was before.
- **Why:** an undo is a second write to NetSuite based on a value the tool believes was there, which is riskier than the first write.
- **Consistent with** "no rollback" (Phase 3 requirements §7, 2026-09-16).
- **"The value before" means the value the write path re-read immediately before its PATCH**, not the proposal-time `current_quantity`, which can be days stale by the time she approves. **One exception:** an ALREADY_PRESENT line's re-read IS the new value, so its result shows the proposal-time quantity as the before. That is what the line held before the tool's earlier attempt.
- **Built 2026-11-02:** `/po/{id}/result`, rebuilt from `write_attempts` and the audit log on every load, so it survives a refresh and is linked from the PO page afterwards.
  - Every line is shown as "line 18: 44 → 52", grouped by outcome:
    - written;
    - already present (its own group, never merged with written);
    - confirmed: NetSuite already held the approved figure, so nothing was sent (its own group, never a write; 2026-11-04);
    - refused, with its reason;
    - failed, with what went wrong;
    - approved but not sent;
    - left out (can't be changed here);
    - no change needed;
    - rejected.
  - It carries the sentence on reversing a change in NetSuite, and a "send the unwritten lines again" button (a per-line retry with no re-approval, per the 2026-09-16 partial-failure ruling).
  - While the write runs, the page shows what is happening, and says more at 20 s and 75 s. A write is about 11 s, and minutes when NetSuite times out.
  - **A failed write never drops out of sight.** A PO with an approved line not yet written stays in the queue, with a status saying so, and its PO page links to the result. Send-again offers only the lines worth retrying, not refused ones (closed, edited in NetSuite, rejected by NetSuite), because those are refused again on every try.
  - **"Leave the unwritten lines as they are"** is the way out for those lines. It takes APPROVED / WRITE_FAILED to DISCARDED, a legal HUMAN transition, records `WRITE_GIVEN_UP` against the reviewer, sends nothing, and lets the PO leave the queue.

**4. Reject asks why.** She chooses one of three reasons -- **the tool read this wrong**, **the document is wrong**, or **correct, but don't change the PO** -- plus an optional note.
- **Why:** the three need different follow-ups, and the first is the only feedback available on extraction quality.
- **Differs from today:** Reject currently requires a free-text reason (1-1,000 characters, stored in `human_verdict_note`). Under this decision the note becomes optional.
- **Requires a migration adding a reject-reason column** (Kiko, 2026-10-21). No such column exists. The migration is **tested upgrade and downgrade on both SQLite and SQL Server**, not only in the direction or on the dialect the suite defaults to (CLAUDE.md, definition of done item 5; `test_migration_round_trip` under `--mssql`).

**5. ~~Approval is per line, with every line ticked by default.~~ SUPERSEDED 2026-11-02 (Kiko): approval stays per PO, per Paula's 2026-09-16 ruling, with no per-line ticks.** The problem this decision existed for -- one blocked line holding up the whole PO -- is solved instead by LEAVING OUT the lines that can't be changed: Approve covers the rest, its button says how many lines change in NetSuite, how many are approved as they are, and how many are left out ("Approve: 20 lines change in NetSuite, 2 stay as they are — 6 can't be changed"; counted separately since 2026-11-04, because one total implied every approved line changes), and the left-out lines stay on the PO, undecided, to reject or fix in NetSuite. Kept below for the record. One doubtful line must not block the rest of the PO.
- **Why:** as stated: a single doubtful line should not hold up the lines that are fine.
- **Reverses Paula's confirmed ruling of 2026-09-16, "per PO"** (Phase 3 requirements §6). The recorded reasoning she agreed with was that per-line approval is "118 separate acts" for one morning's mail. All-ticked-by-default keeps the common case at one click per PO, which meets that objection, but it is still a change to a ruling she confirmed and is recorded here as Kiko's decision.
- **Behaviour as checked in code on 2026-10-21 -- historical; the two blocking bullets below are no longer true since 2026-11-02:**
  - **One Approve per PO.** It records `ACCEPTED` on every line it covers (all approvable lines and no-change lines on the page). There are no per-line ticks; she cannot leave a line out.
  - **A flagged line that has a proposed quantity does not block.** It is approved along with the rest, labelled "Check, then approve with the PO".
  - **A blocked line does block: one blocked line disables Approve for the whole PO.** Lines are blocked when there is no open NetSuite line to write to, nothing is proposed (receipt figures disagree, `DISPUTED`, no quantity on the slip), or manual entry is required. Her only action is then to reject the whole PO.
  - **A line needing a choice between NetSuite lines** (`NEEDS_RESOLUTION`, `NEEDS_ASSIGNMENT`) refuses the whole PO page, so nothing on that PO can be approved or rejected in the app.
  - **Reject is per PO** and records `REJECTED` on every undecided line shown.
  - Lines already received with every figure agreeing are left out of both. That is a change of 2026-10-21, not yet committed when this was recorded; it is unaffected by this decision.
- **So the case this decision exists for is real today:** one blocked line holds up every approvable line on its PO.

**6. Reject confirms what it covers before it goes through** (Kiko, 2026-11-09; built the same day). **Rejection stays per PO**: this adds a confirmation step to the existing flow, not a new flow. Before it, nothing recorded this, and a Reject discarded every undecided line on the PO with no statement of how many, or that some of them were changes Approve would have made.
- **What she sees.** The first POST of the Reject form records nothing and shows a confirmation that names the reach, repeats her reason, and offers "Yes, reject this PO" or "No, go back to the PO". For example: "This rejects all 8 lines on this PO, including 4 that would have been updated in NetSuite." The wording covers one line, two lines ("both lines"), none changing ("None of them would have changed anything in NetSuite"), and only some lines still undecided ("the 5 lines on this PO still waiting for a decision").
- **The counts come from the code that acts on them.** "Lines" is `PoView.awaiting`, the exact set `data.reject` discards. "Would have been updated" is `PoView.changing`, the count the Approve button uses, so the confirmation, the button and the write cannot disagree.
- **Guards hold at both steps.** The page token, a reason (blank is refused before the confirmation is shown) and the page fingerprint are checked at the first step and again on confirming. A PO that changed between the two is refused: reload and decide again.
- **Where:** `review_app/app.py` (the `confirmed` field), `review_app/data.reject_preview`, `review_app/wording.reject_confirmation`, and `templates/reject_confirm.html`. Server-side, so it works without JavaScript and is tested end to end (`test_reject_confirms_what_it_covers_first`).
- **Does not change decision 4.** Reject still requires a free-text reason. The three-reason picker is not built.

### End-to-end rehearsal against Sandbox 2 (Kiko, 2026-11-09) -- evidence for the cutover decision

**The first time the whole path ran with a human click and real NetSuite writes:** email → ingest → review app → Approve → batch PATCH → closing re-read → confirmed independently in NetSuite. All against **Sandbox 2 (`1321665-sb2`)**, never production.

**Set-up.**
- **Run database:** `~/po-agent-runs/e2e-sb2-20261104-rerun0017-test.db`, the Inprotex SD-219 email (`msg-inprotex-001`, six POs, 77 lines) re-ingested after migration 0017 (§8 lesson 34).
- **Checked before starting:**
  - `NetSuiteConfig.from_env()` resolved to `1321665-sb2` (`is_sandbox` true, record API on the sb2 host);
  - `PO_AGENT_ALLOW_PRODUCTION_WRITES` was unset;
  - `write_path._account_refusal` allowed the sandbox;
  - the database was at 0017 with no verdicts and no write attempts.
- **Review app:** `python -m review_app --db sqlite:///...rerun0017-test.db`, reviewer `Kiko`, on 127.0.0.1:8000.

**What was approved -- by Kiko, in the review app, one click per PO:**

| PO (internal id) | Approved at (UTC) | NetSuite lines written |
|---|---|---|
| 1640 (8408234) | 2026-11-09 21:48:24 | 91-102, 12 lines, one PATCH |
| 1667 (8507780) | 2026-11-09 21:51:50 | 7-11, 5 lines, one PATCH |

Each PO's PATCH carried one idempotency key, shared by all its lines' `write_attempts` rows; they are in the run database, not here. The credential scan (`test_no_credentials_in_tracked_files`) rightly treats any GUID in a tracked file as a possible tenant or client id.

**Before → after.** "Before" is the value the write path re-read immediately before its PATCH (`write_attempts.previous_quantity`). It equalled the figure recorded at ingest on every line.

| PO 1640 line | 91 | 92 | 93 | 94 | 95 | 96 | 97 | 98 | 99 | 100 | 101 | 102 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Item | W60118 BLK XS | BLK S | BLK M | BLK L | BLK XL | BLK 2X | W60118 IND XS | IND S | IND M | IND L | IND XL | IND 2X |
| Before | 60 | 261 | 344 | 282 | 216 | 37 | 102 | 258 | 331 | 269 | 168 | 72 |
| After | 61 | 265 | 347 | 286 | 219 | 39 | 103 | 260 | 335 | 274 | 171 | 73 |

| PO 1667 line | 7 | 8 | 9 | 10 | 11 |
|---|---|---|---|---|---|
| Item | W160036 TID XS | TID S | TID M | TID L | TID XL |
| Before | 9 | 19 | 35 | 29 | 8 |
| After | 11 | 21 | 38 | 30 | 9 |

All 17 are increases, all `FIRST_SHIPMENT`. Each was recorded `SUCCESS` with HTTP 204, the line moved to `WRITTEN`, and the audit log has 17 `REVIEW_APPROVED` (HUMAN, Kiko) and 17 `QUANTITY_WRITE_SUCCESS` rows. No refusal, failure or retry occurred, and the unrecorded-writes file was not touched.

**Confirmed directly in Sandbox 2 afterwards.** A separate GET-only read of both POs, not through the write path, with update methods disabled and any non-GET request refused, found every one of the 17 lines holding exactly its "after" figure, open, with nothing received. **What that read does NOT prove:** that no OTHER line on those POs moved. No full snapshot of either PO was taken before the write, so this rests on the PATCH payload carrying only the 17 lines. The 2026-11-02 measurement above (all 41 lines of PO 1662 compared after a three-line PATCH) is the evidence that NetSuite leaves unsent lines alone. Take a full before-snapshot in the production rehearsal.

**Not exercised here.** These paths are tested offline but were not seen live in this rehearsal:
- PO 1704 was opened but **not** approved. Its left-out below-ordered line, 15 (51 vs slip 50), was not written either.
- No line was left out of a PATCH that actually went out.
- No refusal, timeout or send-again occurred.

POs 1645, 1650, 1662 and 1704 remain undecided in that database.

**Bearing on cutover (§12).** This shows the mechanics of the approved path work end to end against a real NetSuite account. It does **not** discharge §12 item 4: every figure here is Sandbox 2, which disagrees with production (§8 lesson 31).

### Re-run of the September forwards on current code (Kiko, 2026-11-18): the pipeline runs on real documents, which says nothing about the quantities

**Why it was run.** The seven live messages had been ingested twice before: 2026-09-14 (§6 item 29) and 2026-09-28 (`rerun10.db`). Both runs used the code of their day, before these changes:
- receipts compared with the slip, never added to it (2026-10-21);
- quantity only, with no dates (2026-11-02);
- never below ordered (2026-11-09) and migration 0017;
- the factory's final count (2026-11-11).

The 2026-11-09 rehearsal used the mock client and the Inprotex email only. No run of the real forwards on current code was on record.

**Set-up.**
- **Run database:** a fresh `~/po-agent-runs/e2e-sb2-sept-20261118-test.db`, migrated to 0017.
- **Attachments:** in their own folder beside it.
- **NetSuite:** resolved to `1321665-sb2` (`is_sandbox` true) before ingesting. `PO_AGENT_ALLOW_PRODUCTION_WRITES` was unset.
- **Mail:** `GRAPH_CLIENT=real` was set for the one poll command only, so `.env` stayed `mock`.
- **Commands:** the poll, `poller.py --from-beginning`, then `extract_pending.py`.
- **Writes:** none. No verdict and no `write_attempts` row were recorded.
- **Checkpoint:** the local `po_agent.db` and its watermark were byte-identical before and after.

**What came in.**
- **7 messages, 0 poll errors, 0 extraction failures.** All 7 are marked extracted. They produced **4 shipments**:
  - the two forwards of the Symmetry 1720/1721 notice were skipped as duplicates before any model call (`INGEST_SKIPPED_DUPLICATE`), because the seeded "Shipment updates" email carries the same rollup and had already produced that shipment;
  - one message had no attachments.
- **30 attachments, which are 18 distinct files:**

  | Classified as | Files | What happened to them |
  |---|---|---|
  | Packing list | 6 | Symmetry rollup and carton detail, Tainan 1725, PL0730 (511/533), Inprotex SD-219, Legendz PL0801 |
  | Commercial invoice | 5 | Includes the two PO 1624 workbooks. Their packing sheets carry the per-size data, and the Clearance Invoice was used as 1624's main source (the file gate is per-size content, not type). |
  | Inspection report | 2 | Excluded permanently |
  | Other | 2 | 1624 interim footwear sheet, 1624 draft bill of lading |
  | Payment request | 1 | Excluded |
  | Unreadable | 2 | Two inline images, excluded by file signature |

- **Main sources:** the Symmetry covering sheet, the 1624 Clearance Invoice, PL0730 and Tainan.
- **Cross-checks:** the Symmetry carton detail agreed exactly, on 25 keys and 1,669 units. Inprotex and Legendz were in the seeded email, so they were held as cross-checks, were not compared (different POs), and none of their lines were proposed (§6 item 29).
- **Skipped sheets:** Tainan's hidden `REV` sheet, and an invoice sheet in each 1624 workbook.

**Lines.**
- **118 rows on 6 POs, all of which resolved**, `0001725` included.
- **All 118 matched a NetSuite line by style, colour and size.** 81 matched an open line that could be updated. 37 matched lines that are closed or no longer open: every line of POs 511 and 533.
- **51 proposals, all increases:**
  - 1720: 6;
  - 1721: 17;
  - 1725: 28. PO 1725 ships 865 against 800 ordered, over on every size (+8%).
- **28 lines need nothing,** because the slip agrees with NetSuite:
  - 26 on PO 1624: already received, every figure agreeing, so kept off the reviewer's page;
  - 2 on PO 1721.
- **39 flagged, with nothing proposed** (`NEEDS_ATTENTION`). The 37 closed-line rows still store the slip's raw figure in `proposed_quantity`, as a row with no target line does (§4), so count proposals by state, never by `proposed_quantity IS NOT NULL`, which gives 88.
  - **POs 511 and 533, all 37 lines:** the matching NetSuite line is closed (5) or no longer open (32). These are old POs, received or billed long ago.
  - **PO 1624, lines 5 and 6:** Sandbox 2 shows 44 and 22 ordered and received, against slip figures of 52 and 23.
    - **This is the case §8 lesson 31 is about, and against production these lines are still wrong, not resolved.**
    - Production holds 44 and 22 **ordered** but 52 and 23 **received**. The warehouse received what the slip says, and the line quantities were never raised to match. So the slip is right, and these are two genuinely under-stated lines.
    - In production the PO is fully billed and no line is open, so the tool could not write them there either.
- **Medium extraction confidence, cleared by proof (38 lines).** The extractor marked 38 of the 51 proposals medium confidence:
  - PO 1725's 28 lines, where the inseam was inferred from the recap block layout;
  - 10 lines of PO 1721, where the style number was carried down from the row above.

  On **all 38 the flag was cleared**: every field was proven from the carton grid (`confidence_discharge`; CLAUDE.md, the medium-confidence gotcha). So **none of the 38 is flagged on the review screen**; each shows as ready to approve, with the proof under Details. Only the stored `needs_review` column still reads 1, which is why a raw count of that column reads 38 "flagged" lines. It did, once, in this run's first report, and that was wrong.
- **16 rows removed on PO 1624:** the `By UPS` recap rows, which no carton in the document backs ("not shipment data"; carton backing).
  - That is **16 of 44 extracted lines (36%)**, over a third, so the escalation fired: it heads the shipment's warnings, and a `SHIPMENT_ROWS_LOST` audit event was written.
  - These are the UPS portion whose lines (production 29-44) carry hand-set receipt dates (§12 item 1).
  - **Working as designed, not an error.**

**Errors: none in the pipeline.** Everything above is a designed outcome: unreadable files excluded, sheets skipped, the escalation. Two faults were the operator's, both harmless:
- a report script crashed printing a Chinese filename to the console;
- a stray read-only `alembic current` ran without a target, and the migration guard refused it.

**Model usage:** about 151K input and 100K output tokens for extraction and cross-checks (`shipments`, `shipment_sources`). Classifier calls are not in those columns, and no dollar figure was computed.

**Against the 2026-09-14 run of the same mail:** 51 proposals, against 10 then (`PENDING_REVIEW` with a NetSuite line; §6 item 29). That is not a clean measure of the code changes, because Sandbox 2's state may also have moved between the runs. §6 item 29's other count, "resolved to a real NetSuite line, 53 of 118", was measured differently, so it is not compared here.

**THE CAVEAT, which is the point of this write-up.** Against production, **essentially none of the 51 proposals would stand as a proposal.** Measured in production on 2026-10-21 (§12 item 4):
- every line of POs 1720 and 1721 is no longer open, so there is nothing to update;
- every line of PO 1725 already has units received, so the tool would compare the slip with the receipts rather than propose (§4), and propose nothing.

So this run **proves the pipeline runs end to end on real vendor documents on current code:**
- intake;
- classification and the per-size file gate;
- extraction, carton backing and the confidence discharge;
- matching, PO resolution and the escalation.

**It proves nothing about the quantities.** The figures are Sandbox 2's (§8 lesson 31), and §12 item 4 stays open.

## 12. Production cutover checklist

Added 2026-10-21. Do these in order and tick each one only once it is verified. Steps 1-4, 7 and 8 can be done any time before cutover. Steps 5-6 happen at the moment of cutover and not before. (Steps 7 and 8 were added on 2026-11-18 and numbered last so that the existing references to 5 and 6 stay valid.)

**Open before cutover, not a numbered item: the SQL server already accepts connections from any Azure address** (read 2026-11-30). `sql-po-agent-prod` has `AllowAllWindowsAzureIps`, the portal's "Allow Azure services", so connections from any Azure subscription's addresses reach both `sqldb-po-agent` and `sqldb-po-agent-test`. A login is still required. The rule predates this project's work, and nothing records who set it or why. Whether production keeps it is an open decision: `PO-Update-Automation-Deployment-Plan.md` §10, CHECK item 5 and decision 12. Leave the rule as it is until that is decided, and find out what relies on it before removing it.

- [x] **1. The write path never sends `custcol_override_expected_receipt` or `custcol_sd_updatedreceiptdate`, and code enforces it.** A test must fail if either field is sent. Production PO 1624's sixteen UPS lines (29-44) carry deliberate human-entered values in both fields.
  **VERIFIED 2026-11-02, and settled more broadly than asked: no date field at all, `expectedReceiptDate` included.** Two layers, each with a test that fails if a date field is sent:
  - `netsuite_client.normalize_line_fields` writes quantity only and refuses every date field by either spelling, so `update_po_line` cannot send one for any caller (`test_client_offline.py::test_field_normalization`, `::test_update_payload_shape`).
  - `write_path._assert_quantity_only` refuses them again before the client is called (`test_write_path.py::test_the_quantity_only_guard_can_fail`).

  The old date path was removed from `matcher.py` and `netsuite_client.py`, and every document listed below was corrected. The two sub-points below are moot as long as no date is written: the documented rule is now "no dates", and the untested `expectedReceiptDate`-alone write is never made. **If a date write is ever reintroduced, this item reopens.**
  **What was true on 2026-10-21 (historical; that code no longer exists):** once Paula has confirmed a date (`DateNotConfirmed` refuses any dated write before that), `ProposedChange.to_netsuite_fields(include_dates=True)` sends both fields alongside `expectedReceiptDate`, and `update_po_line` passes them through. The only thing protecting the existing values is `HumanOverrideProtected`. It refuses only a line that already has the flag ticked or an updated receipt date set (`matcher.py` `to_netsuite_fields`, `netsuite_client.py` `update_po_line`).
  **This reverses a documented rule.** "All three date fields together" is stated in §4 of this file, Architecture §6 (twice), `PO-Update-Automation-Phase3-Requirements.md`, `PO-Update-Automation-Schema-Rationale.md` §10, the `to_netsuite_fields` docstring and tests in `test_parsing.py`. Settle which rule stands, then correct all of those, before the write path is built.
  **And the date write it leaves is untested.** The 2026-08-12 sandbox test (Architecture §6, PO 8489541 line 18) wrote the override pair *without* `expectedReceiptDate`, and found NetSuite does not derive the standard field from the pair. Nobody has tested the reverse: `expectedReceiptDate` written alone, with no override flag, and whether it then stays put. Test that in sandbox before relying on it.
- [ ] **2. `custcol_sd_fg_excluderepspark` stays entirely out of scope: never read, written or displayed.**
  Current state: it is never written, because it is not in `WRITABLE_LINE_FIELDS` and `normalize_line_fields` rejects unknown keys. It is never stored (`schema.py` has no column for it). It is never displayed (`_candidate_payload` excludes it). It **does** arrive, though: the PO fetch (`expandSubResources=true`) returns whole lines, and `POLine.raw` holds the payload in memory. It is not persisted or logged. If "never read" must hold literally, the fetch has to stop receiving it. Until it does, Architecture §6 ("NEVER reads"), Schema-Rationale ("not read") and the comment at `matcher.py` `ProposedChange` all overstate this.
- [ ] **3. `PO_AGENT_DB_URL` is set in the hosting environment's configuration, not in `.env`.** It is deliberately unset in `.env` (2026-10-14) so that nothing reaches a real database by default. Confirm that `.env` on the host still does not set it.
- [ ] **4. Before any proposal is approved for real, re-read every affected PO from production.** Every staged proposal to date read **Sandbox 2** (`1321665-sb2`), and sandbox current state is known to disagree with production (§8 lesson 31). Use `scripts/read_po_line_states.py --po <n> --db <run db> --env-file .env.production --expect production`. The run database must first be migrated to head; a 0012 database fails on `confidence_discharge`. Migrate a `*-test.db` copy, never the original.
  Measured 2026-10-21 against `rerun10.db`: **all 53 stored proposals on POs 1720, 1721 and 1725 differ from production.**
  - Every line of 1720 (11) and 1721 (42) is no longer open in production. `isClosed` is false, but `isOpen` is false and quantity equals received.
  - All 28 lines of 1725 are open, but each already has units received.

  Approvals recorded against those sandbox figures (`~/po-agent-runs/rerun10-kiko.db`: 19, `review-test.db`: 6) must not carry forward.
- [ ] **5. At cutover, and not before: change the production role's Purchase Order permission from View to Edit.** View is the production setting as reported 2026-10-21. `NETSUITE-M2M-SETUP.md` Step 2 gives the target, Edit. Until this change, every write fails with a permission error. Expect `400 USER_ERROR` rather than a clean 403 (§9). Leaving it at View until this moment is deliberate: a read-only role is the current safety net. It is a second layer behind the human-approval gate in code, never a reason to relax that gate.
  **The code has its own production gate too (2026-11-02):** `write_path` refuses any non-sandbox account unless `PO_AGENT_ALLOW_PRODUCTION_WRITES` equals that account's id. Set it in the hosting environment's configuration at this step, with the production account id, and not before. Leaving it unset keeps every production write refused in code, whatever the role allows.
- [ ] **6. Verify the change by reading the role's permissions back.** Do not assume the save took: a selection not pushed with `Add` before `Save` is silently discarded (§8 lesson 1). Run **Setup > Users/Roles > Show Role Differences** (Base Role `Administrator`, Compare To the production role, Only Show Differences), which shows actual state. Confirm Transactions > Purchase Order reads **Edit** and that nothing else on the role moved. Do not "verify" with a test write against a real production PO, because that is a real write.
- [ ] **7. Before cutover: record which employee the production M2M credential is mapped to, and decide whether it stays the integration owner** (Kiko, 2026-11-18). This belongs with items 1-4, done any time before cutover. It is numbered 7 so that items 5 and 6 keep the numbers referenced elsewhere.
  - **Why it matters.** NetSuite's client-credentials grant ties the certificate to an (entity, role, integration) triple, and the entity is an employee record (`NETSUITE-M2M-SETUP.md` Step 3 and Step 5; Architecture §6). So **NetSuite's own system notes attribute every write the tool makes to that employee, not to the approver who clicked Approve.** In the sandbox setup that employee is Kiko, chosen to avoid a paid licence.
  - **Observed, 2026-11-18, in Sandbox 2.** System note `434135997` on PO 1640 (internal id 8408234), line 91: field `TRANLINE.RITEMCOUNT` (quantity), 60 → 61, dated 2026-11-09. That is the tool's write from the rehearsal (§11).
    - **Name: Kiko Barroso**, entity `3012508`;
    - **Role: PO Update**, role `1824`;
    - **Context: REST Web Services** (`RWS`).

    The read was GET plus a SuiteQL SELECT only, with update methods disabled, after confirming the account was `1321665-sb2`.
  - **So the name cannot separate a tool write from a hand edit, but the note can.** The role (PO Update, the integration's least-privilege role) and the context (REST Web Services) also identify the write as the integration's, as long as nobody edits POs through REST under that role. `NETSUITE-M2M-SETUP.md` Step 3 says as much: "not distinguishable … by employee identity alone". **Neither field says who approved.**
  - **One quantity write produces more than one note.** NetSuite recalculates the amount, so the same write also left `TRANLINE.MAMOUNT` notes on each line and a `TRANDOC.MAMOUNTMAIN` note for the PO total, under the same name, role and context. An auditor will see amount changes attributed to the employee, not only quantities.
  - **This observation is of Sandbox 2's mapping only.** What is still to do in production is listed under the recommendation below.
  - **The two options:**
    - **(a) Keep that employee as the integration owner,** with this tool's own records as the record of who approved each change:
      - `proposed_changes.verdict_by` and the `REVIEW_APPROVED` events in `audit_log`, for who approved;
      - `write_attempts`, for which request carried the change, under one idempotency key per PATCH.

      Whoever reads NetSuite's system notes then has to know two things. Notes under that name with role PO Update and context REST Web Services are the tool's. Who approved them is in this tool's records, not in NetSuite. Write that down where an auditor will find it.
    - **(b) A dedicated integration employee record** (for example "PO Update Automation"), at the cost of a NetSuite user licence, so that NetSuite separates the tool's writes from any person's by name as well. This also means repointing the Step 3 role assignment and the Step 5 certificate mapping's entity to the new employee. That doc says nothing else in the setup changes.

    **Either is defensible. What isn't is discovering it during an audit:** writes under a person's name that the person did not make, with nobody able to say which ones.
  - **Recommendation (Kiko, 2026-11-18): option (a). Keep the integration mapped to an employee record.**
    - **Why.** The role and context on the system note already distinguish the tool's writes from manual edits (observed above). A dedicated employee record would buy a different name on notes that are already identifiable, at a licence cost.
    - **What it rests on: the PO Update role is used only by the integration.** That is the design. The setup also gives the role **Web Services Only Role** (`NETSUITE-M2M-SETUP.md` Steps 2 and 8), which stops anyone signing in to the NetSuite UI under it, so a hand edit made in the UI cannot carry that role. If the role is ever given to a person for other work, the recommendation falls and option (b) is the answer.
    - **Still to do, in production, before this item is ticked:**
      1. **Record which employee the production mapping uses.** The repo does not say (§6 item 6). Read it from **Setup > Integration > OAuth 2.0 Client Credentials (M2M) Setup**.
      2. **Confirm the production role is configured as the recommendation assumes:** Web Services Only Role is checked, and no employee holds the role except the mapping's entity.
      3. **Confirm the same role and context appear on a production system note for a tool write.** Production has never been written to, so this can only be read after the first write at cutover (items 5-6). Do it then, before approving a second PO.
         - Record the role by its actual name and id: Sandbox 2's note says `PO Update` (`1824`), while `NETSUITE-M2M-SETUP.md` Step 2 suggests `PO Update Automation (M2M)`.
         - If the production note shows another role or context, the recommendation is re-decided before anything else is approved.
  - **The recommendation depends entirely on item 8.** Option (a) rests on this tool's own records showing who approved, and those are not trustworthy until the review app has a login. **If item 8 is never done, option (a) leaves nothing anywhere showing who approved a change:**
    - NetSuite shows the integration's employee;
    - this tool shows an unauthenticated label.

    Option (b) would not fix that. It changes the name on NetSuite's notes, not who approved.
- [ ] **8. Before cutover: a sign-in that establishes the reviewer's identity.** (Kiko, 2026-11-18.) **This is a cutover prerequisite, not a convenience of hosting the review app.**
  - **The approval record is not yet trustworthy.** The review app has no login. `verdict_by`, and the actor on every `REVIEW_APPROVED` and `WRITE_GIVEN_UP` audit event, is whatever `PO_AGENT_REVIEWER` was set to when the app started (`review_app/settings.py`; CLAUDE.md gotchas). Anyone who can open the app approves under that name. Today that is anyone using the laptop it runs on (it binds to 127.0.0.1). Once it is hosted, it is anyone who can reach it. Nothing ties the name to the person who clicked.
  - **So neither system can currently show who approved a change:**
    - NetSuite attributes the write to the integration's employee record (observed in Sandbox 2 on 2026-11-18; item 7). Its role and context identify the integration, not the approver;
    - this tool attributes the approval to an unauthenticated label.
  - **Done means:**
    - every field that records the reviewer comes from an authenticated sign-in, not from configuration: `verdict_by`, `quantity_approved_by`, and the actor on `REVIEW_APPROVED`, `REVIEW_REJECTED` and `WRITE_GIVEN_UP`;
    - `PO_AGENT_REVIEWER` no longer decides who a verdict names;
    - a test fails if a verdict can be recorded without an authenticated reviewer.

    Today's rule that `review_app` refuses to start without `PO_AGENT_REVIEWER` stays until then: no default name, ever.
  - **The design for it** is in `PO-Update-Automation-Deployment-Plan.md` §4: Easy Auth with Microsoft Entra, an in-app approver list, and the reviewer taken from the request.
  - **Who may sign in is part of the item.** Paula is the sole approver, with no delegation (her ruling of 2026-09-16; §6 item 30). A sign-in that admits anyone in the tenant would authenticate the name but not enforce the ruling.
  - **Item 7's recommendation rests on this item.** Option (a) keeps NetSuite showing the integration's employee and leaves who approved to this tool's records. Without this item, nothing anywhere shows who approved a change.
  - **Recorded in §11, Phase 4 decision 2,** because that decision is what makes Approve write to NetSuite.
