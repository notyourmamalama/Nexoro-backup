# Roadmap: from today's Nexoro to the full vision (draft, 2027-01-01)

**Status: draft; V1, V2 and V4 accepted by the owner on 2027-01-01, V3 open. It starts nothing: each stage needs its own design and approval.**

## The vision (owner, 2027-01-01)
Agents answer calls and make calls, also to ask for approval. Each agent has a live screen that can be monitored. Agents do work a
person does on a screen and fill many jobs: marketing, sales calls, call handling, cybersecurity and more. The owner stays in control.

## Rules that hold at every stage
1. Important actions (send, pay, delete, publish, call a stranger) need a person's approval, until the owner allows a narrow exception in writing.
2. A voice, an email or a web page never gives an agent more rights.
3. Every action is recorded, and a person can stop any agent at once.
4. A job is sold only after it passed its own test set. "Can do anything" is never promised.
5. An agent on a call says that it is an AI.

## Stages
A stage starts when the one before it is done, unless noted. There are no dates: the work has not been estimated.

### A. First client
- **Needs:** the staging database changes, automatic backups, an email service for invites, the open security items, legal and independent security review, production in Singapore.
- **Client gets:** chat, specialist agents, approved emails.
- **Done when:** one real client works on production, a restore was tested there, and the answer time was measured.

### B. Live screens for clients
- **Have:** own computer per agent, live view, pause, takeover, stop and pictures of the work, each shown in live tests on one machine. Off on staging.
- **Needs:** the worker as a private service, desktops switched on for staging and then production, and a test with the hosted worker and database.
- **Limits today:** 9 clicks or texts in a task, 25 minutes in a session, every one approved.
- **Cost:** roughly 16 US cents for each hour a computer is on (from the 4 cents per 15 minutes in `S4-T17_APPROVER_SCREEN_DESIGN.md`), plus the AI.
- **Done when:** a client watches and stops its own agent on production.

### C. One job done well: the Inbox Worker
- **Agent does:** reads a client's customer emails, sorts them, drafts replies from the client's own documents, and sends each one after approval. What it cannot answer goes to a person.
- **Have:** reading an email, drafting a reply and one approved send, each run with real email; company documents as a source (tested locally).
- **Needs:** sorting by importance and type, hand-over to a person, file uploads switched on (or documents added by staff), a stronger AI model, and a test set of about 20 real-life emails with a pass mark.
- **Not in it:** calendar, order status, customer records and support tickets. They need the shared parts below.
- **Done when:** the test set passes and one client uses it for a month, with the reply time measured before and after.
- **Why first:** closest to what exists, easy to explain and to measure, and a person sees every reply before it goes out.

### C2. Shared parts, then more jobs
Build parts that several jobs use, not a separate bot for each job. A new job is then mostly instructions, skills and its own test set.

| Order | Shared part | Jobs it opens |
|---|---|---|
| 1 | Work that repeats on a schedule | Reports, reminders, follow-ups, monitoring |
| 2 | Creating and changing spreadsheets (reading PDF and CSV exists) | Data entry, finance, stock and HR lists |
| 3 | Calendar | Meetings, interviews, bookings |
| 4 | Customer list (CRM) | Sales research and follow-up, support |

Next jobs, from the owner's list of 2027-01-01: research and reports; data entry; sales research and follow-up (email only); marketing; then HR, finance, procurement and IT administration.
Last: insurance, healthcare and compliance, because of private data and strict rules.
Applicant screening: the agent organises applications; it does not score or reject people. Payments, hiring, tax and legal approval stay with people.

### D. Voice
1. **Talk inside the app.** Browser voice code exists but no screen uses it. Can be built any time after A.
2. **Answer calls.** Today a call only becomes a follow-up task (mock-tested; US and Canada). Needs a live voice service, answers within about a second or two, a rule on recordings and transcripts, and a way to pass the caller to a person.
- **Rule:** a caller's number can be faked, so an incoming call alone never approves anything or reveals client data.
- **Done when:** a test group's calls are answered correctly and every unclear call reaches a person.

### E. Agents call the owner for approval
- **How:** only to a number the owner confirmed. The agent reads a short summary; the owner confirms in the app, or with a PIN for small actions. Large actions always need the app, where the exact content is shown.
- **Needs:** outgoing calls (S4-T19b, BLOCKED until the path and permissions are verified). A phone notification with an approve button may do the same job sooner and cheaper: build that first.
- **Done when:** a wrong PIN, a wrong person and voicemail all leave the action NOT approved.

### F. Jobs with more risk (each its own project)
| Job | Start with | Not before |
|---|---|---|
| Sales calls | People who asked to be called | A lawyer has checked consent, calling hours, do-not-call lists and AI-voice rules for each country |
| Call handling, support | Questions with known answers, a person for the rest | Stage D |
| Cybersecurity | Defence: read alerts, check settings, write reports | Written permission of the system's owner; no attacks, no changes without approval |
| Next jobs | The same path as C: one job, one test set, one client | The job before it is stable |

## Decisions for the owner
| | Question | Proposal | Status |
|---|---|---|---|
| V1 | May Nexoro's own staff see a client's live screen? Today only the client's owner and members can. | Only when the client allows it, for a limited time, and recorded. | accepted |
| V2 | First job | The Inbox Worker: customer emails and replies. Marketing later. | accepted (changed the same day; it was marketing) |
| V3 | First countries for calls | Decide before stage D. The present phone plan covers only the US and Canada. | **open** |
| V4 | Approval by phone | Notification first; calls later, small actions only. | accepted |

## Biggest risks
- **AI mistakes on long tasks:** test sets, approvals, and limits that grow only after results.
- **Cost:** computers, calls and stronger models run by the hour or minute. Measure the cost of one job before setting a contract price.
- **Hidden instructions** in web pages, emails or calls: still an open risk (RR-1 in `SECURITY_PLAN.md`).
- **Building everything at once:** one stage, one job at a time.
