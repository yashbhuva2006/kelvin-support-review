"""Start the workspace, run the mail worker, or evaluate the routing policy."""
import argparse
import json
import os
import time
from pathlib import Path

from supportdesk.app import create_app
from supportdesk.mail import drain_one, imap_ready, sync_inbox


def load_local_mail():
    path = Path(__file__).resolve().parent / "instance" / "mail.json"
    if path.exists():
        config = json.loads(path.read_text(encoding="utf-8-sig"))
        for key, value in config.items():
            if key in {"IMAP_HOST", "IMAP_PORT", "IMAP_USER", "IMAP_PASSWORD", "SMTP_HOST",
                       "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM", "MAIL_SEND_ENABLED"}:
                os.environ.setdefault(key, str(value))


def main():
    load_local_mail()
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    worker = sub.add_parser("worker")
    worker.add_argument("--once", action="store_true")
    worker.add_argument("--interval", type=int, default=30)
    sub.add_parser("serve")
    sub.add_parser("evaluate")
    args = parser.parse_args()
    if args.command == "evaluate":
        from supportdesk.evaluate import evaluate
        print(json.dumps(evaluate(), indent=2))
        return
    app = create_app()
    if args.command == "worker":
        while True:
            try:
                if imap_ready():
                    n = sync_inbox(app.config["DATABASE"], app.extensions["ingest"])
                    print(f"Mailbox sync: {n} new", flush=True)
            except Exception:
                print("Mailbox sync failed. Check IMAP configuration and connectivity.", flush=True)
            try:
                while drain_one(app.config["DATABASE"]):
                    pass
            except Exception:
                print("Worker cycle failed. Check configuration and connectivity.", flush=True)
            if args.once:
                break
            time.sleep(max(10, args.interval))
        return
    host = os.environ.get("SUPPORT_HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "5000"))
    if host not in ("127.0.0.1", "localhost", "::1") and not os.environ.get("SUPPORT_PASSWORD"):
        raise RuntimeError("Set SUPPORT_PASSWORD before binding beyond localhost.")
    if args.command == "serve" or os.environ.get("SUPPORT_MODE") == "production":
        from waitress import serve
        serve(app, host=host, port=port, threads=4)
    else:
        app.run(host=host, port=port, debug=False)


if __name__ == "__main__":
    main()
