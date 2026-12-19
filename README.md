# Kelvin support inbox review

A local, human-reviewed triage tool for the supplied sample. It matches explicit service references to the ticket export, proposes replies where appropriate, and routes exceptions. It never sends email. No model API, credentials, dependencies, or network access are required.

## Run

Install Python 3.10 or newer, then from this directory run

```sh
python run.py
```

Open `output/review.html` in a browser. The committed output also includes `output/report.json` with all 24 results. Select a message to inspect its preview, route, snapshot and editable draft. Verify the recipient and live record before approving an eligible draft. For other routes, record the handoff destination in the reviewer note. Export decisions before closing the page. Decisions exist only in browser memory until exported. Approval and handoff records do not send or change anything in external systems.

Run the tests with

```sh
python -m unittest discover -s tests -v
```

For another file with the same schema, use `python run.py --input path/to/inbox.json --out path/to/output`. Keep real customer data and generated output in an approved private location. The sample and outputs here are invented.

## How it works

1. Read the inbox and ticket snapshot. Extract complete SR references, accepting a space or hyphen.
2. Apply transparent keyword rules for safety, sensitive IDs, complaints, conduct, invoices, sales, refunds and cancellations. Flag repeat references in received order. A repeated ticket is a reason to review history, not proof of a shared sender.
3. Match a single reference exactly. Generate a suggested reply from fixed templates and, where available, the snapshot. Never infer a missing ticket or invent a visit date.
4. Write a JSON report and a self-contained review page. No email or ticket-system integration is connected.

The input came from the [client sample](https://hiring.id8devhub.com/datasets/client-inbox.json). The tracked copy masks the sample phone and government ID. The original download is ignored by Git. Preview masking covers a few common patterns only and is not a production data-loss prevention system.

## Sample findings

Of 24 messages, 8 go to verification and draft review. Four are repeat or complaint reviews, three need manual review, two go to billing, two to operations, one each to finance, privacy, urgent safety and conduct, and one gets no support reply. The export is a point-in-time snapshot. It cannot establish customer identity, technician arrival, refund progress, or current appointments.

## Limits and one change for a pilot

Rules can miss unfamiliar wording, languages and risks. There are no sender identities, attachments, conversation IDs or live system access in the sample. Ticket references alone do not authorize disclosure. Reviewers must verify identity and current facts through approved systems. No live sends or ticket mutations are implemented.

For a pilot, I would add a read-only, identity-scoped live ticket lookup first. That would replace snapshot-based suggestions with current, authorized facts and allow measurement of reviewer corrections before enabling any narrowly scoped automatic replies.
