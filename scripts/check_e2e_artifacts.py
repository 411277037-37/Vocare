"""Allow only the minimal reporter schema, axe selectors and masked PNGs."""
import json
from pathlib import Path
import re
import struct
import sys


def check(root):
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("symlink")
        if path.is_dir():
            continue
        data = path.read_bytes()
        if path.name.startswith("failure-") and path.suffix == ".png":
            # No textual PNG metadata may carry URLs, cookies or credentials.
            if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("PNG signature")
            offset = 8
            while offset < len(data):
                size = struct.unpack(">I", data[offset:offset + 4])[0]
                kind = data[offset + 4:offset + 8]
                if kind not in {b"IHDR", b"IDAT", b"IEND", b"sRGB", b"gAMA", b"cHRM", b"pHYs"}:
                    raise ValueError("PNG metadata")
                offset += 12 + size
            if offset != len(data):
                raise ValueError("PNG length")
            continue
        if path.suffix != ".json" or not (path.name == "report.json" or path.name.startswith("axe")):
            raise ValueError("Unexpected artifact")
        text = data.decode()
        if re.search(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.|Bearer\s|(?:token|password|cookie)=|postgres(?:ql)?://|JWT_SECRET|SMTP_PASSWORD|OPENAI_API_KEY", text, re.I):
            raise ValueError("Sensitive artifact content")
        value = json.loads(text)
        if path.name == "report.json":
            if set(value) != {"status", "tests"}:
                raise ValueError("Report schema")
            for row in value["tests"]:
                if set(row) != {"title", "status", "durationMs"}:
                    raise ValueError("Test schema")
        else:
            if not isinstance(value, list) or any(set(row) != {"id", "impact", "targets"} for row in value):
                raise ValueError("Axe schema")


if __name__ == "__main__":
    try:
        check(Path(sys.argv[1]))
    except (ValueError, OSError, UnicodeError, struct.error):
        print("E2E artifacts refused; sensitive details suppressed", file=sys.stderr)
        raise SystemExit(1)
    print("E2E artifact allowlist and sensitive-content scan passed")
