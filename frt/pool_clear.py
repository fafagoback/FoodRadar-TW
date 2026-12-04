"""Clear both FRT pools through the private PostgreSQL API."""
import os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from frt_pool_direct import clear_pools

if __name__ == "__main__":
    clear_pools()
    message = "已清空 FRT 爬蟲及 DB 任務池；保留表結構"
    print(message)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
            out.write(message + "\n")
