"""Runs before any test module imports the app, so the settings below are in place first.

They are assigned (not setdefault) on purpose: a developer's own EMT_* variables must never leak into tests.
"""

import os
import tempfile

os.environ["EMT_ENV"] = "dev"
os.environ["EMT_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test.db")
# The suite runs on SQLite, or on a THROWAWAY PostgreSQL (it is wiped again and again) named by EMT_TEST_DATABASE_URL.
os.environ["EMT_DATABASE_URL"] = os.environ.get("EMT_TEST_DATABASE_URL", "")
os.environ["EMT_ALLOW_DATABASE_RESET"] = "1"
os.environ["EMT_JWT_SECRET"] = "test-only-secret-" + "x" * 48  # also keeps tests from writing backend/.jwt_secret
os.environ["EMT_DEV_PASSWORD"] = "test-password-only"
os.environ["EMT_ESCALATION_INTERVAL_SEC"] = "0"  # tests run the escalation pass by hand, with their own clock
os.environ["EMT_SCRYPT_N"] = "16"  # near-zero hashing cost: every reset re-hashes ~50 demo accounts
os.environ["EMT_UPLOAD_DIR"] = os.path.join(tempfile.mkdtemp(), "uploads")  # uploaded test files never land in backend/uploads
os.environ["EMT_SUPABASE_URL"] = "https://test-project.supabase.invalid"  # phone sign-in on; tests install their own signing key
