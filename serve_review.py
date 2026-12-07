"""
Run the review app locally WITH writes: the composition root for step 3.

    set PO_AGENT_REVIEWER=<the person whose decision this records>
    .venv\\Scripts\\python serve_review.py --db sqlite:///<database> ^
        --blob-root %USERPROFILE%\\.po-agent\\attachments

It wires the write side into the review app from OUTSIDE the `review_app`
package, which may import nothing that can write
(`test_review_app_never_imports_netsuite_client`):

- **Approve and "send again" dispatch** to `write_worker.dispatch`, which starts the
  write in a thread and returns at once (Kiko, 2026-12-07: a thread, never FastAPI's
  `BackgroundTasks`, which holds the response).
- **The sweeper runs every minute** in this process, handing on a lost dispatch or
  an expired claim, and finishing FAILED a request at the three-claim cap.

`python -m review_app` still starts the app with no dispatcher: pages, no Approve.
NetSuite is whatever `.env` configures -- Sandbox 2 -- and a production account is
refused by the write path unless `PO_AGENT_ALLOW_PRODUCTION_WRITES` names it.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path


def main(argv=None) -> int:
    from config import unrecorded_writes_path
    from review_app.settings import (Settings, SettingsError,
                                     attachment_store_from_env, csrf_key_from_env,
                                     reviewer_from_env)

    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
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

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")

    import uvicorn

    import schema as sc
    import write_worker
    from review_app.app import create_app

    engine = sc.connect(settings.db_url)
    try:
        app = create_app(settings, engine=engine,
                         dispatch=lambda request: write_worker.dispatch(engine, request.id))
    except SettingsError as exc:
        print(f"REFUSED TO START: {exc}", file=sys.stderr)
        return 2
    stop = write_worker.start_sweeper(
        engine, send=lambda request_id: write_worker.dispatch(engine, request_id))
    print(f"Reviewing as {settings.reviewer} -- http://127.0.0.1:{args.port}/ "
          "(writes on; the sweeper runs every minute)")
    try:
        # 127.0.0.1 only: no auth exists, so this must never listen on the network.
        uvicorn.run(app, host="127.0.0.1", port=args.port)
    finally:
        stop.set()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
