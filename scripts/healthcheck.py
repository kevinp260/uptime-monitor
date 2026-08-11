import sys
import urllib.request


try:
    request = urllib.request.Request(
        "http://127.0.0.1:8000/healthz",
        headers={"X-Forwarded-Proto": "https"},
    )
    with urllib.request.urlopen(request, timeout=3) as response:
        sys.exit(0 if response.status == 200 else 1)
except Exception:
    sys.exit(1)
