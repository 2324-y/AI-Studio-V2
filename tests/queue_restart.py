"""Independent one-shot Core test process. Only an isolated, tagged database is admissible."""

import ctypes
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from uuid import UUID

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from barlink_studio.admission import Core
from barlink_studio.infrastructure import DatabaseConfig
from barlink_studio.recovery import reconcile


def main():
    assert not ctypes.windll.shell32.IsUserAnAdmin()
    database, epoch, boot, started = json.load(sys.stdin)
    config = DatabaseConfig(*database)
    assert config.instance.startswith("bl01_")
    core = Core(config, psycopg.connect, UUID(epoch))
    result = reconcile(core, UUID(boot) if boot else None, datetime.fromisoformat(started), {})
    print(json.dumps(dict(result,pid=os.getpid())))


if __name__ == "__main__":
    main()
