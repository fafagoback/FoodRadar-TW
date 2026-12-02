"""Read-only verification of the deployed FRT production SQLite reader."""
import json
import re
import time
from urllib.request import Request, urlopen

ORIGIN = "https://discount.monsterport.com/"


def read_url(url):
    with urlopen(Request(url, headers={"Cache-Control": "no-cache"}), timeout=30) as response:
        return response.read().decode("utf-8")


def require_cloudflare_reader(db, repo):
    """Verify the production code uses the same compatible live pointer.

    The production build's batch is a build-time snapshot, not the batch
    actually queried by its browser. A new Raw batch does not need a code deploy.
    """
    def get(path):
        return read_url(ORIGIN + path + "?cleanup=" + str(time.time_ns()))

    version = json.loads(get("version.json"))
    if (version.get("storage") != "huggingface-single-sqlite"
            or version.get("data_revision") != "sqlite-v9"
            or not re.fullmatch(r"[0-9]{14}", str(version.get("batch", "")))
            or version["batch"] > db["batch"]):
        raise RuntimeError("Cloudflare production version is incompatible; retaining all files")
    asset_hash = version.get("asset_hash")
    if asset_hash is not None and not re.fullmatch(r"[a-f0-9]{20}", asset_hash):
        raise RuntimeError("Invalid production asset hash; retaining all files")
    prefix = "_assets/" + asset_hash + "/" if asset_hash else ""
    config = get(prefix + "config.js")
    reader = get(prefix + "sqlite-storage.js")
    if (not re.search(r"ENABLE_SQLITE:\s*true\b", config)
            or not re.search(r"HF_SQLITE_POINTER:\s*['\"]DB/current\.json['\"]", config)
            or "https://huggingface.co/datasets/" + repo + "/resolve/main/" not in reader
            or "foodradar-relational-overlay-v9" not in reader):
        raise RuntimeError("Cloudflare does not use the compatible FRT live pointer; retaining all files")
    pointer = json.loads(read_url("https://huggingface.co/datasets/" + repo
                                 + "/resolve/main/DB/current.json?cleanup=" + str(time.time_ns())))
    if any(pointer.get(k) != db.get(k) for k in ("batch", "sha256", "path", "format")):
        raise RuntimeError("Live FRT pointer changed during production check; retaining all files")
    if json.loads(get("version.json")) != version:
        raise RuntimeError("Cloudflare deployment changed during check; retaining all files")
    return version
