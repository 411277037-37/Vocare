"""Delete only the current test's profiles in the runner-owned disposable DB."""
import json
import os
import re
import sys
from urllib.parse import urlsplit

import psycopg

database = os.environ.get("VOCARE_E2E_DATABASE", "")
url = os.environ.get("DATABASE_URL", "").replace("postgresql+psycopg://", "postgresql://")
parsed = urlsplit(url)
prefix = json.load(sys.stdin)["prefix"]
if not (re.fullmatch(r"vocare_e2e_[a-f0-9]+_test", database)
        and parsed.path == "/" + database and parsed.hostname == "127.0.0.1"
        and re.fullmatch(r"e2e-[a-f0-9]{32}-", prefix)):
    raise SystemExit("Unsafe E2E cleanup refused")
with psycopg.connect(url) as conn:
    rows = conn.execute("SELECT id, senior_id, family_member_id FROM user_accounts WHERE email LIKE %s", (prefix + "%@example.com",)).fetchall()
    for account, senior, family in rows:
        conn.execute("DELETE FROM call_records WHERE initiated_by_account_id = %s OR senior_id = %s", (account, senior))
        conn.execute("DELETE FROM senior_contacts WHERE created_by_account_id = %s OR senior_id = %s", (account, senior))
    for account, senior, family in rows:
        if senior:
            conn.execute("DELETE FROM seniors WHERE id = %s", (senior,))
        if family:
            conn.execute("DELETE FROM family_members WHERE id = %s", (family,))
