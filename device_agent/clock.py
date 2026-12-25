"""Clock and UTC RFC 3339 helpers. Wall time for records, monotonic time for timeouts (§7)."""
from datetime import datetime, timezone
import re
import time

_RFC3339_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?Z$")


class SystemClock:
    def now_ms(self) -> int:
        return time.time_ns() // 1_000_000

    def mono_ms(self) -> int:
        return time.monotonic_ns() // 1_000_000

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def iso_ms(ms: int) -> str:
    """UTC epoch milliseconds -> 'YYYY-MM-DDTHH:MM:SS.mmmZ'."""
    dt = datetime.fromtimestamp(ms // 1000, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}Z"


def parse_iso_ms(value) -> int:
    """Strict UTC RFC 3339 ('Z' suffix) -> epoch ms. Raises ValueError on anything else."""
    if not isinstance(value, str) or not _RFC3339_UTC.match(value):
        raise ValueError("not a UTC RFC 3339 timestamp")
    head, _, frac = value[:-1].partition(".")
    dt = datetime.strptime(head, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    millis = int((frac + "000")[:3]) if frac else 0
    return int(dt.timestamp()) * 1000 + millis
