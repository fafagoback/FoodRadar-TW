"""Run the pinned FR price and lifecycle logic for one store."""
from compact_direct import CompactCollection, CompactStore
from serving_state import store_identity
from compact_direct import weekly_shop
from price_retention import retention_cutoff, _at
from storage_lifecycle import _expired
from frt_entity_retention import StrictRetentionStore, retain_shop


def compute_store(store_id, snapshots, *, prior_shop=None, prior_metadata=None, prior_batches=(), retention_at=None):
    """Return the complete store result and per-batch counters for the SQLite writer.

    Each snapshot is (batch ID, decoded document, excluded). A missing document
    is a census miss unless the store was explicitly excluded from the batch.
    """
    # Fast-path: when a store already exists in prior State and every selected
    # batch explicitly excluded it (e.g. scoped morning/noon/evening split or
    # rebuild_db), apply_batch is a no-op; run retention + weekly_shop directly
    # in memory without spinning up a temporary SQLite database.
    if prior_shop is not None and all(doc is None and excluded for _, doc, excluded in snapshots):
        if prior_shop[0]["store_uuid"] != store_id:
            raise ValueError("Previous record belongs to another store")
        prev = (prior_metadata or {}).get("latest_batch", "")
        counts = {}
        for batch, _, _ in snapshots:
            if prev and batch <= prev:
                raise ValueError("Nonmonotonic compact update")
            prev = batch
            counts[batch] = {}
        shop = prior_shop
        retention = None
        if retention_at is not None:
            shop, retention = retain_shop(shop, retention_at)
            last = snapshots[-1][0] if snapshots else (prior_metadata or {}).get("latest_batch")
            if shop and last:
                weekly_shop(*shop, last)
        return {"store_uuid": store_id, "shop": shop, "counts": counts, "retention": retention}

    part = StrictRetentionStore(":memory:", empty=True)
    state = CompactCollection([part])
    try:
        if prior_shop is not None:
            if prior_shop[0]["store_uuid"] != store_id:
                raise ValueError("Previous record belongs to another store")
            part.put_shop(*prior_shop)
            state.lookup[store_id] = part
        state.meta.update(prior_metadata or {})
        state.batches.extend(prior_batches)
        counts = {}
        for batch, document, excluded in snapshots:
            if document is not None and (excluded or store_identity(document)[0] != store_id):
                raise ValueError("Invalid store snapshot for task")
            docs = [] if document is None else [document]
            counts[batch] = state.apply_batch(docs, batch, [store_id] if excluded else [])
            if retention_at is None or batch != snapshots[-1][0]:
                state.refresh_weekly(batch)
        shop = state.shop(store_id) if store_id in state.lookup else None
        retention=None
        if retention_at is not None:
            shop,retention=retain_shop(shop,retention_at)
            part.add_early_expiry(retention)
            last=snapshots[-1][0] if snapshots else state.meta.get("latest_batch")
            if shop and last:
                weekly_shop(*shop,last)
        return {"store_uuid":store_id,"shop":shop,"counts":counts,"retention":retention}
    finally:
        state.close()



def write_store(part, result):
    """Copy a verified worker result using the FR storage codec."""
    shop = result["shop"]
    if shop is None:
        return
    if shop[0]["store_uuid"] != result["store_uuid"]:
        raise ValueError("Worker result belongs to another store")
    part.put_shop(*shop)
