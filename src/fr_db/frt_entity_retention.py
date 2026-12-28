"""FRT-only rolling 60-day identity expiry, including before re-observation."""
from collections import Counter
from datetime import datetime

from compact_direct import CompactStore
from price_retention import TW, retention_cutoff, _at
from storage_lifecycle import _expired


def retain_shop(shop, now):
    """Expire verified price observations and identities, independent of status."""
    cutoff = retention_cutoff(now)
    lifecycle = {"removed_inactive_stores": 0, "removed_inactive_products": 0}
    report = {"cutoff": cutoff, "removed_observations": 0, "lifecycle": lifecycle}
    if shop is None:
        return None, report
    store, products, quotes = shop
    boundary = _at(cutoff)
    kept = [q for q in quotes if _at(q[3]) >= boundary]
    report["removed_observations"] = len(quotes) - len(kept)
    evidence = {q[2] for q in kept}
    if _expired(store.get("last_seen"), boundary) and not evidence:
        lifecycle["removed_inactive_stores"] = 1
        lifecycle["removed_inactive_products"] = len(products)
        return None, report
    retained = [p for p in products if
                not _expired(p.get("last_seen"), boundary)
                or p.get("product_uuid") in evidence]
    lifecycle["removed_inactive_products"] = len(products) - len(retained)
    return (store, retained, kept), report


class StrictRetentionStore(CompactStore):
    """Use the already-decoded prior shop; no extra DB read or task-pool work."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._expiry_observation_time = None
        self.expiry_counts = Counter()

    def update_shop(self, sid, doc, batch, previous, baseline):
        self._expiry_observation_time = datetime.strptime(
            batch, "%Y%m%d%H%M%S").replace(tzinfo=TW)
        try:
            return super().update_shop(sid, doc, batch, previous, baseline)
        finally:
            self._expiry_observation_time = None

    def read_shop(self, sid, *, derive_history=False):
        shop = super().read_shop(sid, derive_history=derive_history)
        now = self._expiry_observation_time
        if shop is None or now is None or not derive_history:
            return shop
        boundary = _at(retention_cutoff(now))
        store, products, _ = shop
        # Usually all identities are recent. Avoid a second scan of price
        # observations unless an entity could actually have expired.
        if not (_expired(store.get("last_seen"), boundary) or any(
                _expired(p.get("last_seen"), boundary) for p in products)):
            return shop
        shop, report = retain_shop(shop, now)
        self.expiry_counts["removed_observations"] += report["removed_observations"]
        self.expiry_counts.update(report["lifecycle"])
        return shop

    def add_early_expiry(self, report):
        # Preserve the existing DB16 report schema, even when an expired
        # identity was immediately observed again and recreated as new.
        report["removed_observations"] += self.expiry_counts["removed_observations"]
        for key in report["lifecycle"]:
            report["lifecycle"][key] += self.expiry_counts[key]
