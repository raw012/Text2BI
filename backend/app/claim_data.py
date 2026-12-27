"""Give data saved before accounts existed to one account: python -m app.claim_data you@example.com"""

import sys

from .database import SessionLocal
from .main import OWNED_MODELS
from .models import User


def claim(email: str) -> int:
    with SessionLocal() as db:
        user = db.query(User).filter(User.email == email.strip().lower()).one_or_none()
        if not user:
            raise SystemExit("Create this account in the app first.")
        count = sum(db.query(model).filter(model.owner_id.is_(None)).update({"owner_id": user.id})
                    for model in OWNED_MODELS)
        db.commit()
        return count


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    print(f"{claim(sys.argv[1])} records moved to this account.")
