# Doss & Spaulding — Company Tools Hub

A single internal web app where employees access all company tools from one place,
organized by task. One URL, one login, consistent branding.

## What's here
- Home dashboard (`/`) — tool cards grouped by workflow (Maintenance, Marketing, ...).
- Punchlist Generator (`/punchlist/`) — the first tool, fully working.
- Make-Ready Inspection (`/makeready/`) — D&S Turn Standard walkthrough that produces a Scope of Work, saved in the cloud with follow-up check-offs.
- Shared team login (`APP_PASSWORD`). Set it on Render: without it, anyone with the URL can use every tool.

## Add a new tool (e.g. Listing Description Generator)
1. Create `tools/<yourtool>/__init__.py` that defines a Flask Blueprint `bp`
   (see `tools/punchlist/__init__.py` as the template) and a `META` dict.
2. In `app.py`: `from tools.<yourtool> import bp as <x>_bp, META as <X>_META`,
   `app.register_blueprint(<x>_bp)`, and add `<X>_META` to the right group in `TOOL_GROUPS`.
3. Put the tool's page(s) in `tools/<yourtool>/templates/`.
That's it — it shows up as a card and runs under its own path. No other plumbing.

## Run locally
```bash
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...        # enables checklist cleanup/grouping + reading checklist photos
# export APP_PASSWORD=yourteampassword     # shared login; unset = open (fine locally, never on Render)
python app.py                               # http://localhost:5000
```

## Deploy on Render
- New + -> Blueprint -> pick this repo (reads render.yaml -> free Python service).
- Set secrets: `ANTHROPIC_API_KEY` (required), `APP_PASSWORD` (team password; required in production).
- One service, one URL for all tools. Point a custom domain (e.g. tools.dspropertiesnc.com) at it in Render -> Settings -> Custom Domains.

## Login, health check and memory
- **Login**: with `APP_PASSWORD` set, every page asks for the team password once; people stay signed in for
  30 days on that device. Changing the password signs everyone out. Open without the password: `/healthz`,
  `/static`, the tenants' appointment links (`/inspections/visit/<token>`) and the Claude connector
  (`/inspections/mcp/<token>`, `/rent-comps/mcp/<token>`), which check their own tokens. The login cookie is signed with `SECRET_KEY`
  (Render generates it); if that's unset, a key derived from `APP_PASSWORD` is used.
- **Health check**: Render calls `/healthz` every few seconds. It counts toward gunicorn's `--max-requests`,
  which is why that is 1000 (a fresh worker about every 80 minutes), not 60 (every ~4.5 minutes).
- **Memory**: the Starter plan has 512 MB. `tools/memlog.py` prints a `[mem]` line every `MEMLOG_MINUTES`
  (15) with the container total (anon vs cached files) and each process's memory; search the Render logs for
  `[mem]` to see what grows. `MALLOC_ARENA_MAX=2` keeps glibc from holding extra memory per thread.

## Notes
- Tools output Word (.docx); open and Save As PDF if a PDF is needed.
- Cost: free Render instance + ~a cent or two of Anthropic usage per generation.

## Listing generator model
The listing tool runs on the newest Claude Sonnet (see "Claude model" below); pin one with `LISTING_MODEL` if needed.

### Claude model

Every tool that calls Claude goes through `tools/claude_model.py`. With no model variable set, it asks
Anthropic's Models API for the newest Claude Sonnet on the account (cached for 6 hours), so the hub moves
to new models on its own and a retired model can't break a tool. To pin one, set `ANTHROPIC_MODEL` (all
tools) or a tool's own variable (`LISTING_MODEL`, `PUNCHLIST_MODEL`, `RENEWALS_MODEL`, `OWNER_PACKET_MODEL`,
`CONTRACT_MODEL`, `EVICTION_MODEL`, `INSPECTIONS_CHAT_MODEL`, `INSPECTIONS_EXTRACT_MODEL`). If a pinned model
is retired, the call retries on the newest Sonnet and logs `[claude_model]`. `CLAUDE_MODEL_FAMILY`
(default `claude-sonnet`) switches the family it tracks, e.g. `claude-opus`.

## Email buttons (punchlist)
The punchlist "Email a copy" buttons send the generated .docx as an attachment. Configure SMTP:
- `SMTP_HOST` (e.g. smtp.gmail.com), `SMTP_PORT` (587), `SMTP_USER` (sending mailbox), `SMTP_PASS` (app password), optional `SMTP_FROM`.
- For Google Workspace (dspropertiesnc.com): enable 2-Step Verification on the sending account and create an App Password, then use it as `SMTP_PASS`.
- If SMTP isn't set, the buttons return a clear "email not configured" message; downloads still work.
Recipients are fixed: info@, admin@, and John+Alina.

## Eviction Prep Packet (/eviction/)
Upload NC summary ejectment case documents (lease, AOC-CVM-201 complaint, AOC-CVM-100 summons incl. the
sheriff's return, tenant ledger, demand notice, SCRA declaration). Produces two Word downloads: a 1-2 page
courtroom quick-reference card and the full prep binder.

Money math: payments are applied to the OLDEST outstanding charge first (as the ledger does), then
  rent ask = accrued rent through the hearing date - payments applied to that rent (+ any prior unpaid rent)
  total ask = rent ask + court costs        (late/add-on fees excluded)
Both figures are shown: the accrued-through-court-date ask (lead) and the full-month alternative
(rent charged - paid), so the rep can follow the magistrate. Payments may be entered either as
type="payment" or as a negative amount. `landlord.article` controls "the Smith Trust" vs "Bartola Lisbon".
The allocation is printed in the packet, the ledger is cross-checked against the stated balance, and any
partial payment is flagged prominently. Optional `EVICTION_MODEL` env var overrides the model.

## Listing Input Sheet (/listing-input/)
Field staff capture property details (built from the marked-up Triad MLS Residential Rental Input Form:
struck items omitted, highlighted-and-not-struck items required). Conditional fields: Pool Features appear
only when Pool = Yes; Fireplace Location when fireplaces > 0; Garage description when spaces > 0; Unit #/floor
for Condominium/Townhouse/Duplex. "Lock Box Info" is relabeled **ShowMojo Box Serial #**.
Produces a branded PDF and emails it from `LISTING_FROM` (default listing-input@dspropertiesnc.com) with
one-click buttons for admin@, support@, info@, plus a custom address. Entries are saved in the browser as
you type; a Clear-all button (with confirmation) resets the sheet.

## Make-Ready Inspection (/makeready/)
The D&S Turn Standard as a guided walkthrough, so anyone who walks a unit produces the same
Scope of Work. Flow: home (saved inspections) → setup (address, inspector, access, what the
property has) → one area per screen, each item **OK / Needs attention / N/A** → finish gate
→ **Mark complete** (server timestamp, locks the original walk) → Scope of Work, Follow-up,
Add item.

- `checklist.py` — **the standard. Edit this file to change it.** Every item has a `hint`
  (how to check it), a `fix` (the exact scope line printed when flagged) and a `trade`.
  Detectors are generated per level/bedroom/garage and remotes per garage door from the setup
  answers. `STANDARD` holds the every-turn lines: `contractor=True` ones (deep clean, HVAC
  filter if central air, carpet cleaning only when carpet stays) print on the scope; the rest (rekey, keypad codes, fridge filter)
  are D&S tasks shown only in Follow-up, so contractors never price boilerplate. The paint
  rule is the paint item's fix text, chosen by "exact paint on file". The first area,
  **Whole Unit**, holds big-picture calls (whole interior repaint, all blinds, flooring
  throughout, exterior paint); flagging one covers the matching room items (`covers` →
  `coveredBy`) so the scope says it once. Item keys are
  `section:label-slug`, so reordering or adding items never scrambles a saved inspection.
- A flag needs a note or a photo (a TENANT CHARGE flag needs a photo) plus a quantity; it can
  be tagged `*` strongly recommended, `**` required (red) and **TENANT CHARGE** (priced
  separately for deposit deductions). Every room needs a wide photo. Photos carry the time they were taken (EXIF, else the phone's file
  time, else upload time).
- Inspections live on the persistent disk (`/var/data/makeready/<job>/state.json` + photos),
  never auto-deleted. Anyone can open one from the list. After completion: items found later
  go in **Added after original scope** (server-stamped, separate bid); the Follow-up tab checks
  lines off one at a time (`/api/check`, stamped with who/when) so two people can work the list
  at once, and done lines print ☑ on a regenerated scope.
- `sow.py` — builds the Scope of Work deterministically (no AI), by room (D&S format) or by
  trade (the same task in several rooms combines into one line with a per-room breakdown).
  `sow_doc.py` renders it: black-and-gold header, info strip, legend (asks contractors to list
  tenant charges and added items separately in their own bid), item tables with Qty, photos
  per section, page numbers. Contractors bid in their own format, so there's no price column. Tests: `python -m tools.makeready.test_makeready`.
- Same email buttons as the punchlist tool (info@, admin@, john@, alina@, plus a custom
  address), sent from `PUNCHLIST_FROM`.
- Progress autosaves to the phone after every tap and photos upload one at a time, so the
  iOS camera page-reload can't lose a walkthrough. On return the setup screen offers
  "Pick up where I left off".

## IMPORTANT — the service must stay on a PAID Render instance
Render blocks outbound SMTP (ports 25 / 465 / 587) on **free** web services, so the email buttons
will hang ("Sending..." forever) if the service is on the Free instance. `render.yaml` pins
`plan: starter` for this reason — do not change it back to `free` while email is in use.

## Rent Renewal Proposals (/renewals/)
Builds the owner-facing renewal recommendation (branded PDF + email draft) for month-to-month or
expiring leases, and keeps every proposal in a history list so the team can reopen and edit it.

Flow: owner name → **Owner's month-to-month leases** (or search Rentvine by address/tenant) → for each
property upload the comp reports (Rentometer, RentRange, Zillow Rent Zestimate PDFs) → **Read reports**
fills the property facts, every comp, a suggested market range and the 4 best comps → set the renewal
rent → **Download PDF** and copy the email.

**Renewal rate rule** (Nov 2026, replaces the 3–5% guideline and $100–$200 MTM premium). Once the
comps are read, an internal "Our rule" box shows the average comp rent (outliers left out), the spread
(average − current rent), and the recommended rates, and the 12-month rate fills the renewal rent box:
- spread ≤ 5% of current rent → no 12-month increase; month-to-month = current + 7%
- spread > 5% → 12-month = current + 35% of the spread; month-to-month = 12-month + 10%
- rounded to the nearest $5. The numbers live in `RULE` at the top of the editor script.
The old quick picks (+5/10/15%, a third of the gap) are still there after the rule's pick.

- **Owners never see data-source names.** The PDF and email show only market ranges and comps. The
  Zillow/RentRange/Rentometer estimates appear in the editor in a grey "internal only" box.
- `rentvine.py` uses the documented `GET /leases/export` (Basic auth: API key = username, secret =
  password). Current rent is the rent on the **tenant's lease** (`rentAmount` on `GET /leases/{id}`, with its
  recurring rent charges as a fallback and a cross-check). It never uses the unit's market rent (`unit.rent`), which often
  doesn't match the lease. Section 8 leases: the housing authority's portion posts to
  **4110 Government Assistance Rent** and is added to the tenant's rent (override the account with
  `RENTVINE_GOV_RENT_ACCOUNT`). If Rentvine doesn't return lease rent, the field is left blank and
  flagged, and staff type it in from the lease; hand edits are labeled as such. First live run: open `/renewals/api/rentvine/lease/<leaseID>/fields` to see
  the field names Rentvine returns and confirm the rent mapping. Leases are cached for 10 minutes.
- `extract.py` sends the PDFs to Claude (`RENEWALS_MODEL`, default: newest Sonnet): comps are
  merged across reports, outliers flagged, range rounded to $25. Everything stays editable.
- `builder.py` draws the PDF (summary page + one page per property, same design as the Munish
  handout) and writes the email draft. The dark-box text on each property page writes itself from the
  ticked comps and numbers until someone edits it by hand.
- `store.py` saves proposals in SQLite at `RENEWALS_DB`. render.yaml mounts a 1 GB disk at
  `/var/data` for it; without `RENEWALS_DB` the history lives in /tmp and is wiped on each deploy.

Env vars: `RENTVINE_ACCOUNT` (subdomain, e.g. dossspauldingpropertiesllc), `RENTVINE_API_KEY`,
`RENTVINE_API_SECRET` (create a key with a read-only role under Settings → Users, Roles & API),
`RENEWALS_DB`, optional `RENEWALS_MODEL`, optional `RENEWALS_CONTACT_LINE` (PDF footer).

## Owner Packet Builder (/owner-packet/)
Rental analysis + management proposal packet for prospective owner clients (8 pages: cover, rental
analysis, who we are, process, what we handle, pricing, guarantees & FAQ, next steps).

- **Find the owner in Rentvine**: search by owner, LLC or address, pick their homes. Homes come from the
  lease export (`tools/renewals/rentvine.py`): an open lease = has a tenant (current lease rent filled in,
  never the unit's market rent); only closed leases = vacant. Homes that never had a lease in Rentvine
  don't show up, so add those by hand. If every home picked has a tenant, the packet switches to
  "Skip the rental analysis" (services and pricing only, no placement fee).
- **Rental analysis**: upload each home's Zillow / RentRange / Rentometer / Rentfinder PDFs; Claude
  (`OWNER_PACKET_MODEL`, default: newest Sonnet) drafts the estimates, comps (leased vs asking + month),
  the recommended range and the owner explanation. Everything is editable on the review screen.
- **Saved packets**: every packet autosaves to SQLite (`OWNER_PACKETS_DB`, default next to `RENEWALS_DB`
  on the Render disk) and is listed at `/owner-packet/`.
- **Pricing & settings** (fee tiers, fees, company stats, Google rating/review count) are shared by everyone
  and stored in the same database.
- **PDF**: "Print or save as PDF" uses the browser's print dialog for a sharp PDF with selectable text
  (choose "Save as PDF"). "Download PDF" is one click but saves each page as an image (~7 MB).
- Images (SVG logo, headshots, QR code to book the agreement review call, Equal Housing logo) live in
  `tools/owner_packet/assets/`. Swap a file there to update it.


## Screening Calculator (/screening-calc/)
Applies **SOP - Tenant Screening v1.3** with the **D&S weighted score** (Nov 2026) so every application is
scored the same way, then builds a **1-page Tenant Screening Record (PDF)** to attach to the application.
The calculator runs in the browser; the server only lays out the PDF and stores nothing (a draft is kept in
the browser's local storage until "Clear all").

- **Income is a gate, not a score factor.** 3x or more passes (more earns nothing extra). Under 3x requires a
  guarantee, caps the file at Upper Conditional, and so carries the 1.5-month deposit.
- **Weighted score (0-10)** from the Boom results, measuring credit and rental risk. Each factor scores 0-10,
  times its weight: credit 35% (average of the adults who have a score, entered per adult; 750+ = 10,
  700s = 8, 650s = 6, 600s = 4, 550s = 2, under 550 = 0; no adult with a score = 4 plus PM review),
  verifiable rental or homeownership history in the last 5 years 25% (60 months = 10, 36-59 = 7, 24-35 = 5,
  12-23 = 2, under 12 = 0; a negative landlord reference = 0, Lower Conditional at best, and PM documents it),
  eviction filings in the last 7 years 25% (none = 10, 1 filing 3+ years ago = 4, a filing in the last
  3 years or 2+ = 0), collections 5% (none = 10, general under $1,500 total = 6, general $1,500+ = 3,
  utility under $1,500 = 2, utility $1,500+ = 0), bankruptcy filed or discharged in the last 5 years 5%
  (none = 10, any = 0), debt-to-income from Boom 5% (under 43% = 10, 43% to 50% = 5, over 50% = 0; average if
  Boom shows one per applicant).
  Boom's own score is optional and printed for reference only. A 0-10 bar (like Boom's recommendation
  settings) shows where the score falls; it's display-only, and its zones come from `ZONES`/`EDGES` in calc.js.
- Band from the weighted score: over 7.0 Approve, 5.5 to 7.0 Upper Conditional, 4.1 to 5.4 Lower Conditional,
  4.0 or less Decline. Caps (best band allowed): income under 3x, average credit under 650, no credit score, unpaid utility collection,
  or under 24 months of history = Upper; 1 qualifying filing = Lower. Knockouts: eviction judgment, 2+
  qualifying filings, any filing in the last 3 years, a filing at the applicant's current residence (the
  filing knockouts go to PM review instead if the applicant says the filing was DV-related), unpaid landlord balance, sex offender registration, PM-confirmed identity fraud.
- Income test: combined verified income vs 3x rent (3x the tenant's portion for voucher holders; a voucher
  that covers the full rent passes). Asset depletion: cash and home-sale proceeds at 100%, brokerage 70%,
  retirement 60%, divided by 12 and added to income. Meeting 3x only through assets flags PM review.
- Guarantee: required whenever income is still under 3x. Qualified guarantor = NC resident, credit score
  700+, gross monthly income of at least 4x the full rent, and no eviction judgments or filings in the last
  7 years (all 4 entered and checked); or TheGuarantors.
- Deposit by final band: Approve 1 month, Upper 1.5, Lower 2 (never over 2).
- Criminal history is never part of the score: it's a PM review item (individual assessment).
- **Screening record**: processed by, final decision, adverse action notice status, notes. Notes are required
  when the decision differs from the calculator or the file needs PM judgment. The PDF shows the score table,
  rules applied, income detail, conditions, the reasons, the pre-checks, and the FCRA notice status, and
  always fits on 1 page (text tightens automatically; notes capped at 700 characters).
- Also builds a Slack summary to paste into the application thread.

Weights and tiers live in `FACTORS`, rule numbers in `RULES`, both at the top of
`tools/screening_calc/assets/calc.js`. The SOP deliberately does not repeat the weights or tiers, so tuning
them doesn't require an SOP edit. When you change them:

1. Edit `FACTORS` / `RULES`, then bump `RULES.scoringVersion` to the date the change takes effect.
2. Add a line to the scoring change log below (date, what changed, why).
3. Run `node tools/screening_calc/test_calc.js` and update any expected scores.

Every Screening Record prints its scoring model date, so each application's file shows exactly which
weights were used. The PDF layout is `tools/screening_calc/record.py`.

### Scoring change log
- **2026-11-17**: First D&S model. Income is a 3x gate (not scored). Credit 35, rental/ownership history
  25, evictions 25, collections 5, bankruptcy 5, DTI 5. No credit score caps at Upper Conditional. Guarantor
  must be NC resident, 700+ credit, 4x rent, no evictions in 7 years.


## Invoice Generator (/invoices/)
Makes an invoice PDF to upload to a Rentvine bill, mainly for vendors who can't send us one. Works for
work outside Rentvine too (manual entry).

- **Find it in Rentvine**: one search box takes a WO # (100389), "bill 1231", a street, a vendor name, or a few
  words about the job ("303 Kirk shower"). It searches work orders (Rentvine's WO search covers WO #,
  description, address and vendor), lists each one's bills (or "No bill yet"), and fills the invoice from the
  one picked: vendor, line items, WO #, service address, tenant, owner, and paid status/date. Paid = every
  charge's amountPaid covers its amount; the paid date is the bill's payout (type 8) transaction.
  Everything stays editable. `/invoices/api/rentvine/probe?path=/maintenance/...` shows the field names any
  read-only path returns, for future mapping fixes.
- **Vendor-issued layout**: no D&S logo. The vendor's name and address sit at the top; Doss & Spaulding is the
  customer ("Paid By" when paid, "Bill To" when unpaid, with "Property Manager for [owner]").
- **Only for vendors who asked**: staff must tick "This vendor has asked us to prepare their invoices" (saved on
  the vendor, e.g. Jose Hernandez) before an invoice can be saved. Vendors who can invoice should send their own.
- **Paid / Unpaid**: Paid prints "PAID INVOICE", a PAID stamp with the date, Amount Paid and a $0.00 balance,
  plus "Paid in full on [date]." unless a note is typed. Unpaid prints the balance and due date.
- **Invoice numbers**: `INV-<WO#>` when there's a work order (a 2nd invoice on the same WO gets `-2`);
  otherwise `<street #>-<YYMM>-<NN>`, counting up per address per month. Numbers are unique.
- **Saved vendors**: every vendor on a saved invoice goes into a shared list for next time.
- **Photos**: upload job photos (HEIC works); they print 4 per page after the invoice.
- Invoices, vendors and photos are stored on the Render disk (`INVOICES_DB`, photos in
  `invoice_photos/` beside it) and listed at `/invoices/` to reopen, edit or re-download.

## Inspections (/inspections/)
RentCheck report automation. Code in `tools/inspections/`; the rules live in `rules.py`.

**1. Flag alerts (RentCheck -> Slack #maintenance).** Each finished inspection (Completed or Approved) is checked
once. If any item is rated Poor (red) or Fair (orange), has a comment, or has a maintenance flag, one message
posts to #maintenance with @channel, grouped by room, linking to the report. Alerts start from the day they're
first switched on, so old reports don't flood the channel. "Preview alerts" shows what would post, sending nothing.

**2. Report sharing (Rentvine portals).** RentCheck syncs each report PDF to the unit, plus a copy on the lease
when there is one. The rule:
- Move-in / move-out (tenant-conducted): the **lease** copy is shared with the owner and the tenant.
- Agent inspections (biannual walkthrough, new vacant, new occupied, turn, anything else): the **unit** copy
  is shared with the owner only.
- The other copy is unshared, so a report never shows twice. Drafts (submitted for review) are never shared.
- Rentvine's notification email is never sent.

Sharing mode is a dashboard switch: Off, Preview (shows what would change, writes nothing) or Live. Live needs
the Rentvine sharing endpoint confirmed first: changing an attachment's sharing isn't in Rentvine's public API
yet, so `POST /inspections/api/share-path/test` tries it on one test file, confirms by re-reading, and saves it
(or set `RENTVINE_SHARE_PATH`, e.g. `POST /files/attachments/{id}`). Every change is logged with before/after.

**3. MCP for Claude.** `/inspections/mcp/<INSPECTIONS_MCP_TOKEN>` (Streamable HTTP, JSON responses). Tools:
recent_inspections, inspection_flags, inspection_answers, sharing_check, fix_sharing, run_now,
automation_status, rentcheck_get (read-only). Add the full URL in Claude as a custom connector; treat it like a
password. The hub's password gate skips this path because it checks its own token.

**Hourly run.** A background thread runs everything hourly when "Run every hour" is on (dashboard). The
dashboard's activity log shows every run, alert, sharing change and error.

Env: `RENTCHECK_APP_ID`, `RENTCHECK_APP_SECRET` (RentCheck > Settings > Integrations > RentCheck REST API),
`SLACK_BOT_TOKEN` (the "D&S Tools Hub" Slack app, scopes chat:write + chat:write.public),
`SLACK_MAINTENANCE_CHANNEL` (default C0BJRTVQSH5), `INSPECTIONS_MCP_TOKEN`, `INSPECTIONS_DB`.
Setup checks: `/inspections/api/rentcheck/probe?path=/v3/inspections` and `/inspections/api/rentvine/probe?path=/files`.
Tests: `python -m unittest tools.inspections.test_inspections`.

**Inspection Schedule (/inspections/schedule).** Every current lease (active or pending), overdue and due-soon
first. Cadence: leases of 18 months or less get a walkthrough 90 days after the start and 90 days before the end;
month-to-month and longer leases every 6 months from the last inspection; `INSPECTIONS_ANNUAL` properties (1560 NC
Hwy 68) once a year; room-for-rent units (unit name contains "Room", `INSPECTIONS_SKIP_UNITS`) are left off. "Last inspection" = agent-conducted RentCheck reports synced to Rentvine (move-in/out reports
don't count); an inspection within 60 days before a checkpoint satisfies it. Click a row for tenants and contact
info, pets on the lease (type, name, weight; "no pets" means key entry is an option with notice), number of people
on the lease (tenants + listed occupants), lease dates, recent inspections and inspector notes (e.g. an
unauthorized pet). Text button: one group text from the Quo Maintenance & Inspections line (`QUO_API_KEY`).
Email button: one thread from info@ through the hub's SMTP. Both need two clicks and are logged. The schedule is
cached on disk and rebuilds from Rentvine twice a day or on "Refresh from Rentvine". Claude can read it through
the MCP tool `inspection_schedule`.

Next: new-property inspections (D&S New Vacant / New Occupied) -> filter sizes and locations, water shutoff,
HVAC and water heater fuel into the unit's Rentvine custom fields, and appliances with serial numbers, through a
review screen first.

**Route planner (Inspection Schedule).** List or Map view (Leaflet + OpenStreetMap, using each unit's
latitude/longitude from Rentvine). Tick units in the list or click them on the map ("Select overdue" picks every
overdue unit), then "Plan route": stops are ordered by nearest-neighbor plus 2-opt on straight-line distance, from
the office (2601 Oakcrest Ave, geocoded once in the browser) or the inspector's current location, optionally back
to the start. "Open in Google Maps" opens turn-by-turn directions (split into parts of 10 stops). Each stop shows
status, pets and the first tenant's phone.

**Move-in inspections.** The hub creates them (RentCheck's plan allows 2 automations, both used by the walkthroughs,
and refuses a third). Every hour it reads Rentvine for leases starting in the next `MOVEIN_LOOKAHEAD_DAYS` (3) days
or the last `MOVEIN_CATCHUP_DAYS` (5), keeps real move-ins (a move-in date more than 30 days before the lease start
is a renewal and is skipped, as are rooms, the annual commercial unit and units taken off the schedule), matches the
RentCheck unit by its Rentvine sync id (`unit-<unitID>`), skips any unit that already has a move-in, and creates one
with `POST /v2/inspections`: D&S Move-in template, Fast-Track off, sent on the lease start date, due
`MOVEIN_DUE_DAYS` (5) days after the move-in date, assigned to the lease's residents (or the non-cosigner tenant
emails from Rentvine if RentCheck hasn't synced the residents yet). Mode switch on the Inspections page: Off,
Preview (lists what it would create) or Live; "Check upcoming move-ins" shows the list, "Create missing now" runs
it. Exceptions (e.g. 1401 Pebble Dr: lease starts 12/01, move-in 01/01, send 01/01, due 01/05) are saved on the same
page or through the chat; they set the dates when the inspection is created, or are pushed onto an existing open
move-in. RentCheck only accepts due-date changes before the inspection is completed.

**New-property data.** When a D&S New Vacant or New Occupied Property Inspection is completed, the hourly run
reads the report PDF from Rentvine (only the pages about filters, the water shutoff and appliances, photos
shrunk) plus the typed RentCheck answers, and Claude (`INSPECTIONS_EXTRACT_MODEL`, else the chat model) pulls out
the filter sizes and locations, the water shutoff location and each appliance's brand, model, serial and gas or
electric, reading the data-plate photos. The result is lined up against the Rentvine unit's custom fields
(`/custom-fields/values/6/{unitID}`: Filter 1-3 Size/Location, Water Shutoff Location) and appliance records
(`/properties/{p}/units/{u}/appliances`; gas/electric goes in the description). Mode on the Inspections page:
Review (default; staff check, edit and enter each one), Auto (fills blanks and adds missing appliances; overwrites
still wait for review) or Off. It waits up to `NEWPROP_PDF_WAIT_HOURS` (48) for the PDF to sync, then uses the
typed answers alone. The first run looks back 14 days.

**Inspection Appointments** (`/inspections/appointments`). Staff book the time agreed with the tenant (from the
page, from "Book the inspection" on a schedule row, or through the chat). Booking puts the event on the "D&S
Inspections" Google Calendar of `GOOGLE_CALENDAR_USER` (created on first use; `GOOGLE_CALENDAR_ID` to use another)
with the inspector and tenants invited, and texts the tenants from the Quo Maintenance line with a private link
(`/inspections/visit/<token>`, no hub sign-in) where they can ask for a different time or to cancel; requests show
at the top of the page and post to #maintenance. Day-before reminder texts go out from `APPT_REMINDER_HOUR` (10 AM)
unless the time was set that same day. Reschedule and cancel update the invite and text the tenants. Key entry
(we'll use a key if they're not home) needs no pets on the lease, no unauthorized-pet note and
`KEY_ENTRY_NOTICE_HOURS` (24) of notice; it books a window instead of a time. Double-booking an inspector asks
first. Google setup: a service account with a JSON key (`GOOGLE_SERVICE_ACCOUNT_JSON`), Calendar API on, and
domain-wide delegation for scope `https://www.googleapis.com/auth/calendar` in the Workspace admin console (service
accounts can't send invitations without it). Without it, bookings still save and texts still go out.

**Ask Claude.** A chat panel on both Inspections pages (`/inspections/api/chat`, the hub's `ANTHROPIC_API_KEY`,
model `INSPECTIONS_CHAT_MODEL`). Same tools as the connector plus the move-in tools. Changes need a "yes" first.

## Rent Comps (/rent-comps/)
RentCast and Rentometer side by side for one address: RentCast's rent estimate and range with up to 25 comps
(status, days on market, distance), Rentometer's median and middle-half range, the gap between the two, and
RentCast actives that have sat 60+ days (an asking-rent ceiling). A button pulls RentCast's ZIP market stats
(rent by bedroom count, days on market, monthly history). Leave beds/baths/sq ft blank to use RentCast's
public-record lookup; those values are passed on to Rentometer (baths become 1 or 1.5+, Single Family becomes
house). Both sources are advertised asking rents, not signed leases. A "Value estimate" button pulls RentCast's
AVM value (current market value / ARV) with its range, $/sq ft and up to 25 sale comps (1 RentCast request). It's
for internal deal analysis (flips, cash offers, acquisitions); client-facing pricing gives a suggested range from
comps and condition, never an estimate of value. Multi-Family values are for the whole building. After a search,
"Download PDF" builds a D&S-branded report of everything on the page (rent comps, plus the value estimate and ZIP
stats if run) from the results already loaded, so it spends no credits. "Owner-facing" drops data source names, the
last sale and the value estimate, and titles it "Rental Market Analysis".

- **Keys (Render env vars only, never in a chat)**: `RENTCAST_API_KEY` (app.rentcast.io/app/api, needs an
  active API plan) and `RENTOMETER_API_KEY` (rentometer.com/rentometer-api/settings, needs Pro with API access).
  Either one can be missing; the other still works and the page says which isn't connected.
- **Cost per new search**: 1 RentCast request + 1 Rentometer QuickView credit. "Also list Rentometer's comps"
  adds 1 Rentometer Premium credit (the scarce kind). ZIP stats = 1 RentCast request. Value estimate = 1 RentCast request. Answers are cached in
  memory for 12 hours (`RENTCOMPS_CACHE_HOURS`), so repeat lookups are free; "Skip the cache" forces new calls.
- **Claude connector**: `/rent-comps/mcp/<RENTCOMPS_MCP_TOKEN>` (MCP Streamable HTTP, same design as the
  inspections connector; open without the team password because it checks its own token). Tools:
  `compare_rent_sources` (start here), `rentcast_rent_estimate`, `rentcast_value_estimate` (AVM value + sale
  comps), `rentcast_market_stats`, `rentometer_summary`,
  `rentometer_comps` (Premium credit), `rent_comps_status` (free; shows which keys are set and Rentometer limits).
  Add it in Claude: Settings > Connectors > Add custom connector, URL
  `https://ds-tools.onrender.com/rent-comps/mcp/<token>`. Treat that URL like a password.
- Code: `tools/rentcomps/sources.py` (API calls, cache), `mcp.py` (connector), `report.py` (PDF report),
  `__init__.py` (routes).
  Tests (no network): `python -m unittest tools.rentcomps.test_rentcomps`.
