"""Independent ephemeral credentials; never load deployment secrets in tests."""
import os
from secrets import token_urlsafe

os.environ["JWT_SECRET"] = token_urlsafe(64)
os.environ["PASSWORD_RESET_EXPOSE_TOKEN"] = "true"
