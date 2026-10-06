from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import select


PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app.config import settings  # noqa: E402
from app.database import require_local_development_database, transaction  # noqa: E402
from app.models import UserAccount  # noqa: E402
from scripts.seed_demo import main as seed_demo  # noqa: E402
from scripts.seed_contacts import ensure_demo_contacts  # noqa: E402
from app.services import VoCareService  # noqa: E402


def main() -> None:
    try:
        require_local_development_database("展示帳號 setup", settings)
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
    if not settings.demo_mode:
        print("展示模式關閉，略過展示帳號 setup")
        return
    demo_emails = {"senior@vocare.demo", "family@vocare.demo"}
    with transaction() as session:
        existing = set(
            session.scalars(
                select(UserAccount.email).where(UserAccount.email.in_(demo_emails))
            ).all()
        )
    if existing == demo_emails:
        ensure_demo_contacts(VoCareService())
        print("VoCare 展示帳號已存在，保留目前本機資料")
        return
    seed_demo()


if __name__ == "__main__":
    main()
