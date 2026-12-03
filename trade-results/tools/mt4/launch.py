"""Run one read-only snapshot upload from the N100 collector pod."""
import os
from pathlib import Path

from upload_closed_trades import (
    UploadError,
    broker_timezone,
    snapshot_with_metadata,
    upload,
    utc_snapshot,
    validate_credentials,
)


def main():
    try:
        timezone_name = os.environ.get("MT4_BROKER_TIMEZONE")
        offset = "+00:00" if timezone_name is not None else os.environ["MT4_SERVER_OFFSET"]
        token = os.environ["MT4_IMPORT_TOKEN"]
        account = os.environ["TRADE_RESULTS_ACCOUNT"]
        validate_credentials(offset, token, account)
        payload, count, updated_at = snapshot_with_metadata(Path("/source/mt4-closed-trades.csv"))
        if timezone_name is not None:
            payload = utc_snapshot(payload, broker_timezone(timezone_name))
        imported, total, skipped = upload(
            "http://trade-results.personal-server.svc.cluster.local:8004/trades/import",
            payload, offset, token, account, count, source_updated_at=updated_at,
        )
    except UploadError as error:
        raise SystemExit(str(error)) from None
    print(f"imported={imported} total={total} skipped_before_cutoff={skipped}", flush=True)


if __name__ == "__main__":
    main()
