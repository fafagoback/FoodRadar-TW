"""Sync standalone FRT frontend modules into web/ (zero upstream FoodRadar fetch)."""
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    web = ROOT / "web"
    if not (web / "index.html").is_file():
        raise FileNotFoundError(web / "index.html")
    copies = (
        (ROOT / "frt/cf-static/static-catalog-client.js", web / "frt-static-client.js"),
        (ROOT / "frt/location.js", web / "frt-location.js"),
        (ROOT / "frt/address-search-v1.mjs", web / "frt-address-search-v1.mjs"),
        (ROOT / "frt/responsive-dashboard.js", web / "responsive-dashboard.js"),
    )
    for src, dst in copies:
        shutil.copy2(src, dst)
    print("FRT standalone web assets synced:", len(copies))


if __name__ == "__main__":
    main()
