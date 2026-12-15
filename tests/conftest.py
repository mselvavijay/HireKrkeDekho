import os

os.environ.setdefault("DEV_MODE", "1")
os.environ["DATABASE_URL"] = "sqlite:///./test_dev.db"
assert os.environ["DATABASE_URL"].startswith("sqlite"), "Tests must run against SQLite"

if os.path.exists("test_dev.db"):
    os.remove("test_dev.db")
