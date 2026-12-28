import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from az_job_radar.app import create_app_from_env  # noqa: E402

# The scheduled scrape publishes the database here (.github/workflows/scrape.yml).
os.environ.setdefault(
    "SNAPSHOT_URL",
    "https://github.com/saidmuradkhan/az-job-radar/releases/download/data/az_job_radar.db.gz",
)

app = create_app_from_env()
