"""Runs inside AWS after a deployment: are people's AI keys really locked by KMS and tied to their owner?"""

import secrets

from botocore.exceptions import ClientError

from app.config import settings
from app.database import SessionLocal
from app.models import AiKey
from app.services import ai_access

FIRST, SECOND = 2_000_000_001, 2_000_000_002  # no real account has these numbers
made_up = "test-" + secrets.token_hex(16)
assert settings.ai_key_kms, "KMS is not in use"
with SessionLocal() as db:
    try:
        ai_access.save_key(db, FIRST, "openai", made_up, "test-model")
        sealed = db.get(AiKey, FIRST).secret
        assert sealed.startswith("kms:") and made_up not in sealed
        assert ai_access._own_access(db, FIRST).key == made_up
        db.add(AiKey(user_id=SECOND, provider="openai", model="test-model", secret=sealed))
        db.commit()
        assert ai_access._own_access(db, SECOND) is None, "another account could open the key"
        try:
            ai_access._kms().describe_key(KeyId=settings.ai_key_kms)
            raise AssertionError("the app can do more with the key than lock and unlock")
        except ClientError as error:
            assert error.response["Error"]["Code"] == "AccessDeniedException"
    finally:
        db.rollback()
        db.query(AiKey).filter(AiKey.user_id.in_([FIRST, SECOND])).delete()
        db.commit()
print("keys are locked by KMS and tied to their owner")
