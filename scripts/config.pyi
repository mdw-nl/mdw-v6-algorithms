"""Type stub for scripts/config.py (gitignored, created from config.example.py).

Lets static checks (`ty`) resolve `import config` in every scripts/run_*.py
without the real, per-developer config.py existing -- this file is never
executed, only read for its declared names/types.
"""

from v6run import ServerProfile

SERVER_URL: str
SERVER_PORT: int
API_PATH: str
COLLABORATION_NAME: str
INITIATING_ORG: str
PRIVATE_KEY_PATH: str | None
DATABASE_LABEL: str
USERNAME: str
PASSWORD: str

def build_server_profile() -> ServerProfile: ...
