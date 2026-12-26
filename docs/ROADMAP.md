# Roadmap

Updated: 2026-12-26. Releases 1 to 9 are built. The demo has not been updated yet.
Next come small rounds that check the whole app and improve what is there.

## How we decide

On 2026-12-23 we agreed to build first and adjust afterwards. Vânia is the only
reviewer: she tries each release in the app and tells us what to change. New modules
no longer wait for written requirements. This replaces the earlier rule that kept
CRM, subscriptions and accounting out until requirements were agreed.

So that this works without a meeting for every detail:

- Each release is something Vânia can open and use, with sample data already in it.
- Open questions get a sensible default, listed under [Defaults](#defaults).
- Feedback is sent from inside the app and sets the order of what comes next.
- A feature nobody uses after a fair trial is removed.

Sizes are relative: **S** is one form or list, **M** is a small workflow, **L** is
several connected screens.

## Order

| Release | Theme | Vânia can |
| --- | --- | --- |
| 1 | Trying it out | Open an updated demo, move around it, and send feedback from any page |
| 2 | Customers (CRM) | Follow a hospital from first contact to signed contract |
| 3 | Subscriptions | See who pays what, what renews next and how revenue is moving |
| 4 | Finance | Submit and approve expenses, and see money in and out each month |
| 5 | Projects and tasks | Assign work, follow a board and compare hours with the plan |
| 6 | People | Keep staff records, equipment, documents and onboarding in one place |
| 7 | Time, leave and calendar | Close a month, see hour balances and the yearly leave map |
| 8 | Notifications, search and reports | Be told what needs attention instead of looking for it |
| 9 | Security and data | Sign in once, manage retention and rely on automatic backups |

Release 1 has to come first. Releases 2 to 4 share the same customer record, so they
follow each other. Releases 5 to 9 can be reordered by feedback.

## Release 1: Trying it out

Built on 2026-12-24 with migration `0005_feedback`. The demo was last recorded running
`88b81e5` with schema `0003_staff` (2026-11-01). Updating it is a separate, approved
step described in [OPERATIONS.md](OPERATIONS.md#updating-the-existing-synthetic-demo).

| ID | Feature | Size |
| --- | --- | --- |
| 1.1 | **Demo update with migrations.** Encrypted backup, restore test, migration with the owner role, then the new web version. Restores the previous state if a step fails | L |
| 1.2 | **Sample data.** One command fills the demo with invented people and records, and brings them up to today when repeated. It refuses to run unless the instance is marked as a demo. Each later release adds its own records, such as customers and amounts | S |
| 1.3 | **Send feedback.** A button on every page records the page, the comment and whether it is a problem or an idea. Administrators see the list, set a status and reply | M |
| 1.4 | **What's new.** A short page per release with links to the screens to try | S |
| 1.5 | **Access by area.** Per person: no access, view or edit for Commercial, Finance and People. Administrators keep full access and everyone else starts with none | M |
| 1.6 | **Navigation that can grow.** Daily pages stay one click away and each new module adds a group; administration is the first. On phones, the four main items plus More. Works without JavaScript | M |

Vânia also needs a named account on the demo. `TASKS.md` still lists the second
reviewer's account as unconfirmed.

## Release 2: Customers (CRM)

Built on 2026-12-24 with migration `0006_customers`. The pages are under Comercial, for
people given that area.

- Merging cannot be undone. The merged record is archived and its address leads to the
  one that stays.
- An imported file never changes an existing organisation; it only adds missing contacts.
- The history shows that a contact's name, email or phone changed, without keeping the
  values, so a person can be anonymised later.
- Meetings appear in the team calendar for everyone, but only the commercial team sees
  which organisation they belong to.

| ID | Feature | Size |
| --- | --- | --- |
| 2.1 | **Organisations.** One record for a customer, lead, partner or supplier: tax number with check-digit validation, type, country, address, owner and tags | M |
| 2.2 | **Contacts.** Several people per organisation, with role, email, phone and a do-not-contact mark | S |
| 2.3 | **Opportunities.** Value, stage, expected date, owner and reason if lost, shown as a list or a board | L |
| 2.4 | **Timeline.** Notes, calls, meetings and emails recorded in order on the organisation | M |
| 2.5 | **Follow-ups.** A next step with a date and a person; today's and overdue ones appear on the dashboard | S |
| 2.6 | **Pilots.** Sites, start and end, success criteria and outcome, since hospitals often test before buying | M |
| 2.7 | **Files.** Contracts, proposals and confidentiality agreements, with an expiry reminder | M |
| 2.8 | **Search, filters and duplicate warnings** by name, tax number and email | M |
| 2.9 | **Import and export.** CSV import with a preview before saving; CSV export of the current filter | M |
| 2.10 | **Merge duplicates** without losing history | M |
| 2.11 | **Meetings in the team calendar**, linked to the organisation | S |
| 2.12 | **Quiet customers.** A list of organisations without contact for 30 days | S |
| 2.13 | **Commercial report.** Pipeline by stage, win rate, reasons lost and expected value by month | M |

Data: `organisation`, `contact`, `opportunity`, `activity`, `follow_up`, `pilot`,
`stored_file`, `organisation_file`, `record_change`.

## Release 3: Subscriptions

Built on 2026-12-24 with migration `0007_subscriptions`, except 3.9. Subscriptions and
plans are under Comercial; expected payments and revenue are under Finanças. People with
either area can open all of them. Only Comercial changes an agreement, and either area
can record a payment.

- What applies to a customer is a list of dated changes. Prices, payments, revenue and
  forecast are all calculated from it, so they cannot disagree.
- A change starts with a period that is not paid yet. A paid period is never altered.
- An agreement renews for the same length until it is cancelled. Renewals appear 60 days
  ahead and are marked again at 30 and 7, with the last day to give notice.
- A trial costs nothing and does not become paid on its own. Somebody decides.
- Expected payments appear 31 days before their period starts. They are not invoices.
- For an agreement older than the app, payments can be followed from a chosen date.
- A pause counts as lost revenue and, once resumed, as new.

| ID | Feature | Size |
| --- | --- | --- |
| 3.1 | **Plans.** Monthly, quarterly or yearly price. Changing a price never alters existing subscriptions | S |
| 3.2 | **Subscriptions.** Linked to an organisation, with quantity or number of sites, discount, and the price agreed at signing | M |
| 3.3 | **Trials** with an end date and conversion to paid | S |
| 3.4 | **Renewals.** Upcoming renewals and notice deadlines, with alerts at 60, 30 and 7 days | M |
| 3.5 | **Changes.** Upgrade, downgrade, pause and cancel, with a reason and full history | M |
| 3.6 | **Expected payments.** One line per period, marked paid or overdue | M |
| 3.7 | **Revenue.** Monthly and yearly recurring revenue, new, lost and changed, by month | M |
| 3.8 | **Forecast** of the next 12 months from active subscriptions | S |
| 3.9 | **Online payment.** Later, and only if we decide to charge through the app | L |

Data: `plan`, `subscription`, `subscription_change`, `charge`.

## Release 4: Finance

Built on 2026-12-24 with migration `0008_finance`, except 4.12. This is internal control,
not official accounting. See [What we will not build](#what-we-will-not-build).

Everyone has My expenses, for what they ask to be repaid. The other pages are under
Finanças, for people given that area.

- Only the person who asked and Finance can see a claim and its receipt. The author can
  change it until it is decided, and nobody approves their own.
- An invoice is copied from the certified program. When it covers a subscription period,
  payments are recorded on the invoice and the period follows.
- Finance sets the travel rates. The app does not check them against tax-free limits. A
  claim keeps the rate of the day it was sent.
- A repeating cost appears 31 days ahead. Changing it never touches a period that is due,
  paid or has a document.
- Budgets count approved expenses with VAT and warn from 80%. A warning blocks nothing.
- A grant counts the eligible amount, which is the amount before VAT unless another is given.
- The monthly view uses the day money moved. A subscription payment without an invoice
  counts with 23% VAT for customers in Portugal and without VAT for others.
- A bank movement belongs to one invoice payment or one expense. The app only suggests,
  and importing the same movements twice adds nothing. Column names of common Portuguese
  exports are recognised, but no real statement has been tried yet.

4.12 is open. It needs a contract and an account with the certified provider.

| ID | Feature | Size |
| --- | --- | --- |
| 4.1 | **Expenses.** Supplier, category, date, VAT, project and a photo or PDF of the receipt | M |
| 4.2 | **Expense claims.** Anyone submits; Finance approves and marks as repaid. Same approval pattern as leave | M |
| 4.3 | **Travel claims** by distance or daily allowance, with configurable rates | S |
| 4.4 | **Invoice register.** Number, dates, amount, VAT and PDF of invoices issued in the certified program, linked to the customer and subscription | M |
| 4.5 | **Payments.** Partial payments, balance and overdue list | M |
| 4.6 | **Supplier bills** with due dates, and recurring costs created automatically | M |
| 4.7 | **Monthly overview.** Money in, money out, balance and expected cash for the next three months | M |
| 4.8 | **Budgets** by category or project, with a warning before they are exceeded | M |
| 4.9 | **Grants and funding.** Budget lines, eligible expenses and reporting deadlines | L |
| 4.10 | **Accountant pack.** One monthly download with CSV totals by VAT rate and every document | M |
| 4.11 | **Bank import.** CSV statement matched to invoices and expenses, always confirmed by a person | L |
| 4.12 | **Certified invoicing connection.** Create the invoice in the company's certified provider and store the result here | L |

Data: `expense` (claims, trips and bills), `travel_rate`, `recurring_cost`, `invoice`,
`payment`, `budget`, `funding_grant`, `grant_line`, `grant_deadline`, `bank_line`.

## Release 5: Projects and tasks

Built on 2026-12-24 with migration `0009_projects`. Projects, tasks and the timesheet are
for everyone. The result of projects is under Finanças.

- Only the people of a project and administrators can open it. Its lead or an administrator
  changes the plan, the people and the milestones. Anyone can create a project.
- Names typed in the work log, expenses and budgets became projects. Spellings that differ
  only in capitals, accents or spaces were joined, whoever used a name became a member, and
  what was typed is kept. The new projects have no lead, so an administrator should choose one.
  Duplicates can be joined.
- The customer of a project is shown to Comercial, the agreed value to Comercial or Finanças,
  and expenses and margin to Finanças. The cost of people's time is not included.
- A task can exist without a project. Then only its author, the person who has to do it and
  administrators see it.
- Finishing a repeating task creates the next one. Dates in the past are skipped.
- A mention is shown on the home page until the task is opened.
- The timer keeps one work log record per task and day. After 12 hours the app asks for the
  right time.
- Workload assumes 8 hours per working day and spreads what is left of each estimate until its
  date. It leaves out holidays and approved leave.

| ID | Feature | Size |
| --- | --- | --- |
| 5.1 | **Projects.** Customer, members, dates, status and hour budget. Existing project names in the work log become projects | M |
| 5.2 | **Assigned tasks.** Person, due date, priority and status | M |
| 5.3 | **Board** by status, with buttons as well as dragging | M |
| 5.4 | **Comments and mentions** | M |
| 5.5 | **Checklists and recurring tasks** | S |
| 5.6 | **Timer.** Start and stop on a task, saved to the work log | M |
| 5.7 | **Weekly timesheet.** One grid for the whole week | M |
| 5.8 | **Milestones** shown on a timeline and in the calendar | M |
| 5.9 | **Project templates** for repeated work such as installing at a new hospital | S |
| 5.10 | **Project result.** Hours and expenses against the budget and customer value | M |
| 5.11 | **Workload.** Assigned hours per person, taking leave into account | M |

Data: `project`, `project_member`, `milestone`, `task`, `checklist_item`, `task_comment`,
`task_mention`, `timer`.

## Release 6: People

Built on 2026-12-24 with migration `0010_people`, which only adds tables. The directory,
documents and announcements are for everyone. Records of other people, equipment and dates
to follow up are under Pessoas, for people given that area.

- A person's record says who they answer to. That person is their team lead: they decide
  leave and attendance corrections, and can read the team's leave and attendance pages.
  Administrators still decide everything, and nothing changes until someone is chosen.
  Whoever can edit Pessoas chooses it, and the history shows who did.
- A lead sees the reason of a request only while it waits. Of medical leave they see only the
  dates, and an administrator decides it. A lead does not see the rest of the record.
- Everyone can see name, role, department, email, work phone and who someone answers to.
  Contract, emergency contact, equipment, training and personal documents are for the person
  and for Pessoas. The history says that private details changed, never what they were.
- Each person writes their own phone, emergency contact and dates to celebrate. A birthday is
  a day and a month, without the year, and is shown only if the person writes it.
- Someone who leaves sees no leaving list. It starts with the equipment they have.
- A changed document becomes a new edition. Confirmations stay with the edition that was read,
  and People choose whether everyone has to read it again.
- Contracts are shown 60 days before they end, probation 30 days and certificates 60 days. They
  appear on the page and the home page.

| ID | Feature | Size |
| --- | --- | --- |
| 6.1 | **Team leads.** Review leave and corrections for their own team. For medical leave they see dates only | M |
| 6.2 | **Staff record.** Role, department, start date, contract type and end, emergency contact. Visible to the person and People | M |
| 6.3 | **Directory** with work contacts for everyone, and who reports to whom | S |
| 6.4 | **Date alerts** for contract end and probation | S |
| 6.5 | **Joining and leaving checklists**, including accounts and equipment to return | M |
| 6.6 | **Equipment.** Laptops, phones and keys: who has what, since when, and warranty | M |
| 6.7 | **Documents and policies** with confirmation of reading | M |
| 6.8 | **Training and certificates** with expiry dates | S |
| 6.9 | **Announcements** on the dashboard | S |
| 6.10 | **Birthdays and work anniversaries**, only for people who opt in | S |

Data: `staff_record`, `equipment`, `equipment_loan`, `document`, `document_edition`,
`document_reading`, `training`, `staff_checklist`, `staff_step`, `checklist_template`,
`announcement`.

## Release 7: Time, leave and calendar

Built on 2026-12-24 with migration `0011_time`. It adds tables and columns and changes no
existing hours, leave or events. The monthly sheet and the balance are under Picagens, the
map and holidays under Férias, and office days under Mais.

- Remote is the default. People mark the days they go to the office, or the weekdays they
  usually go. Requesting remote work still works and is never needed for a normal day.
- Expected hours are the person's daily hours on their working weekdays, without holidays or
  approved leave. Half a day off halves them. Counting starts at the first clock-in or the
  start date on the staff record, whichever is later. Expected hours stop after the recorded
  last day at the company. The balance counts completed days through yesterday.
- Overtime is counted per day and separately for working days and days of rest. It is a
  count for information, not a calculation of what the law or a contract pays.
- The person confirms a finished month, and then an administrator closes it. An administrator
  can also close one that was not confirmed, and the sheet says so. A closed month keeps its
  hours even if a holiday or schedule changes later. Its records cannot be corrected, and leave
  in it cannot be approved or cancelled, until an administrator reopens it.
- Changing the hours of a month that was only confirmed removes the confirmation.
- The map shows everyone the approved dates and never the reason. Administrators and team leads
  also see requests that wait and, on the screen only, the kind of absence. Paper never has it.
- Days carried over are set once a year by an administrator, with the date until which they
  can be taken. What is left after that date stops counting.
- The limit of people away warns whoever approves. It never refuses a request.
- Only the person, administrators and people who can open Pessoas open a medical document. A
  team lead does not.
- Everyone sees every event. Guests are asked to reply, and have to reply again when the date
  changes. One day of a repeating event can be cancelled, but not moved to another date.
- The private calendar address works without signing in. It shows titles and times, never
  descriptions or reasons, and stops when the person ends it or loses their account. The
  server keeps only its hash, and its log hides it.

Open: 7.14 needs an operator to let calendar programs through Cloudflare Access
([steps](OPERATIONS.md#calendar-subscription-behind-cloudflare-access)). It was tested only
against the app itself, not from Google Calendar or Outlook.

| ID | Feature | Size |
| --- | --- | --- |
| 7.1 | **Office and remote days.** Remote is the default and people mark office days, so nobody requests remote work every week | M |
| 7.2 | **Hour balance.** Expected against worked hours per week and month, counting holidays and leave | L |
| 7.3 | **Overtime report** | S |
| 7.4 | **Breaks** within a working day | M |
| 7.5 | **Closing the month.** The person confirms, an administrator closes, and later changes need reopening | M |
| 7.6 | **Printable monthly timesheet** | S |
| 7.7 | **Yearly leave map** for the whole team | M |
| 7.8 | **Half-day leave** | M |
| 7.9 | **Days carried over** from the previous year, with an expiry date | M |
| 7.10 | **Too many people away.** A warning when approving, with a configurable limit | S |
| 7.11 | **Supporting document** for medical leave, visible only to the person and People | S |
| 7.12 | **Holidays page.** Add company and local holidays in the app instead of the server settings | S |
| 7.13 | **Recurring events, guests and replies** | L |
| 7.14 | **Calendar subscription** from Google Calendar or Outlook through a private link. Needs an exception in Cloudflare Access | M |

Data: `office_day`, `month_closure`, `leave_carryover`, `leave_document`, `company_holiday`,
`setting`, `event_guest`, `event_skip`, `calendar_feed`.

## Release 8: Notifications, search and reports

Built on 2026-12-24 with migration `0012_notices`, which only adds tables and one column. The
bell and the search are at the top of every page, and under Mais on a phone. The weekly report
and the history are under Gestão, for administrators.

- A notification tells one person about one thing: a request to decide, the answer to their own,
  a task, a mention, an invitation or a date. Opening the page it is about marks it as read, and
  so does dealing with it anywhere else. Each person can turn a type off.
- Dates are looked for when someone first opens the app each day, so nothing has to run on its
  own. A date is told once, and again only if it changes.
- A notification about leave gives the dates and never the kind or the reason.
- Changing someone's access removes the requests and dates they were told about under the old
  access. Notifications are kept for 60 days after being read, and 180 days at most.
- Search finds names and titles, only of what the person may open. It does not look inside
  notes, comments or files.
- Everyone can keep up to 20 named filters for each of six lists: organisations, opportunities,
  invoices, company costs, tasks and equipment.
- The home page already showed cards by role. Now each person can hide the ones they do not use.
  The clock, announcements and anything waiting for an answer always stay.
- The weekly report puts the last whole week beside the one before, and adds what is waiting
  today. It says who is away but not why, because it may be printed or passed on.
- The history now includes accounts and access. Of a name, email or password it says only that
  it changed. Clocking in and out is not a change, so it is not listed.

Left for when there is an account to use: 8.2 and 8.3 need an outgoing mail account, and 8.10
needs a Slack or Teams workspace that accepts messages from the app.

| ID | Feature | Size |
| --- | --- | --- |
| 8.1 | **Notification centre** for approvals, decisions, mentions, renewals and due dates | M |
| 8.2 | **Email notifications** with a choice per type. Needs an outgoing mail account | M |
| 8.3 | **Daily summary** by email | S |
| 8.4 | **Search everything** the person is allowed to see | M |
| 8.5 | **Saved filters** | S |
| 8.6 | **Dashboard by role**, with cards that can be hidden | M |
| 8.7 | **Weekly management report** on people, sales and money | M |
| 8.8 | **History page** for administrators: who changed what and when | M |
| 8.9 | **Print layouts** for every report | S |
| 8.10 | **Slack or Teams messages** for chosen events | M |

Data: `notification`, `user_preference`, `saved_filter`.

## Release 9: Security and data

Built on 2026-12-24 with migration `0013_security`. It adds tables and columns and keeps every
existing value. Because each device now has its own session, **everyone signs in once more after
this update**. Settings, Personal data and Users are under Gestão, for administrators.

- Two-step sign-in uses any authenticator app and works without a network. Each person turns it
  on in their profile and gets eight recovery codes. An administrator can require it of
  administrators or of everyone, after turning it on for themselves.
- The secret of each phone is made from `SECRET_KEY`, so a copy of the database gives no codes.
  Changing that key means linking the phones again; recovery codes keep working.
- The profile lists the devices that are signed in and ends any of them. A device not used for
  30 days is signed out.
- Everyone can download what the app keeps about them. Some years after someone leaves, an
  administrator can erase who they were. Hours, absences and expenses stay under a number,
  because totals and accounts depend on them. It is never automatic.
- Data is kept for five years after the last day unless an administrator changes it. The Labour
  Code asks for working-time records for five years (article 202) and the corporate tax code for
  receipts for ten (CIRC, article 123), which is why expenses keep their receipts. Confirm both
  with the company's accountant.
- A backup can run every day, keep a second copy elsewhere and remove old archives. Settings
  shows the last one, and administrators are told when one fails, is late or has no second copy.
- Settings holds the company name and the values that new accounts, invoices and subscriptions
  start with. Expense categories can be renamed, added and archived.
- New accounts need no password from the administrator. The app makes a link that works once,
  for seven days, and the administrator sends it. Several accounts can come from a CSV file.

Left for when there is something to connect: 9.1 needs a Cloudflare Access, Google or Microsoft
application to be set up, and 9.8 waits until another system needs the data. The second place
for backups still has to be chosen, because it belongs to whoever runs the server.

| ID | Feature | Size |
| --- | --- | --- |
| 9.1 | **Single sign-on**, using the Cloudflare Access identity or Google/Microsoft | L |
| 9.2 | **Two-step sign-in** for accounts that keep a password | M |
| 9.3 | **Active sessions** with the option to end them | S |
| 9.4 | **Personal data.** Export everything about a person, and anonymise after the retention period | L |
| 9.5 | **Scheduled backups** copied off the server, with an alert when one fails | M |
| 9.6 | **Settings page** for company name, defaults, categories and rates | M |
| 9.7 | **Staff import** from CSV | S |
| 9.8 | **API with personal tokens**, once another system needs it | L |

Data: `sign_in`, `recovery_code`, `backup_run`, `expense_category`.

## Rounds after Release 9

Each round first checks the whole app and fixes what it finds, then adds at most a few small
improvements. Every improvement is written here with its reason before it is built.

### Round 1: Checking everything (2026-12-24)

| Check | Result |
| --- | --- |
| Who may open or send each of the 249 addresses, tried by nine kinds of visitor | As designed. It is now a test, and a new address fails until it has a rule |
| Unusable values in every field, address and filter | One fault: an organisation that does not exist, sent with a meeting, gave a server error. It now gives a message |
| Two years of invented data for about 40 people | Nearly every page answers in under 0.2 seconds. The copy of someone's data looked up the same names for every line, and no longer does |
| Text left in Portuguese on English pages | None in 146 pages |
| Accessibility rules (WCAG 2.2 A and AA), light and dark, desktop and phone | No problems found by the automated check |
| Known vulnerabilities in the dependencies | None |

The tests prepare their database once for each run instead of once for each test, so CI finishes
sooner.

### Round 2: Easier to try (2026-12-24)

| Improvement | Why |
| --- | --- |
| What's new works as a list to try: versions fold, each person marks what they tried, and a comment can start from any item | Vânia reviews by trying the app. There are about 70 items over nine versions, with no way to know what is left, and a comment did not say which one it was about |
| Hours of the week keep their height on the home page | The chart stretched to match the card beside it |
| The profile shows the five most recent sessions, and the rest on request | The list pushed everything else down |
| Team links to a new account, for administrators | It is where one looks for it first |

### Round 3: Consistent figures and password links (2026-12-24)

| Check | Result |
| --- | --- |
| Compare hours, leave, expenses and sales across reports and exports | New tests compare the same records across pages and CSV files |
| Compare financial totals with the amounts shown in each row | Reports keep cents, including the monthly equivalent of annual subscriptions |
| Read large amounts on narrow screens | Financial summaries and report rows wrap when the values need more space |
| Open a changed password setup link | The app accepts only the original spelling of a valid token |

### Round 4: Access revocation, exports, DST and backup check hardening (2026-12-24)

| Check | Result |
| --- | --- |
| Company expenses and suppliers after Finance access is removed | Company bills and suppliers are hidden from former Finance editors in search, pages, receipts and suggestions, while their own claims stay visible |
| Spreadsheet safety on expected subscription payment CSV exports | Organisation names, plan names and notes neutralise formula prefixes |
| Subscription deletion with voided invoices, archived steps/deadlines and replaced files | Voided invoices block subscription deletion cleanly instead of failing, archived organisations/grants block finishing steps/deadlines, and replaced/deleted expense and invoice files are removed |
| Spring-forward DST gap times in the private calendar feed and CRM activity form | The `.ics` feed shifts nonexistent gap times cleanly instead of failing, and the activity form returns a validation message |
| Cash-flow forecast with `charges_from` and credit-note VAT rounding | Expected cash respects future `charges_from` dates, and partial credit-note VAT rounds halves up |
| Scheduled backup verification race in CI | The backup rehearsal waits for the scheduled run and retention pruning to complete instead of matching the prior one-shot run |

### Round 5: Query-string hardening and constant-query team views (2026-12-24)

| Check | Result |
| --- | --- |
| Adversarial query parameters (`endpoint`, `_method`, `_scheme`, `_external`) on paginated and CSV-exporting pages | Replaced untrusted `url_for(..., **request.args)` unpacking with a dedicated `query_url` helper so query parameters can never collide with Flask routing arguments |
| SQL query counts on team and administration views | Batched multi-person hours and vacation balance queries so `/picagens/equipa`, `/gestao/semana`, `/admin/utilizadores` and `/ferias/transitar` run in a constant number of queries regardless of team size |

### Round 6: Anonymisation, access-revocation and concurrency lock hardening (2026-12-24)

| Check | Result |
| --- | --- |
| Personal data copy and anonymisation across phone numbers, personal documents and training history | Deduplicated multi-edition document files in ZIP exports, marked `StaffRecord.phone` private, scrubbed historical phone/document/training details on anonymisation and blocked writing new staff records, trainings or checklists onto anonymised accounts |
| Access revocation on CRM event links and follow-up notifications | Prevented users without Comercial access from unlinking an event's organisation, and cleared `step-given` notifications when Comercial access is removed |
| Row-lock ordering and concurrent deletes on PostgreSQL | Locked opposite-direction project merges in ascending ID order, aligned grant parent-first locking on line/deadline edits, and re-fetched child records after parent/user locks in checklist, comment, medical-document and holiday routes |

### Round 7: Second-step auth, session tracking and timesheet guardrails (2026-12-24)

| Check | Result |
| --- | --- |
| Second-step sign-in during unconfirmed phone relink or concurrent account change | Required confirmed `two_step_since` in `two_step.accepts`, re-checked active status and session stamp after lock wait in `second_step`, and updated `SignIn.last_seen_at` via a direct SQL update so concurrent session revocation never fails |
| Project template tasks and duplicate rows in work logs and weekly timesheets | Blocked logging worked hours on template project tasks in `/tarefas/nova` and `/tarefas/semana`, rejected duplicate lines in a single weekly grid submission, and separated rejected correction notification keys from work-session keys |

### Round 8: Full-app responsive, accessibility, redirect and CLI recovery hardening (2026-12-24)

| Check | Result |
| --- | --- |
| Automated Chromium layout sweep across 70 routes at 320–1280px in Portuguese and English | Found horizontal overflow on `/subscricoes/pagamentos` at 761–840px and allowed charge action links to wrap on tablet widths so all 1,120 renders fit without overflow or console errors |
| Automated `axe-core` WCAG 2.2 AA audit across 70 routes in light and dark mode | Raised inactive-user table row contrast from 3.1:1 to 5.5:1 on light mode and underlined links inside `.notice` banners in both themes, eliminating all contrast and link-in-text-block violations |
| Document reader queries, redirect validation and operator CLI commands | Loaded active users once on `/documentos/`, rejected non-root percent-encoded `next` targets in `local_target`, refused operator recovery commands on anonymised accounts and cleared lockouts in `create-admin` |

### Round 9: WebKit sweep, PostgreSQL fuzzing, migration roundtrip and lock consistency (2026-12-24)

| Check | Result |
| --- | --- |
| Automated WebKit layout sweep across 70 routes at 320–1280px, PostgreSQL 17 adversarial GET/POST fuzzing (INT8 overflow IDs and NUL bytes across 845 requests) and full `0001..0013` PostgreSQL 17 migration roundtrip (`upgrade -> downgrade base -> upgrade`) | Zero overflows, zero console/page errors, zero HTTP 5xx responses and clean schema roundtrip |
| Client-side JavaScript translation coverage and row-lock refreshes | Added a regression test checking that all `leave-preview.js` strings are unique in `i18n.CLIENT_MESSAGES` and translated in `CATALOG`, and ensured every `with_for_update` route query uses `populate_existing=True` |

### Round 10: 45-person scale profiling, grants query fix and PostgreSQL CI speed (2026-12-24)

| Check | Result |
| --- | --- |
| SQL query counts and latency across 49 routes at 45-person scale | Eliminated O(N×M) N+1 queries on `/financas/financiamentos` by eager-loading grant lines/deadlines and aggregating approved spend per line in one SQL query (cutting 86 queries at 25 grants down to a constant count) |
| Local Docker Compose check (`scripts/check-compose.py`) and PostgreSQL 17 CI runner timeout | Verified fresh Compose init, migrations, login, persistence and HTTPS overlay locally; backed the disposable CI PostgreSQL container with `--tmpfs` so the 844-test PostgreSQL suite finishes well within CI timeouts |

### Round 11: Leave away-limit holiday handling and accountant ZIP edge cases (2026-12-24)

| Check | Result |
| --- | --- |
| Away-limit overlap warnings on holidays | Excluded national and company holidays from `leave.away()` crowded-day warnings so holidays are not flagged as over-limit working days |
| Accountant ZIP pack timestamps and eager loading | Clamped `ZipInfo` timestamps to 1980+ so pre-1980 historical months do not raise `ValueError`, and eager-loaded expense projects and credit-note invoices |

### Round 12: Date-boundary, overnight confirmation, template task and print-layout hardening (2026-12-24)

| Check | Result |
| --- | --- |
| Extreme date and month boundaries across calendar, attendance and sales reports | Rejected out-of-range `repeats_until`, skip days and month-closure form inputs (`1900..9998`), guarded `events.occurrences()` against `date.max`, and validated `/oportunidades/relatorio?ate=` before subtracting 364 days |
| Overnight month-boundary shifts, break durations and project template tasks | Included overnight shifts crossing into last month in `hours.to_confirm()`, prevented negative break totals on overlapping intervals, and suppressed notifications and repeat spawns on project template tasks |
| Print CSS audit across all 13 printable reports in light and dark mode at A4 width | Verified white background, dark ink, hidden chrome and zero clipped tables across all 26 renders in Linux Chromium |

### Round 13: Bank date bounds, charge lock ordering, forecast and office consistency (2026-12-24)

| Check | Result |
| --- | --- |
| Bank statement date boundaries and invoice charge lock ordering | Rejected out-of-range bank CSV movement dates (`1900..9998`) before persistence so suggestion windows cannot overflow, and locked the parent `Subscription` before `Charge` in `invoices.open_charge()` to match `subscriptions.py` |
| Revenue forecast, weekly late-task counts, office half-day absences and budget queries | Made `subscriptions.forecast()` honour future `charges_from`, excluded project template tasks from weekly overdue totals, treated combined morning+afternoon leave as a full-day absence in `office.present()`, eager-loaded `Budget.project` and added `populate_existing()` to `bring_up_to_date()` locks |

### Round 14: CRM query batching, workload scoping, copy-plan bounds and security/no-JS audit (2026-12-24)

| Check | Result |
| --- | --- |
| First-party JavaScript, progressive-enhancement forms and XSS/CSP audit across all templates and scripts | Confirmed zero `innerHTML`/inline handlers, strict nonce CSP, and full no-JS form fallbacks across calendar, leave, boards and conditional `data-when` forms |
| CRM repeating-event queries, workload history scan and template date-shift bounds | Added `selectinload(Event.skips)` to `customers._met_again()`, short-circuited empty `last_contacts([])`, scoped `projects.workload()` `TaskEntry` aggregation to open task IDs, and clamped extreme `copy_plan()` date shifts |

### Round 15: Two-step relink cleanup, feed serialization, money formatting and browser/backup checks (2026-12-24)

| Check | Result |
| --- | --- |
| Full Linux Playwright acceptance suites (`check-browser.py`, `--responsive`, `--business`), encrypted backup/restore (`check-backup.py`) and template POST CSRF scan | All three Linux browser suites passed, full backup/restore rehearsal passed, and zero POST forms lacked CSRF protection |
| Two-step relink, calendar feed concurrency, locked reads and negative `edit_money()` | Cleared stale recovery codes when starting a two-step relink, locked the user around calendar feed creation/revocation, added `populate_existing` to locked settings/document-reading/preference reads, and fixed negative-cent formatting in `edit_money()` |

### Round 16: Staff availability, preferences and account changes (2026-12-25)

| Check | Result |
| --- | --- |
| Two half days away and an existing remote day | Use the same full-day absence rule on the dashboard and in the office list. Limit vacation queries to requests that overlap the year. |
| Concurrent changes to preferences, saved filters and accounts | Serialize preference and filter writes per person. Lock administrators and the edited account in the same order as team changes and check again for anonymisation. |
| Retention and two-step sign-in | Keep data when the retention date would be beyond year 9999. Show the sign-in prerequisite in English when selected. |
| Holiday and weekend sample data | If an example falls entirely on days off, include the next working day so medical leave and its proof are available to try. |
| Test duration | Split the suite across three independent processes on each CI database, keeping a single runner for both. |

### Round 17: Leave estimates and the approval list (2026-12-25)

| Check | Result |
| --- | --- |
| Leave entered after the carryover deadline | Include the part covered by carried days when previewing a request for earlier dates, so the estimate matches the saved balance. |
| People away at the same time | Check mornings and afternoons separately. Two colleagues away on opposite halves of a day do not overlap. |
| Review list with several requests | Load overlapping absences together and calculate balances once per year instead of querying them for each request. |

### Round 18: Former team members (2026-12-25)

| Check | Result |
| --- | --- |
| Leave and attendance after a person leaves | Apply the same active team rule to the review queues, individual pages, exports and decisions. Administrators can still settle outstanding requests. |
| Reassignment while a decision is in progress | Lock the reviewer and employee in order, then check authority again before recording a decision. |
| Concurrent reviews and month closing | Keep account changes serialized while allowing another transaction to reference the same reviewer when closing a month. |

### Round 19: Pending review notifications (2026-12-25)

| Check | Result |
| --- | --- |
| Reporting line or account changes | Move pending leave and correction notices to the current reviewer. Medical leave remains with administrators, and each recipient's notification settings still apply. |

### Round 20: Confirmed months and holiday or schedule changes (2026-12-25)

| Check | Result |
| --- | --- |
| Schedule, hire date and company holiday changes | Reopen only confirmed months whose expected or worked hours actually changed, keep closed months frozen including their first counted day, and prevent closing if a confirmed month drifted. |
| Pending attendance moves across months and midnight shifts | Block confirming or closing both the original and proposed months of a pending correction, and exclude zero-duration midnight boundaries when checking closed months. |

### Round 21: Constant-query finance and budget views (2026-12-25)

| Check | Result |
| --- | --- |
| Finance overview and budgets as agreements and budgets grow | Aggregate approved and pending spend across budgets in one SQL query and eager-load subscription charges in expected cash-flow forecasts. |

### Round 22: Timer and timesheet task visibility (2026-12-25)

| Check | Result |
| --- | --- |
| Running timer after losing access or converting a project to a template | Keep the stop control available without disclosing the task title or link, and save elapsed time as a standalone work-log entry. |
| Weekly timesheet and work-log edits after losing task access | Display the recorded entry title instead of the updated task title, prevent copying or adding new days onto the inaccessible task, and omit it when pulling lines from the previous week. |

### Round 23: Stale notices, calendar feed updates and personal data export scoping (2026-12-25)

| Check | Result |
| --- | --- |
| Task, mention, milestone and document notifications after access loss or status changes | Clear task, mention and milestone notifications when members leave a project, a projectless task is reassigned away, a project becomes a template, a project lead changes or a milestone is finished or deleted; clear document reading reminders when a document is archived or no longer requires confirmation. |
| Self-service personal data export across restricted records | Redact organisation links without Comercial access, grant/recurring links without Finance access, and inaccessible or renamed task references in a user's own data copy while keeping full administrator exports intact. |
| Calendar feed last-used timestamp updates | Update `CalendarFeed.last_used_at` via a conditional SQL update matching `token_hash` so concurrent feed rotation or revocation never causes ORM conflicts. |

### Round 24: Settling date and reminder notifications across business and people workflows (2026-12-25)

| Check | Result |
| --- | --- |
| CRM files and archived organisations | Forget expiring file notices on deletion and settle open follow-up and file notices when an organisation is archived. |
| Subscriptions, invoices, bills and grant deadlines | Settle or forget renewal, late-charge, overdue-invoice, supplier-bill and grant-deadline notices when confirmed, paid, linked, cancelled, voided, archived or deleted. |
| Training certificates, staff checklists and equipment returns | Forget training/certificate and checklist notices on deletion, and settle checklist and equipment-return alerts as soon as the last step is ticked or the item is returned. |

### Round 25: Bank reconciliation query batching and CSV formula safety (2026-12-25)

| Check | Result |
| --- | --- |
| Bank statement reconciliation queries as unmatched and matched movements grow | Batch expense, payment and open-invoice suggestions across the page into at most three SQL queries and eager-load matched payment/invoice/expense relations on `/financas/banco`. |
| Spreadsheet safety on custom expense categories and customer tax numbers | Neutralise formula prefixes on admin-defined expense category names in `/despesas/empresa/exportar` and on customer tax numbers in `/organizacoes/exportar`. |

### Round 26: Profile/2FA session-stamp races and feedback query batching (2026-12-25)

| Check | Result |
| --- | --- |
| Concurrent account reset or deactivation during profile, password or two-step updates | Lock the account row and re-verify active status and session stamp before applying profile, password or two-step changes, and handle database errors cleanly on `/login/codigo`. |
| Feedback list queries as distinct authors and reviewers grow | Eager-load `Feedback.user` and `Feedback.reviewer` on `/comentarios/` so query count stays constant. |

### Round 27: Charge-notice cleanup, partial 2FA reset, CSV NIF deduplication and CRM detail queries (2026-12-25)

| Check | Result |
| --- | --- |
| Obsolete unpaid subscription charges removed during charge sync | Forget `charge-late:` notifications when `sync_charges` deletes an unpaid charge that is no longer expected. |
| Administrator two-step reset during an unconfirmed phone relink | Clear `two_step_salt` and revoke active sessions even when `two_step_since` is not yet confirmed. |
| Customer CSV import with repeated tax numbers and CRM detail page queries | Deduplicate rows sharing a tax number within the same CSV file onto one organisation, and eager-load `Activity.author`, `Event.created_by` and `RecordChange.actor` on `/organizacoes/<id>`. |

### Round 28: Bank-line expense race, notice cleanup and weekly template exclusion (2026-12-25)

| Check | Result |
| --- | --- |
| Sample-data edge dates, translation parity, PostgreSQL INT4 overflow and 348-render Linux Chromium responsive sweep | Passed across 7 DST/leap/year-boundary dates, 0 missing EN keys, 0 HTTP 5xx on overflow probes, and 0 layout/console issues across 58 populated routes x PT/EN x 320/768/1280px. |
| Bank-line expense race, recurring-cost bill notices, demoted-admin mentions, project merge notices and weekly template counts | Reject creating a company expense from an already-handled or non-debit bank line with `409`, settle `bill:` notices when `edit_company` marks a bill paid, forget `bill:` notices for deleted future recurring expenses on refill, prune inaccessible task/mention notices on admin demotion, forget stale milestone/template notices on project merge, exclude template tasks and milestones from weekly work totals, and skip removed files in the accountant ZIP stream. |

### Round 29: Announcement/training notice isolation, document & HR settlements, timesheet pull filter and invoiced charge deduplication (2026-12-25)

| Check | Result |
| --- | --- |
| Announcement deletion vs training notices | Removed an accidental `notices.forget` call on `training:`/`certificate:` inside `delete_announcement` that deleted training reminders sharing the same numeric ID. |
| Document confirmation and HR record settlements | Settle `document:<id>` immediately on confirmation for `next=/`, and settle resolved `lead:`, `contract:` and `probation:` alerts when HR updates a staff record. |
| Timesheet previous-week pull, invoiced late charges and personal export null-file guard | Omit closed/inaccessible standalone project lines from `?linhas=anteriores`, exclude invoiced charges from Finance's late-subscription dashboard/daily notices so they are not double-counted against overdue invoices, and skip concurrently removed files in personal data exports. |

### Round 30: PostgreSQL 17 lock-order deadlocks, schema parity, NUL-byte and accessibility audits (2026-12-25)

| Check | Result |
| --- | --- |
| Project member removal vs concurrent task edit deadlock on PostgreSQL 17 | Reproduced 6/6 deadlocks (`Project -> Task` vs `Task -> Project`) and eliminated them by locking projects in ascending ID order before locking tasks in `todo.py`, and ordering task updates by `Task.id` in `projects.py`. |
| Invoice voiding (`release_charges`) vs concurrent subscription edit deadlock on PostgreSQL 17 | Reproduced 6/6 deadlocks (`Invoice -> Charge -> Subscription` vs `Subscription -> Charge`) and eliminated them by adding `invoices.lock_invoice()` so `invoices.*` and `finance.match_line` always lock linked subscriptions in ascending ID order before the invoice. |
| Schema parity, NUL-byte fuzzing, dark/no-JS/WebKit and WCAG 2.2 AA sweeps | Confirmed 0 Alembic-vs-model metadata diffs on PostgreSQL 17, 0 HTTP 5xx on PostgreSQL NUL-byte probes, 0 layout/leak issues in Chromium dark/no-JS and WebKit hidden-timer sweeps, and 0 contrast/ARIA/landmark failures across 114 light+dark `axe-core` page audits (only `label-content-name-mismatch` on language buttons). |

### Round 31: Second-step auth and organisation-subscription PostgreSQL 17 deadlocks (2026-12-25)

| Check | Result |
| --- | --- |
| Second-step sign-in vs concurrent admin password reset deadlock on PostgreSQL 17 | Reproduced 7/8 deadlocks (`LoginThrottle -> User` vs `User -> LoginThrottle` causing HTTP `503`) and eliminated them by locking `User` before its `LoginThrottle` row in `authentication.second_step()`, matching `admin.edit_user` and `choose_password`. |
| Organisation merge vs concurrent subscription trial conversion deadlock on PostgreSQL 17 | Reproduced 6/6 deadlocks (`Organisation -> Subscription` vs `Subscription -> Organisation`) and eliminated them by locking `Organisation` before `Subscription` in `subscriptions.agreement()`, also preventing edits racing with organisation archiving. |

### Round 32: Non-key organisation locking on PostgreSQL 17 and travel claim total cap (2026-12-25)

| Check | Result |
| --- | --- |
| Organisation merge vs concurrent project/invoice edit deadlocks on PostgreSQL 17 | Reproduced 6/6 deadlocks each (`FOR UPDATE` on `organisation` blocking `FOR KEY SHARE` from `record_change.organisation_id` FK checks while merge updated child rows) and eliminated them by locking `Organisation` with `FOR NO KEY UPDATE` (`with_for_update(key_share=True)`) in `customers.py` and `subscriptions.py`. |
| Travel expense claim total overflow check | Enforce `MAXIMUM` on computed `units * cents` in `expenses.travel()` before saving, matching invoices and subscriptions. |

### Round 33: Concurrent unique/foreign-key conflict handling and detail-history eager loading (2026-12-25)

| Check | Result |
| --- | --- |
| Project merge vs concurrent expense reassignment (`ForeignKeyViolation`) and duplicate unique-key races | Added an `IntegrityError` handler in `app/__init__.py` that rolls back and returns `409 Conflict` for concurrent unique (`23505`) and foreign-key (`23503`) violations while still propagating `NOT NULL`/`CHECK` bugs. |
| Record history queries on detail pages | Eager-loaded `RecordChange.actor` across all 10 remaining detail/history routes (`projects`, `todo`, `invoices`, `expenses`, `subscriptions`, `equipment`, `documents`, `people`, `attendance`, `leave`). |

### Round 34: Non-key user locks on PostgreSQL and admin review-list eager loading (2026-12-25)

| Check | Result |
| --- | --- |
| Cross-admin deadlocks on `User` row locks (`close_month`, `attendance.correct`, `admin.new_link`) | Reproduced 8/8 PostgreSQL 17 deadlocks each (`FOR UPDATE` on `user` blocking `FOR KEY SHARE` from `month_closure.closed_by_id`, `attendance_audit.actor_id`, `work_session.edited_by_id`, and `record_change.actor_id`) and eliminated them by using `FOR NO KEY UPDATE` (`key_share=True`) across all `User` row locks (`attendance.lock_users`, `people.lock_team`, `admin.edit_user`, `admin._other_account`, `settings.anonymise`, `authentication.second_step`, and `auth` profile/2FA/password flows). |
| Admin review lists and audit history queries | Eager-loaded `LeaveRequest.user` in `leave.waiting`, `AttendanceRequest.user`/`session` in `attendance_requests.waiting`, `WorkSession.edited_by` in `attendance.sessions_between`, `AttendanceRequest.reviewer` in `attendance.page`, and audit `actor` in `leave._history` and `attendance.history`. |

### Round 35: Immediate notice settlement for month confirmation/closure and resolved or postponed deadlines (2026-12-25)

| Check | Result |
| --- | --- |
| Month confirmation and reopened-month notifications | Settled `month:{YYYY-MM}` and `reopened:{YYYY-MM}` for the employee immediately in `hours.confirm()` and `hours.close()`, preventing sticky unread `reopened:` decision notices after re-confirming. |
| Renewed certificates and postponed deadlines | Settled superseded/extended `training:`/`certificate:` notices in `people.edit_training`, and settled `deadline:`, `milestone:`, `bill:`, `invoice-late:`, `step:`, and `task-due:` notices immediately when their due date is moved outside the alert window. |

### Round 36: Mention bell settlement, unseen-mention query batching, max-year repeat safety and subscription notice settlement (2026-12-25)

| Check | Result |
| --- | --- |
| Task `@mention` bell settlement and dashboard query scaling | Settled `mention:{task.id}` for the viewer in `todo.mark_seen()` when opening a mentioned task, and eager-loaded `TaskComment.author`, `TaskComment.task`, `Task.project`, and `Project.members` in `todo.unseen()` to keep dashboard mention queries constant. |
| Repeating task year-9998 overflow guard | Guarded `todo.next_date()` and `todo.move()` against `OverflowError`/`ValueError` past `9998-12-31`, skipping follow-up task creation instead of returning HTTP 500. |
| Subscription renewal and late-charge notice settlement | Settled `charge-late:` in `subscriptions.sync_charges()` when extended `payment_days` moves `due_on >= today`, and settled `renewal:` in `subscriptions.edit()` when updated trial/term conditions move outside the 60-day alert window. |

### Round 37: Constant-query CRM dashboard cards, organisation detail and personal expenses, plus PG17 migration roundtrip verification (2026-12-25)

| Check | Result |
| --- | --- |
| Commercial dashboard cards (`expiring_files`, `due_follow_ups`), `/organizacoes/<id>`, and `/despesas/` N+1 queries | Eager-loaded `OrganisationFile.organisation`/`file`, `FollowUp.organisation`, organisation detail collections (`owner`, `tag_rows`, `contacts`, `follow_ups.assignee`, `files.file`, `opportunities`, `pilots`, `subscriptions.changes.plan`, `projects.lead`), and `Expense.project` on personal claims. |
| Full PostgreSQL 17 migration roundtrip (`base -> 0013_security -> base -> 0013_security`) | Verified clean upgrade, full downgrade to `base`, and re-upgrade on PostgreSQL 17. |

### Round 38: Constant-query detail pages for recurring costs, staff, equipment, events and invoices, plus full browser acceptance (2026-12-25)

| Check | Result |
| --- | --- |
| Detail and recurring-cost list N+1 queries | Eager-loaded `RecurringCost.project` on `/financas/recorrentes`, `Training.file` / `StaffChecklist.steps` / `LeaveRequest.documents.file` on `/equipa/<id>`, `Equipment.loans.user` on `/equipamento/<id>`, `Event.guests.user` / `created_by` / `organisation` / `skips` on `/calendario/evento/<id>`, and `Invoice.payments.bank_line` / `organisation` / `file` / `charges` on `/faturas/<id>`. |
| Full Linux Playwright browser, responsive, and business acceptance suites | Re-verified `check-browser.py`, `--responsive`, and `--business` across Chromium and WebKit on desktop and mobile (including no-JS flows): 100% pass. |

### Round 39: CSV formula safety, bank CSV formats, backup DST schedule and task/document detail queries (2026-12-25)

| Check | Result |
| --- | --- |
| CSV neutralization, bank CSV edge formats, backup DST scheduling, and task/document detail queries | Fixed `csv_text()` and `plain_text()` so leading tabs/CR/LF are neutralized and roundtrip cleanly without stripping non-formula quotes; allowed Portuguese bank dash/em-dash/en-dash empty cells, accounting parentheses negatives, and UTF-8 BOM in `bank.read_statement()`; fixed `docker/backup/backup.sh` `due()` across Europe/Lisbon DST transitions by resolving yesterday's local date from local noon; eager-loaded task comments/mentions/authors on `/a-fazer/<id>` and document editions/files/authors on `/documentos/<id>`. |

### Round 40: Project merge fidelity, dated training/retention/renewal notice settlements, and subscription query batching (2026-12-25)

| Check | Result |
| --- | --- |
| Project merge zero-value preservation and inherited-lead milestone notices | Preserved explicit €0.00 `value_cents` during `projects.merge()` instead of overwriting falsy zero, and resolved `keep.lead` before pruning `other.lead`'s milestone notices so an inherited lead keeps their alerts. |
| Training expiry key versioning, retention notice settlement, and subscription undo settlement | Included `:{expires_on}` in `training:` date-alert keys so edited expiry dates re-notify after reading and settled prior expiry keys on edit; settled `retention:` notices immediately when `left_on`, reactivation, or higher `RETENTION_YEARS` postpones retention; settled `renewal:` notices when undoing a subscription change leaves the renewal window. |
| Subscription detail and expected-payments N+1 queries | Eager-loaded `Subscription.organisation`, `changes.plan`/`actor`, and `charges.invoice` on `/subscricoes/<id>` and `Charge.invoice` in `subscriptions.expected_payments()` so both views stay constant-query as changes and invoiced charges grow. |

### Round 41: CRM owner/merge notice settlement, HR status-change alerts, step rescheduling and BOM-safe CSV imports (2026-12-25)

| Check | Result |
| --- | --- |
| Account deactivation and reactivation HR alert settlement | Settled active-only HR alerts (`contract:`, `probation:`, `lead:`, `certificate:`) immediately on user deactivation, and settled inactive-only alerts (`loan:`, direct-report `lead:`) immediately on reactivation. |
| CRM organisation owner changes, merges, follow-up rescheduling and UTF-8 BOM CSV imports | Settled `file:` and `renewal:` notices for former owners when changing organisation ownership or merging organisations; settled superseded `step:<id>:<old_date>` notices when rescheduling overdue follow-ups; stripped leading UTF-8 BOM in `csv_files.read_rows()` so direct-text imports parse headers reliably. |

### Round 42: Anonymised-account write guards, ZIP timestamp ceiling, leave-map eager load and 2FA session cleanup (2026-12-25)

| Check | Result |
| --- | --- |
| Writing new records onto anonymised accounts | Blocked creating new leave requests, uploading medical leave proofs, recording/editing attendance, and saving work-log or weekly timesheet entries onto anonymised accounts (`user.anonymised_at`). |
| Accountant ZIP post-2107 timestamps, leave map queries and 2FA linking state | Clamped `ZipInfo` timestamps in `finance.accountant_pack()` to `1980..2107` so months after 2107 do not raise `struct.error`; eager-loaded `LeaveRequest.user`/`User.record` in `leave.team_map()`; cleared `session["linking"]` once two-step confirmation succeeds. |

### Round 43: Non-key parent row locks on PostgreSQL 17 and full 60-route SQL scaling sweep (2026-12-25)

| Check | Result |
| --- | --- |
| Project merge vs concurrent source-expense and budget edits on PostgreSQL 17 | Reproduced 8/8 deadlocks (`FOR UPDATE` on `project` blocking `FOR KEY SHARE` FK checks from `expense`/`budget` updates while merge reassigned child rows) and eliminated them (0/24 across 3 scenarios) by using `FOR NO KEY UPDATE` (`key_share=True`) across `Project`, `Task`, `Subscription`, `Invoice`, `Plan`, `Expense` and finance parent locks. |
| Automated 60-route SQL query scaling sweep across Releases 1–9 | Verified all 60 GET routes stay constant-query (`0` routes growing with seeded data volume). |

### Round 44: Input digit hardening, closed-project milestone settlement and rescheduled date notices (2026-12-25)

| Check | Result |
| --- | --- |
| Non-ASCII/oversized digit parsing on task filters, own-profile birthday and `parse_hours()` | Fixed HTTP 500 on `/a-fazer/?pessoa=` for non-ASCII or >4,300-digit values (`isascii()` and length guard), prevented `OverflowError` on oversized `birth_day` in `/equipa/os-meus-dados` so inline form validation renders cleanly, and added `re.ASCII` to `HOURS` in `app/utils.py`. |
| Closing projects and rescheduling in-window dated notices | Settled `milestone:` notices when a project is marked `concluido`, and settled superseded dated notice keys when rescheduling in-window milestones, tasks, staff contract/probation dates, company bills, grant deadlines and overdue invoices. |
| Full Compose integration, PG17 migration/metadata parity, edge-date sample data and authenticated POST fuzzing | Verified `scripts/check-compose.py`, PG17 `head -> base -> head` with 0 Alembic metadata diffs, `sample_data.fill()` across leap-day/DST/year-end dates, 332 PT/EN sample-data GET renders and 825 authenticated PG17 POST probes (0 HTTP 5xx). |

### Round 45: Subscription/closed-merge notice settlements and anonymised-account form guards (2026-12-25)

| Check | Result |
| --- | --- |
| Rescheduled subscription renewals, overdue charges and merges into closed projects | Settled superseded dated `renewal:` and `charge-late:` notices when subscription edits, undos or `payment_days` changes move the date while remaining in the alert window, and settled merged `milestone:` notices when an open project is merged into an already-closed project. |
| Anonymised-account guards in leave preview and work-log/attendance forms | Refused leave previews and work-log entry edits/reassignments on anonymised accounts (`404`), and omitted anonymised accounts from the admin user selectors on `/tarefas/nova` and `/picagens/nova`. |

### Round 46: Template-task mention suppression, expense payment date validation and full demo-upgrade rehearsal (2026-12-25)

| Check | Result |
| --- | --- |
| Project template mentions, invalid `paid_on` on quick expense payment and `copy_plan()` upper bound | Suppressed `@mention` records and notifications on project template tasks in `todo.comment()`, excluded template tasks from `todo.unseen()` when a project is converted to a template, rejected invalid non-empty `paid_on` dates in `expenses.pay()` instead of falling back to today, and capped `copy_plan()` date shifts at `9998-12-31`. |
| Full demo-upgrade rehearsal (`scripts/check-demo-update.py --from 88b81e5`), 36-run PG17 concurrency stress test, shellcheck and template/CSRF/i18n audits | Verified upgrading `0003_staff -> 0013_security` with 3 broken-release rollbacks, encrypted `age` backup verification and `sample-data` via the restricted web role; confirmed 0 deadlocks/errors across 6 multi-route PG17 concurrency scenarios, 0 `shellcheck` warnings, 84/84 POST forms CSRF-protected, 0 broken `url_for` endpoints and 0 missing EN catalog entries. |

### Round 47: Anonymisation `@mention` scrubbing, ASCII NIF validation, email parity and 1,820-render browser + 7-role audits (2026-12-25)

| Check | Result |
| --- | --- |
| GDPR anonymisation of task `@mentions`, Portuguese NIF ASCII validation and admin email regex parity | Updated `personal.anonymise()` to scrub case- and accent-insensitive full-name `@mentions` across comments plus first-name `@mentions` on `TaskMention`-linked comments (matching `todo.mentioned()`), added `re.ASCII` to `valid_portuguese_tax_number()`, and aligned `admin.edit_user()` email validation with `forms.EMAIL` (rejecting `,`/`;`). |
| Full 144-route Linux Chromium + WebKit populated sweeps and 7-role non-admin audit | Verified 1,400 Chromium renders (PT/EN × light/dark × 320/768/1280px) and 420 WebKit renders (320/768/1280px) with 0 overflows, 0 console/page errors, 0 duplicate IDs and 0 broken images, plus 1,141 GET requests across 7 non-admin roles with 0 HTTP 5xx and 0 view-only POST forms exposed. |

### Round 48: Print-mode dark-theme isolation, team CSV template formula safety and inactive-member project guards (2026-12-25)

| Check | Result |
| --- | --- |
| Print-mode stylesheet scoping, CSV template formula neutralization, inactive-member project guards and past-date expense payment feedback | Scoped `dark-mode.css` to `media="screen"` in `base.html` so printing in dark mode keeps full contrast on paper (fixing pale `#b4c6bd` table headers), applied `csv_text()` to `admin.import_template()` cells (`+351 ...` and manager email), blocked inactive assignees from joining projects in `todo.edit()` and excluded inactive members when copying a project in `projects.edit()`, and distinguished pre-window dates from future dates in `expenses.pay()`. |
| Print-mode (light & dark), no-JS end-to-end and official Linux Playwright browser checks | Verified 0 print-mode contrast/dark-background/overflow issues across 13 printable reports in light and dark themes, 100% no-JS workflows (login, language switch, clock-in/out, calendar, navigation, logout), and full Linux Playwright browser, responsive and business suites. |

### Round 49: Anonymised-record mutation/queue guards, skipped CRM meeting contacts and weekly/notice query batching (2026-12-25)

| Check | Result |
| --- | --- |
| Anonymised-account guards across attendance, leave and work-log mutations and pending queues | Blocked voiding (`attendance.void` / `attendance.delete`), reviewing (`attendance_requests.review`, `leave.transition`) and deleting (`tasks.delete`) records of anonymised accounts with 404, and excluded anonymised accounts from pending leave/correction queues and `weekly._now()` pending counts. |
| Skipped repeating CRM meetings and `weekly._now()` / `coming._found()` query efficiency | Filtered `Event.repeats == ""` in `customers._contacted_since()` and `customers.last_contacts()` so skipped `EventSkip` occurrences are not counted as CRM contacts while ended historical series remain visible; reordered `finance.attention()` before `subscriptions.all_subscriptions()` in `weekly._now()` to avoid post-commit N+1 subscription reloads, and eager-loaded `Milestone.project` in `coming._found()`. |

### Round 50: Dashboard post-commit reload elimination, TOTP URI slash escaping, completed follow-up notices and trial-end range feedback (2026-12-25)

| Check | Result |
| --- | --- |
| Dashboard query efficiency, 2FA QR URI encoding, completed follow-up notifications and subscription trial validation | Moved `finance.attention()` before dashboard ORM card queries in `dashboard.index()` so daily `bring_up_to_date()` commits do not expire already-loaded rows before template rendering; escaped `/` with `safe=""` in `two_step.picture()` `otpauth://totp/` URIs; suppressed `step-given:` notifications when reassigning already-completed follow-ups in `customers.edit_step()`; and reported the valid date range when `trial_ends_on` exceeds 3 years in `subscriptions.new()`. |

### Round 51: CLI `create-admin` email/notice parity, redirect DEL filtering and Compose/backup re-verification (2026-12-25)

| Check | Result |
| --- | --- |
| `create-admin` CLI validation & reactivation notice cleanup, and `local_target()` control-character hardening | Aligned `flask create-admin` email validation with `forms.EMAIL`, settled `retention:`/`loan:`/`lead:` notices and reset access notices/reviews when reactivating or promoting an existing account via CLI (matching `admin.edit_user()`), and rejected ASCII DEL (`0x7f` / `%7f`) in `i18n.local_target()`. |
| Isolated Docker Compose integration (`scripts/check-compose.py`) and encrypted backup/restore (`scripts/check-backup.py`) | Re-verified fresh Compose init, restricted web DB role, CSRF/login, repeated migrations, replacement persistence, HTTPS-cookie overlay, daily backup schedule, verified second copy, retention, corrupt/wrong-key rejection and full isolated PG17 restore. |

### Round 52: Invoicing archived-customer subscription charges, batched team attendance export and static/invariant audits (2026-12-25)

| Check | Result |
| --- | --- |
| Former-customer charge invoicing, batched attendance CSV export and concurrent merge test | Included `charge.subscription.organisation` in `invoices.edit()` so Finance can register an invoice for a former (archived) customer's remaining unpaid subscription charge, batched `WorkSession` queries in `attendance.export()` so `/picagens/exportar?todos=1` runs in constant queries instead of N+1, and tightened `test_organisation_merge_and_concurrent_project_or_invoice_edit_do_not_deadlock` to accept valid 400 rejection when the concurrent merge archives the source organisation first and verify the post-race DB invariants. |
| Translation catalog, FK index, template security, DST overnight split and credit-note VAT audits | Verified 0 catalog conflicts, 0 placeholder mismatches, 0 missing EN strings across Python AST and Jinja templates, 0 unindexed foreign keys, 0 unsafe `target="_blank"`/`<img>`/`password` template attributes, exact DST overnight session splits (4h spring-forward, 6h fall-back) and exact partial credit-note VAT rounding in `finance.accountant_pack()`. |

### Round 53: Read-only history and staff checklists (2026-12-25)

| Check | Result |
| --- | --- |
| Anonymised accounts | People, Users, Attendance, Work logs and Leave keep history accessible without offering edits to retained records or email links to placeholder addresses. Attendance edits and weekly timesheets return 404 for anonymised accounts. |
| Inactive managers | Employees see the manager’s name. People viewers who can open the record still get the link. |
| Completed steps | The profile fetches the people who completed the steps with the checklist. Adding five distinct completers no longer adds five queries. |

### Round 54: Monthly attendance after anonymisation (2026-12-25)

| Check | Result |
| --- | --- |
| Individual and bulk actions | An anonymised person's sheet remains readable. Close and reopen actions return 404, and the team button counts and closes only eligible confirmations. |
| Holiday changes | A person who can no longer confirm a month keeps the hours already confirmed. Changing a holiday no longer resets that confirmation or changes its totals. |

### Round 55: Backup retention and freshness (2026-12-25)

| Check | Result |
| --- | --- |
| Renamed and empty files | A manually preserved archive survives retention in both locations. A fresh manual file or empty archive cannot mask an overdue backup or skip the catch-up run. Cleanup removes stale temporary files while preserving unrelated hidden archives. |

### Round 56: Personal data export queries (2026-12-25)

| Check | Result |
| --- | --- |
| Attendance and leave history | Audit CSVs keep the original record numbers without loading each shift or request a second time. Adding three shifts and three absences now takes the same number of queries. |

### Round 57: Hours after leaving the company (2026-12-25)

| Check | Result |
| --- | --- |
| Last day and month confirmation | The last day counts. Later shifts still appear as worked time without adding scheduled hours. Editing the last day reopens a confirmation only if its hours change. Closed months keep their saved figures. |

### Round 58: What remains after anonymisation (2026-12-25)

| Check | Result |
| --- | --- |
| Before erasing a record | Administrators can correct an open shift directly from the confirmation page. The page explains which mentions change, where names may remain and which text search omits. |
| Before sharing a copy | The administrator download can include restricted references and the leaving checklist. The page distinguishes it from the employee’s own download. |

### Round 59: Notification queries (2026-12-25)

| Check | Result |
| --- | --- |
| Invitations and daily reminders | Each group invitation and each person's daily reminder list use one preference lookup and one batch write when there are recipients. Repeated dates keep their read status, and muted or inactive recipients are skipped. |

### Round 60: Personal names in history and notifications (2026-12-25)

| Check | Result |
| --- | --- |
| Names containing commas | Erasing a person whose name includes a comma replaces their full name in project membership history. Notifications naming other people with the same prefix remain available. |

### Round 61: Administrator account defaults (2026-12-25)

| Check | Result |
| --- | --- |
| New administrator and promotion | `create-admin` applies the daily hours and annual leave chosen in Settings only to new accounts. Existing staff keep their individual values when promoted. |

### Round 62: Unread notifications on each page (2026-12-25)

| Check | Result |
| --- | --- |
| Opening a profile with unread tasks and an invitation | The badge counts unread notifications by destination without loading their text. When the current endpoint has unread items, a second query fetches only their IDs and link details for comparison. Opening one task leaves the other task and invitation unread. |

### Round 63: Finance reminders after a gap (2026-12-25)

| Check | Result |
| --- | --- |
| First visit after several weeks away | Finance readers see reminders for overdue subscriptions and recurring bills on their first page, even when two people open Notifications together. The daily scan waits for outstanding payments and costs to be created. |

### Round 64: Daily subscription checks (2026-12-25)

| Check | Result |
| --- | --- |
| A day with no new periods | The daily check loads changes and charges in batches and updates the checked date together. One and five agreements take the same number of statements. Unchanged due dates leave notifications alone, and open forms keep their versions. |

### Round 65: Recurring cost checks (2026-12-25)

| Check | Result |
| --- | --- |
| Several costs on the same day | One lookup checks dates already occupied for each cost, including cancelled entries. A single update advances the checked dates. A day without new expenses takes three statements for one or five costs. |

### Round 66: Reviewing timer entries (2026-12-25)

| Check | Result |
| --- | --- |
| Stopping or switching tasks | A timer left running for more than 12 hours opens the previous entry for review even when the next timer has started. If the daily entry would exceed 24 hours, the page explains the limit and asks for review instead of reporting the full elapsed time as logged. |

### Round 67: Workload across half days (2026-12-25)

| Check | Result |
| --- | --- |
| A 12-hour task due on Monday with Friday afternoon off | The plan assigns four hours to Friday and eight to Monday, avoiding a false overload. When no time is available before the deadline, all remaining hours still appear this week. |

### Round 68: Task card counts (2026-12-25)

| Check | Result |
| --- | --- |
| A board with several comments and checklist items per task | Cards show the counts with two grouped queries. Only the six tasks shown on the home page are fetched for that list. Comments and checklist text remain available when opening a task. |

### Round 69: Saving a long weekly timesheet (2026-12-25)

| Check | Result |
| --- | --- |
| A new line after 200 tasks | An invalid last line stops the entire save. Correcting it saves the first and last entries together. Tasks are loaded in batches and validation errors reuse the displayed names and IDs after releasing the lock. |

### Round 70: Weekly edits after a second record appears (2026-12-25)

| Check | Result |
| --- | --- |
| A second entry arrives while someone edits or clears a cell | The whole save stops. The form shows the updated total and a link to the records, and retains edits to other days for review. A new submission can save those days separately. |

### Round 71: Correcting a new timesheet line (2026-12-25)

| Check | Result |
| --- | --- |
| Hours submitted without a title | The same row stays editable with its project, hours and a labelled title error. Filling in the title saves the week, including without JavaScript. |

### Round 72: Multiword search (2026-12-25)

| Check | Result |
| --- | --- |
| Twelve matching task titles with the strongest matches last | Each title is normalised once. Results keep their original order within each priority, the best eight links are built and the count includes every match. |

### Round 73: Office days during approved leave (2026-12-25)

| Check | Result |
| --- | --- |
| A full day away or two approved halves | Only the person affected sees the reason the office button is unavailable. An older form checks again after locking the account, so it cannot confirm or add an office day during that absence. |

### Round 74: The first weekend visit (2026-12-25)

| Check | Result |
| --- | --- |
| Nobody has marked Saturday or Sunday | The weekend control offers eligible dates without adding empty cards. A one-off visit appears on the week's grid and can be removed there, leaving the person's usual days unchanged. |

### Round 75: Contact preferences in CSV imports (2026-12-26)

| Check | Result |
| --- | --- |
| A new contact appears twice in one file | An opt-out on either row is retained. The preview flags the contact and the saved record omits direct email and phone links. Existing contacts stay unchanged. |

### Round 76: Matching imported organisations (2026-12-26)

| Check | Result |
| --- | --- |
| Duplicate names or conflicting tax numbers | Import checks the names and tax numbers in each group against active organisations. Ambiguous groups are flagged in the preview and skipped. A unique tax number can still match a renamed organisation. |

### Round 77: Contact matching in long imports (2026-12-26)

| Check | Result |
| --- | --- |
| A file with 54 contact rows, imported twice | Matching uses the organisation, normalised name and email. Different email addresses remain distinct, missing addresses still match the first contact with that name, and a repeat import adds no duplicates. |

### Round 78: skip work for hidden dashboard cards (2026-12-26)

| Check | Result |
| --- | --- |
| Hide every card, then restore just the hours summary for a person without direct reports. | The clock, invitations and announcements stay available. Hidden cards skip team absences, office plans, celebrations, approvals, project choices and monthly totals. The summary still counts today’s own entries without loading their contents. |

### Round 79: Recognising contacts across organisation names (2026-12-26)

| Check | Result |
| --- | --- |
| Import a contact under the stored name and again under a former name with the stored NIF. Only the second row opts out. | Preview and confirmation count one new contact with the opt-out. A second email remains separate, and importing the same file again adds nothing. |

### Round 80: Review notices after a change of business area (2026-12-26)

| Check | Result |
| --- | --- |
| Grant a team lead commercial access, then change Finance from edit to view. | Leave and attendance reviews keep their read status. The expense review disappears when approval rights end. Changes to administrator status or account activation still clear the former approval notices. |

### Round 81: Staff details on duplicate account rows (2026-12-26)

| Check | Result |
| --- | --- |
| Import a valid account with or without a job title followed by a rejected duplicate carrying a different title and phone. | Only the accepted rows create accounts and staff records. Rejected details stay out of the directory, and a duplicate cannot prevent the valid row from saving. |

### Round 82: Repeated headings in staff and customer files (2026-12-26)

| Check | Result |
| --- | --- |
| Upload two email columns or include both the Portuguese and English labels for the do-not-contact column. | Preview and confirmation both name the repeated column and reject the file before saving. Repeated headings outside the template are still ignored. |

### Round 83: Manager matching during account import (2026-12-26)

| Check | Result |
| --- | --- |
| Import 24 staff reporting to the same manager by name or email, plus two new managers with similar names. | The importer reads account IDs, names, email addresses and activity status once. It flags ambiguous names, accepts a unique email and keeps reporting lines to people added by the same file. |

### Round 84: Confirming the renewal shown on the page (2026-12-26)

| Check | Result |
| --- | --- |
| Open a monthly agreement on renewal day and submit the confirmation the next day. | The list and detail forms identify the displayed renewal date. If that date has changed, confirmation asks for a reload and keeps the new reminder open. |

### Round 85: Missing and malformed bank movement dates (2026-12-26)

| Check | Result |
| --- | --- |
| Mix valid movements, an impossible date, an extra digit and a missing date. Include a separate file with timestamps and totals. | Preview and confirmation identify the bad date rows before any movement is saved. Timestamps with single-digit days and months are recognised, and totals in the date or description column stay out of the import. |

### Round 86: VAT on split credit notes (2026-12-26)

| Check | Result |
| --- | --- |
| Credit a €123 invoice with €23 VAT in three €41 parts within one month and across two months. | The accountant pack applies the existing half-up rounding to cumulative credits per invoice. The difference between month-end totals reverses exactly €100 net and €23 VAT across the exports. |

### Round 87: Half-day leave in a private calendar (2026-12-26)

| Check | Result |
| --- | --- |
| Subscribe to the local calendar with separate morning and afternoon leave on the same day. | Each transparent date entry says which half it covers in Portuguese or English. No hours are assumed, and the leave type and reason stay private. |

### Round 88: Checking contact preferences before import (2026-12-26)

| Check | Result |
| --- | --- |
| Upload a CSV with a blank preference and a misspelt opt-out for the same contact. Correct it and try again without JavaScript. | Preview and confirmation both stop the file and identify the row in Portuguese or English. After correction the contact appears once, with direct contact links hidden. |

### Round 89: Reporting loops in staff files (2026-12-26)

| Check | Result |
| --- | --- |
| List three people who report to one another and two more who report into that loop. Reverse the file and preview again. | The same three people are told about the loop in either order. Their reports see a problem with their manager. Each reporting line is followed once, including long chains ending in a missing manager. |

### Round 90: Quoted bank fields and column counts (2026-12-26)

| Check | Result |
| --- | --- |
| Mix a valid movement with an unquoted decimal comma or an unfinished quote. Then use a correctly quoted decimal and a multiline description. | Dated movements must match the header width, including empty cells. Trailing columns without headings must stay empty. Preview and confirmation reject inconsistent rows and unfinished quotes. Column errors refer to the first physical line of the record. |

### Round 91: Repeated submissions on a calendar series (2026-12-26)

| Check | Result |
| --- | --- |
| Cancel an occurrence from two open copies of a weekly meeting. Then restore it and submit the old restore form again. | Only the first submission changes the calendar. Older forms link back to the current event without repeating the action. |

### Round 92: Deleting an event after someone edits it (2026-12-26)

| Check | Result |
| --- | --- |
| Leave the calendar open while a second organiser changes a meeting. Try to delete the older copy. | Both the quick dialog and event page submit the version displayed. An older copy cannot remove the changed meeting or its invitations. |

### Round 93: Feedback on release notes (2026-12-26)

| Check | Result |
| --- | --- |
| Open the same feedback link as an administrator and as a colleague without access to the release item. | The form only fills in the title for people who can see that item in the release notes. Other people can still send a general comment. |

### Round 94: Signs and currency in bank statements (2026-12-26)

| Improvement | Why |
| --- | --- |
| Reject repeated signs and currency marks inside a number at preview and confirmation. Keep leading or trailing signs, parentheses and euro amounts. | A row with `+-10,50` was read as a credit, and `1EUR2,30` became €12.30. A malformed amount or balance should stop the import and identify the row. |

### Round 95: Extra cells in customer and staff files (2026-12-26)

| Improvement | Why |
| --- | --- |
| Identify rows wider than the header before previewing or saving. Keep extra spreadsheet columns with headings and quoted decimals. | An extra separator could put a contact’s opt-out beyond the last column or turn an unquoted `7,5` into seven working hours. |

### Round 96: Opening a specific date in a recurring meeting (2026-12-26)

| Improvement | Why |
| --- | --- |
| Keep the selected start date in links from the calendar, dashboard, customer page and private feed. | An overnight meeting can still be in progress on the morning of the next one. Opening the second meeting should show its own time and link back to its own date. |

### Round 97: Meetings planned more than a year ahead (2026-12-26)

| Improvement | Why |
| --- | --- |
| Look for upcoming dates from the start of a future meeting and stop at the calendar’s last supported day. | The event page could say there were no more dates before a series even began. Guests should see invitations to future meetings, and customer pages should open even for a meeting at the calendar limit. |

### Round 98: Cancelled dates after a change of schedule (2026-12-26)

| Improvement | Why |
| --- | --- |
| Only offer to restore days that still belong to the series. Keep earlier cancellations if the old schedule returns. | After a meeting moved from Wednesday to Thursday, the old Wednesday could still be marked as restored even though no meeting would appear. |

### Round 99: Absence warnings for part-time schedules (2026-12-26)

| Improvement | Why |
| --- | --- |
| Count and name colleagues only when the working days recorded with their requests overlap. | Two people can be away from Monday to Wednesday but only share a working day on Wednesday. The reviewer should see a warning for that day alone. Colleagues with no shared working day should stay off the list, even when the limit is disabled. |

### Round 100: Data under blank CSV headings (2026-12-26)

| Check | Result |
| --- | --- |
| Put a contact’s opt-out or the decimal part of a working day under a blank heading. | Preview and confirmation identify the row and column before saving anything. Empty spacer columns and extra columns with headings are still allowed. |

### Round 101: Conflicting debits and credits (2026-12-26)

| Check | Result |
| --- | --- |
| Import a statement with separate debit and credit columns and a nonzero value in both on the same row. | Preview and confirmation flag the row before saving any movements. An unquoted decimal comma could otherwise turn a fee into a credit. The unused side can still be blank, a dash or zero. |

### Round 102: Replying from a specific meeting date (2026-12-26)

| Check | Result |
| --- | --- |
| Reply from the dashboard, then change the reply from a later date in the same weekly meeting. | Both forms explain that the reply covers the whole series. The dashboard keeps the guest on the dashboard. The event page keeps the selected date and links back to that day in the calendar. |

### Round 103: Half-day absences on the dashboard (2026-12-26)

| Check | Result |
| --- | --- |
| Approve morning leave for two people, one working remotely in the morning and the other in the afternoon. | The dashboard lists both as away in the morning. Only the afternoon remote worker appears under remote work. The original requests stay unchanged. |

### Round 104: Finding import errors in a spreadsheet (2026-12-26)

| Check | Result |
| --- | --- |
| Leave blank rows before an invalid account or contact and include a quoted cell with a line break. | Staff and customer imports report the row shown in the spreadsheet. Blank rows keep their positions without counting towards the import limit. A line break inside a cell stays in the same row. |

### Round 105: Removing a saved filter from an older tab (2026-12-26)

| Check | Result |
| --- | --- |
| Save a task filter, replace it under the same name in another tab, then try to remove the original. | The old tab leaves the replacement intact and offers a link to the current filter. The person can review it there before removing it. |

### Round 106: Searches too long to save (2026-12-26)

| Check | Result |
| --- | --- |
| Search for an organisation using accented text that exceeds the saved filter limit after URL encoding. | The search still runs. The page keeps existing filters available and explains how to shorten the selection before saving. An oversized submission cannot replace a saved filter with part of the query. |

## Defaults

Choices made so work can start. All can change after Vânia tries them.

| Question | Default |
| --- | --- |
| Who sees customers and money? | Only administrators and people given that area |
| Sales stages | New, Contacted, Demonstration, Pilot, Proposal, Won, Lost |
| Currency and VAT | Euro only. Prices and invoices are entered before VAT and receipts with VAT, with 23% preselected and editable |
| Cancelling a subscription | Takes effect at the end of the paid period |
| New subscriptions | 12 months, 30 days' notice, 30 days to pay. All three are editable |
| Approving expenses | Never your own claim |
| Who sees a project? | Its members and administrators |
| Who decides leave and corrections? | The person someone answers to, or an administrator. Medical leave only by an administrator |
| A full working day | 8 hours, editable for each person |
| Who closes a month? | The person confirms and an administrator closes |
| Days carried over | None until an administrator sets them, with 30 April suggested as the last date |
| Too many people away | No warning until an administrator sets the limit |
| Two-step sign-in | Each person decides, until an administrator requires it |
| Data of people who left | Kept for five years after their last day, then erased only when an administrator does it |
| Automatic backups | Off until the server's operator starts them. Then every day at 02:30, keeping 7 days, 4 weeks and 3 months |
| Removing records | Archive, so history and totals stay correct |
| Files | PDF, PNG and JPEG up to 10 MB, stored in the database so the encrypted backup includes them |
| Languages | Portuguese and English from the first version of each screen |

## What we will not build

- **Issuing invoices, receipts or quotes.** Using any invoicing program requires one
  certified by the tax authority, and the rule also covers receipts and other
  documents a customer can use to check services
  ([AT ruling 20128](https://info.portaldasfinancas.gov.pt/pt/informacao_fiscal/informacoes_vinculativas/despesa/civa/Documents/Vinculativa_20128.pdf),
  points 10 to 13). We store documents produced elsewhere. Confirm the details with
  the company's accountant.
- **Official accounting and payroll.** These stay with the accountant.
- **Patient or clinical data.** Notes about hospitals must never include it, and the
  CRM forms will say so.
- **Location or QR clock-in.** The team works mostly remotely, so tracking location
  would collect personal data for little benefit.
- **The old Next.js code.** We reuse its ideas. That version does not keep the price
  agreed at signing, rejects some valid amounts such as €0.29, can fail when two
  invoices are created together, and does not check the role when adding a lead note.

## Every release

1. One migration that keeps existing records, tested on PostgreSQL and SQLite.
2. Tests for permissions, invalid input and simultaneous changes.
3. Portuguese and English, light and dark, phone and desktop, and usable without
   JavaScript.
4. A step in the browser check, sample data and a What's new entry.
5. Pushed to `develop` with CI passing, then the demo updated after approval.

## Before real data

The demo holds invented data only. Real customers, amounts or staff records also need
an always-on server with an owner, backups stored elsewhere and a tested restore, and
an agreed retention period. `TASKS.md` tracks these. More modules make them more
urgent, not less.
