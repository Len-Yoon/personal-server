"""Run one read-only snapshot upload from the N100 collector pod."""
import json
import os
import time
import urllib.request
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError

from upload_closed_trades import (
    NoRedirect,
    UploadError,
    broker_timezone,
    snapshot_with_metadata,
    upload,
    utc_snapshot,
    validate_credentials,
)

SERVICE = "http://trade-results.personal-server.svc.cluster.local:8004"


def wait_for_ready():
    """Retry only credential-free reads. A POST may already have committed on timeout."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    deadline = time.monotonic() + 20
    for attempts_left in range(10, 0, -1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            with opener.open(SERVICE + "/ready", timeout=min(1, remaining)) as response:
                body = response.read(1025)
                if (response.status != 200 or len(body) > 1024
                        or json.loads(body) != {"service": "trade-results", "status": "ready"}):
                    raise UploadError("Unexpected trade-results readiness response.")
                if time.monotonic() >= deadline:
                    break
                return
        except HTTPError as error:
            error.close()
            if error.code not in (502, 503, 504):
                raise UploadError(f"Trade-results readiness rejected (HTTP {error.code}).") from None
        except (OSError, HTTPException):
            pass
        except (json.JSONDecodeError, UnicodeError, RecursionError):
            raise UploadError("Invalid trade-results readiness response.") from None
        if attempts_left == 1 or deadline - time.monotonic() <= 2:
            break
        time.sleep(2)
    raise UploadError("Trade-results service not ready within startup budget.")


def main():
    try:
        timezone_name = os.environ.get("MT4_BROKER_TIMEZONE")
        offset = "+00:00" if timezone_name is not None else os.environ["MT4_SERVER_OFFSET"]
        token = os.environ["MT4_IMPORT_TOKEN"]
        account = os.environ["TRADE_RESULTS_ACCOUNT"]
        validate_credentials(offset, token, account)
        wait_for_ready()
        payload, count, updated_at = snapshot_with_metadata(Path("/source/mt4-closed-trades.csv"))
        if timezone_name is not None:
            payload = utc_snapshot(payload, broker_timezone(timezone_name))
        imported, total, skipped = upload(
            SERVICE + "/trades/import",
            payload, offset, token, account, count, source_updated_at=updated_at,
        )
    except UploadError as error:
        raise SystemExit(str(error)) from None
    print(f"imported={imported} total={total} skipped_before_cutoff={skipped}", flush=True)


if __name__ == "__main__":
    main()
