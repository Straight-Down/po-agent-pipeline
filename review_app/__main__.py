"""Run the review app locally, VIEW ONLY: `python -m review_app --db <url> --blob-root <dir>`.

This package may import nothing that writes, so it starts with no dispatcher:
pages, and no Approve. To review with writes, run `serve_review.py` instead."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def main(argv=None) -> int:
    from config import unrecorded_writes_path
    from review_app.settings import (Settings, SettingsError,
                                     attachment_store_from_env, csrf_key_from_env,
                                     reviewer_from_env)

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=os.environ.get("PO_AGENT_DB_URL"),
                    help="database URL (default: PO_AGENT_DB_URL)")
    ap.add_argument("--blob-root", default=str(Path.home() / ".po-agent" / "attachments"),
                    help="attachment store; documents outside it are never served")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args(argv)

    try:
        if not args.db:
            raise SettingsError("no database: pass --db or set PO_AGENT_DB_URL")
        settings = Settings(db_url=args.db, blob_root=Path(args.blob_root),
                            reviewer=reviewer_from_env(),
                            unrecorded_writes=unrecorded_writes_path(),
                            attachment_store=attachment_store_from_env(),
                            csrf_key=csrf_key_from_env())
    except SettingsError as exc:
        print(f"REFUSED TO START: {exc}", file=sys.stderr)
        return 2

    import uvicorn

    from review_app.app import create_app

    try:
        app = create_app(settings)
    except SettingsError as exc:
        print(f"REFUSED TO START: {exc}", file=sys.stderr)
        return 2
    print(f"Reviewing as {settings.reviewer} -- http://127.0.0.1:{args.port}/")
    # No dispatcher: this package may not import the write side. Approve refuses
    # before recording; `serve_review.py` is the entry point with writes.
    print("View only: Approving is switched off here. To approve, run serve_review.py "
          "instead, which starts the write worker and the sweeper.")
    # 127.0.0.1 only: no auth exists, so this must never listen on the network.
    uvicorn.run(app, host="127.0.0.1", port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
