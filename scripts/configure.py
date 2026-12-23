"""Create local-only demo secrets once. Always run from the repository root."""

import os
from pathlib import Path
from secrets import token_hex

if Path(".env").exists():
    print("Keeping existing .env")
else:
    with os.fdopen(
        os.open(".env", os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "w"
    ) as f:
        for key in ("POSTGRES_PASSWORD", "APP_PASSWORD", "FHIR_PASSWORD"):
            print(key + "=" + token_hex(24), file=f)
    print("Created .env with unique demo secrets")
