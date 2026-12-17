"""Official-source transport and date helpers."""
import calendar
import http.client
import json
import random
import subprocess
import tempfile
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import date, datetime, timedelta
from itertools import islice
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import getproxies, proxy_bypass
from zoneinfo import ZoneInfo

BOAT = "https://www.boatrace.jp"
MBRACE = "https://www1.mbrace.or.jp"
JST = ZoneInfo("Asia/Tokyo")
LOCAL = threading.local()
THROTTLE = threading.Lock()
NEXT_REQUEST = 0.0


class SourceUnavailable(RuntimeError):
    """The official source could not provide a response for this request."""


def today():
    return datetime.now(JST).date()


def months_ago(day, months):
    index = day.year * 12 + day.month - 1 - months
    year, month = divmod(index, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def days(first, last):
    for offset in range((last - first).days + 1):
        yield first + timedelta(days=offset)


def download(url, missing=False):
    global NEXT_REQUEST
    uri = urlsplit(url)
    if uri.scheme != "https" or uri.netloc not in {"www.boatrace.jp", "www1.mbrace.or.jp"}:
        raise ValueError(f"Unexpected source: {url}")
    hosts = LOCAL.__dict__.setdefault("hosts", {})
    for attempt in range(5):
        retry_after = 0
        with THROTTLE:
            time.sleep(max(0, NEXT_REQUEST - time.monotonic()))
            NEXT_REQUEST = time.monotonic() + 0.15
        conn = hosts.get(uri.hostname)
        if conn is None:
            proxy = getproxies().get("https")
            if proxy and not proxy_bypass(uri.hostname):
                tunnel = urlsplit(proxy)
                conn = http.client.HTTPSConnection(tunnel.hostname, tunnel.port, timeout=20)
                conn.set_tunnel(uri.hostname, 443)
            else:
                conn = http.client.HTTPSConnection(uri.hostname, timeout=20)
            hosts[uri.hostname] = conn
        try:
            path = uri.path + (f"?{uri.query}" if uri.query else "")
            conn.request("GET", path, headers={"User-Agent": "GitHub-Boatrace-Archives/1.0", "Connection": "keep-alive"})
            with conn.getresponse() as response:
                payload = response.read()
                if response.status == 200:
                    return payload
                if response.status in {404, 410} and missing:
                    return None
                if response.status == 403 and missing:
                    conn.close()
                    hosts.pop(uri.hostname, None)
                    raise SourceUnavailable(f"{url}: HTTP 403")
                if response.status in {429, 500, 502, 503, 504}:
                    header = response.getheader("Retry-After", "")
                    retry_after = int(header) if header.isdecimal() else 0
                    error = f"HTTP {response.status}"
                else:
                    raise ValueError(f"{url}: HTTP {response.status}")
        except (OSError, http.client.HTTPException) as exc:
            error = str(exc)
        conn.close()
        hosts.pop(uri.hostname, None)
        if attempt < 4:
            time.sleep(max(retry_after, 0.75 * 2**attempt + random.uniform(0, 0.25)))
    raise SourceUnavailable(f"{url}: {error}")


def parallel(function, values):
    pending_items = iter(values)
    with ThreadPoolExecutor(max_workers=6) as pool:
        pending = {pool.submit(function, item) for item in islice(pending_items, 6)}
        while pending:
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                yield future.result()
            pending.update(pool.submit(function, item) for item in islice(pending_items, len(done)))


def unpack(payload, filename):
    with tempfile.TemporaryDirectory() as directory:
        archive = Path(directory, "input.lzh")
        archive.write_bytes(payload)
        return subprocess.check_output(["lha", "pq", str(archive), filename], cwd=directory)


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n",
                   encoding="utf-8")
    tmp.replace(path)
