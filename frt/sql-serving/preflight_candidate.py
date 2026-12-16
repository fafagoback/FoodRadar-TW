"""Read-only early rejection before the costly DB16 artifact build."""
import re
from urllib.error import URLError

from rotation import choose_target, config, read_replica, read_route, validate_route

def preflight_candidate_batch(batch,settings=None):
    """Reject a known occupied target before DB16 builds or downloads the batch.

    This is only a cheap early rejection. Exact generation, hosted capacity and
    route checks in publish.py remain required after the build.
    """
    if not isinstance(batch,str) or not re.fullmatch(r"[0-9]{14}",batch):
        raise ValueError("Invalid source batch for DB16 preflight")
    settings=settings or config()
    if not settings.get("enabled"):return {"status":"disabled"}
    try:
        route=read_route(settings)
        if batch==route["batch"]:return {"status":"defer_exact_retry_check"}
        if batch>route["batch"]:
            target=choose_target(route,settings)
            remote=read_replica(target,settings)
        else:remote=None
    except (URLError,TimeoutError):
        # A failed advisory read doesn't replace the mandatory later checks.
        return {"status":"defer_unavailable_check"}
    if batch<route["batch"]:
        raise ValueError("Refusing older publication before DB16 build")
    if not isinstance(remote,dict):raise ValueError("Invalid inactive replica version")
    if remote.get("error")=="catalog_not_ready":
        return {"status":"no_visible_active_catalog","target":target}
    candidate=validate_route({**(remote.get("data") or {}),
        "project_ref":target,"mode":route["mode"]},settings)
    if candidate["batch"]!=batch:
        raise ValueError("Inactive replica still contains an unretired generation; finish website verification/retirement first")
    return {"status":"defer_exact_retry_check","target":target}

