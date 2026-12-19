# Support Intelligence Workspace

A configurable support operations application with a connected inbox, service snapshots, knowledge base, drafting engine, delivery outbox and audit log. It runs locally without credentials and can connect to OpenAI, IMAP and SMTP when configured.

## Start locally

Use Python 3.10 or newer. From the project directory run

~~~powershell
python -m pip install -r requirements.txt
python run.py
~~~

Open **http://127.0.0.1:5000** and sign in with **demo-pass**. The first run seeds 24 fictional emails, 13 service snapshots and a demo knowledge article. The database persists in `instance/support.sqlite3`. The default demo password is for localhost use only.

## Explore the workflow

1. **Overview** shows queue counts, priorities and recent activity.
2. **Inbox** supports search, status filters, CSV/JSON import and mailbox sync. Open a message to inspect its draft, routing rationale and matching service snapshot.
3. **Service records** imports ticket snapshots. An exact reference and matching sender address can produce a tentative appointment draft. Verify identity and current status independently.
4. **Knowledge base** stores approved answers. Add an exact incoming message to use an answer for matching drafts. Regenerate an existing draft after changing knowledge or service records.
5. **Activity & delivery** shows audit events and the outbox. Approve an edited draft, then queue delivery when SMTP is enabled. A worker performs delivery.
6. **Settings** changes the workspace name and controls exact-match automatic replies. Integrations are configured on the server.

The demo messages use fictional addresses and cannot be emailed. No email is sent in the default configuration.

The [sample results](examples/demo-results.json) contain all 24 messages and 13 service snapshots from the local demo.

## Use your own data

Set `SUPPORT_DEMO=0` before the first start and use a fresh database path via `SUPPORT_DB`. Each deployment has one workspace and its own database.

Import UTF-8 CSV or JSON from Inbox. Each message needs `sender`, `subject`, `body` and `received`. JSON accepts a list or an object with an `inbox` list. Imports are limited to 500 messages and 2 MB. Identical sender, subject, body and received values deduplicate.

Import service records under Service records. Supply a JSON list or an object with `tickets` and optional `exported_at`. The supplied client export format is supported. Each record accepts `ticket`, `product`, `status`, `visit_date`, `slot` and optional `customer_email`. Matching recognizes references such as `SR-40112` and `SR 40112`. An address match is a hint, not authentication. Snapshot data is never automatically sent.

## AI and integrations

### Free local AI with Ollama

Install Ollama and pull a local model with `ollama pull qwen2.5:0.5b`.
Start Ollama with `ollama serve` if its desktop application is not running.
Set `OLLAMA_ENABLED=1` and optionally `OLLAMA_MODEL=qwen2.5:0.5b` in the environment before starting the workspace. No API key is needed.
Alternatively, create `instance/ollama.json` containing `{"enabled":true,"model":"qwen2.5:0.5b"}` for a persistent local setup.
The server calls the local Ollama chat endpoint at `127.0.0.1:11434`. Open a message and select **Regenerate draft** to try it. Policy and exact-FAQ matches bypass the model. Small models need careful review. If Ollama is unavailable, the engine falls back to rules.

Set environment variables in the process environment. The application does not load `.env` automatically. Docker Compose loads it through `env_file`.

| Variable | Purpose |
| --- | --- |
| `AI_ENABLED=1`, `OPENAI_API_KEY` | Enable OpenAI Responses API drafting for eligible messages |
| `OPENAI_MODEL` | Structured-output capable model, default `gpt-4o-mini` |
| `IMAP_HOST`, `IMAP_USER`, `IMAP_PASSWORD` | IMAP over TLS, port 993 by default |
| `IMAP_PORT`, `IMAP_FOLDER` | Optional mailbox settings |
| `IMAP_BACKFILL=1` | Import existing mail on first sync for review only |
| `MAIL_SEND_ENABLED=1`, `SMTP_HOST`, `SMTP_FROM` | Enable outbound delivery |
| `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` | STARTTLS SMTP settings, port 587 by default |
| `SUPPORT_SECRET`, `SUPPORT_PASSWORD` | Session signing secret and operator password |

OpenAI receives the message text after best-effort masking and up to four relevant approved knowledge articles. Risk-flagged messages bypass the model. Output is schema-constrained, checked for valid citation IDs and routed for human review. A failed model request falls back to rules. Masking is incomplete, so obtain approval before transmitting real customer data. No live API call is made in the default demo or tests.

The first IMAP sync skips existing mail unless backfill is enabled. Backfilled messages never auto-send. Subsequent syncs use UID and UIDVALIDITY cursors. A changed UIDVALIDITY stops sync for operator investigation. Invalid sender messages are skipped and audited. Automated/list mail and oversized bodies cannot auto-reply.

Run the worker in a second terminal with the same environment and database

~~~powershell
python run.py worker
~~~

Use `python run.py worker --once` for one sync/delivery cycle. SMTP delivery uses an outbox. A failed or interrupted SMTP attempt becomes uncertain and is never blindly retried. Check the provider and stop any active sender before reconciling it in Activity. Confirmed failures can be reopened for review.

Automatic replies require IMAP, SMTP, the workspace toggle and an explicitly approved FAQ whose normalized trigger exactly matches the incoming body. Risk keywords and ticket references block automatic replies. A per-recipient limit allows at most one automatic message per day. The worker rechecks the current policy before sending. AI-generated text is never auto-sent.

## Deployment

For a production-oriented container setup, copy `.env.example` to `.env` and set a random `SUPPORT_SECRET` of at least 32 characters and a `SUPPORT_PASSWORD` of at least 12 characters. Keep integrations off until reviewed.

~~~powershell
Copy-Item .env.example .env
# Edit .env with your secrets before starting.
docker compose up --build -d
~~~

Compose runs a Waitress web server and worker against a shared local SQLite volume. The web port binds to localhost. Put an HTTPS reverse proxy in front of it. Production cookies require HTTPS. Back up the volume using SQLite's backup tooling and restrict filesystem access. Never commit `.env` or database files.

Before a real rollout, configure TLS, secret management, backups and monitoring. Review data retention and privacy requirements, test mailbox permissions and delivery with a sandbox account, and validate the policy against representative traffic. This application uses a shared operator password and a single workspace per deployment. Add organization SSO, per-user roles and stronger distributed rate limiting for multi-user or multi-tenant use. SQLite is intended for a single host. A larger deployment needs a managed database and durable job infrastructure.

## Verification

~~~powershell
python -m unittest discover -s tests -v
python run.py evaluate
~~~

The evaluation command reports routing accuracy and risk recall on 12 small synthetic cases. It uses local rules by default. To evaluate the configured model on eligible cases, set both `AI_ENABLED=1` and `EVAL_AI=1` with an API key. Risk cases still bypass the model. This small fixture is a regression check, not a production quality estimate. Add held-out, human-labeled cases and score factual grounding and reviewer edits before rollout.

## Architecture

Flask renders connected pages and validates operator actions. SQLite stores messages, snapshots, knowledge, settings, the outbox and audit events. The worker polls IMAP and drains queued SMTP messages. The drafting engine combines conservative rules, exact FAQ matches and optional structured OpenAI output. Source code lives in `supportdesk/`.
