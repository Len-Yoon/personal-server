"""Run one read-only snapshot upload from the N100 collector pod."""
import os
from pathlib import Path

from upload_closed_trades import snapshot_with_metadata, upload


def main():
    payload, count, updated_at = snapshot_with_metadata(Path("/source/mt4-closed-trades.csv"))
    imported, total, skipped = upload(
        "http://trade-results.personal-server.svc.cluster.local:8004/trades/import",
        payload, os.environ["MT4_SERVER_OFFSET"], os.environ["MT4_IMPORT_TOKEN"],
        os.environ["TRADE_RESULTS_ACCOUNT"], count, source_updated_at=updated_at,
    )
    print(f"imported={imported} total={total} skipped_before_cutoff={skipped}", flush=True)


if __name__ == "__main__":
    main()
