"""Read bounded, browser-local library preferences without changing stored data."""
import re

MAX_PREFERENCES = 100
MAX_ID = 2**63 - 1


def read_ids(cookies, name: str) -> tuple[int, ...]:
    raw = cookies.get(name, "")
    if len(raw) > 2000:
        return ()
    entries = raw.split(".")
    if len(entries) > MAX_PREFERENCES:
        return ()
    return tuple(dict.fromkeys(
        int(entry) for entry in entries
        if re.fullmatch(r"[1-9][0-9]{0,18}", entry) and int(entry) <= MAX_ID
    ))
