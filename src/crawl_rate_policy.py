"""Optional per-worker tiered rate policy, using the existing shared limiter.

Install once at worker startup. Keep the singleton identity because capture and
catalog modules have already imported it. This adapter touches only live pacing;
no raw capture, product decoding or historical checkpoint contract changes.
"""
import json
import math
import random
import threading
import time
from menu_core import response_retry_after


class TieredRatePolicy:
    def __init__(self, limiter, config, inherited=None, replacement=False, publish=None, inherited_known=False, generation=1):
        self.limiter = limiter
        self.rates = (float(config["initial_req_s"]), float(config["fallback_req_s"]))
        self.fixed_floor = "floor_req_s" in config
        if self.fixed_floor:
            self.rates += (float(config["floor_req_s"]),)
        self.minimum_cooldown = float(config["cooldown_seconds"])
        self.http_429_cooldown = float(config.get("http_429_cooldown_seconds", 0.0))
        if "catalog_rates" in config and config["catalog_rates"] is not None:
            raw_cat_rates = config["catalog_rates"]
            if not isinstance(raw_cat_rates, (list, tuple)) or not raw_cat_rates:
                raise ValueError("Invalid tiered crawl rate configuration")
            self.catalog_rates = tuple(float(r) for r in raw_cat_rates)
        elif config.get("catalog_max_req_s"):
            self.catalog_rates = (float(config["catalog_max_req_s"]),)
        else:
            self.catalog_rates = ()
        self.catalog_max_req_s = self.catalog_rates[0] if self.catalog_rates else None
        self.catalog_cooldown = float(config["catalog_cooldown_seconds"]) if config.get("catalog_cooldown_seconds") is not None else None
        valid_rates = (self.rates[0] >= self.rates[1] >= self.rates[2] > 0
                       if self.fixed_floor else self.rates[0] >= self.rates[1] > 1 / limiter.min_interval)
        valid_catalog_rates = (
            all(math.isfinite(r) and r > 0 for r in self.catalog_rates)
            and all(self.catalog_rates[i] >= self.catalog_rates[i + 1] for i in range(len(self.catalog_rates) - 1))
        )
        if not (all(math.isfinite(x) for x in (*self.rates, self.minimum_cooldown, self.http_429_cooldown))
                and valid_rates
                and self.minimum_cooldown >= (0 if self.fixed_floor else 75)
                and self.http_429_cooldown >= 0
                and valid_catalog_rates
                and (self.catalog_cooldown is None or (math.isfinite(self.catalog_cooldown) and self.catalog_cooldown >= 0))):
            raise ValueError("Invalid tiered crawl rate configuration")
        self.legacy = (limiter.min_interval, limiter.max_interval)
        self.local = threading.local()
        self.original_snapshot = limiter.snapshot
        self.hard_stopped = limiter.access_stopped
        self.recycle = threading.Event()
        self.recycle_enabled = config.get("restart_on_rate_drop") is True and publish is not None
        self.generation = int(generation)
        self.catalog_recycle_max_generation = int(config.get("catalog_recycle_max_generation", 12))
        self.catalog_recycle_enabled = (
            config.get("catalog_recycle_on_429") is True
            and publish is not None
            and self.generation < self.catalog_recycle_max_generation
        )
        self.start_at_legacy = config.get("start_at_legacy") is True
        self.publish = publish
        self.epoch = 0
        self.stage = 0
        self.catalog_epoch = 0
        self.catalog_stage = 0
        self.legacy_throttles = 0
        inherited = inherited or {}
        with limiter.condition:
            # Unknown previous physical-worker state fails closed to stage=2.
            # When the coordinator registry was queried and has no 429 record
            # for this logical slot (e.g. gen 1 exited in NAT precheck before
            # hitting Uber Eats), start at stage=0 under fixed_floor.
            default_stage = (
                2 if (self.start_at_legacy or (replacement and not (inherited_known and self.fixed_floor)))
                else (1 if self.rates[0] == self.rates[1] else 0)
            )
            self.stage = int(inherited.get("stage", default_stage))
            if self.start_at_legacy:
                self.stage = 2
            if self.stage not in (0, 1, 2):
                raise ValueError("Invalid inherited rate stage")
            if replacement and self.stage == 0 and not self.fixed_floor:
                self.stage = 2
            elif self.stage == 0 and self.rates[0] == self.rates[1]:
                self.stage = 1
            self._apply_stage()
            if self.catalog_rates:
                cat_floor_stage = len(self.catalog_rates) - 1
                default_cat_stage = (
                    cat_floor_stage
                    if (self.start_at_legacy or (replacement and not (inherited_known and self.fixed_floor)))
                    else 0
                )
                raw_cat_stage = int(inherited.get("catalog_stage", default_cat_stage))
                if raw_cat_stage < 0:
                    raise ValueError("Invalid inherited catalog rate stage")
                self.catalog_stage = min(raw_cat_stage, cat_floor_stage)
                if self.start_at_legacy:
                    self.catalog_stage = cat_floor_stage
                self._apply_catalog_stage()
            self.legacy_throttles = int(inherited.get("legacy_throttles", 0))
            if self.stage == 2 and not self.fixed_floor:
                limiter.current_interval = max(limiter.current_interval, float(inherited.get("interval_seconds", 0)))
            wait = max(0., float(inherited.get("remaining_seconds", 0)))
            if wait:
                limiter.pause_until = max(limiter.pause_until, time.monotonic() + wait)
                limiter.cooldown_scheduled_seconds += wait
            if inherited.get("blocked"):
                limiter._access_stopped.set()
        limiter.access_stopped = lambda: self.hard_stopped() or self.recycle.is_set()
        limiter.wait = self.wait
        limiter.record_success = self.record_success
        limiter.trigger_backoff = self.trigger_backoff
        limiter.snapshot = self.snapshot
        limiter._tiered_rate_policy = self
        print("API_RATE_POLICY_START=" + json.dumps(self.state()), flush=True)

    def _apply_stage(self):
        l = self.limiter
        if self.stage < 2 or self.fixed_floor:
            l.min_interval = l.max_interval = 1 / self.rates[self.stage]
        else:
            l.min_interval, l.max_interval = self.legacy
        l.current_interval = l.min_interval

    def _apply_catalog_stage(self):
        if self.catalog_rates:
            self.limiter.catalog_min_interval = 1.0 / self.catalog_rates[self.catalog_stage]

    def _catalog_target_req_s(self):
        return self.catalog_rates[self.catalog_stage] if self.catalog_rates else None

    def remember_response(self, response, *args, **kwargs):
        # Includes metadata refresh's application-level 429 path, which
        # historically did not explicitly pass the Retry-After header.
        self.local.retry_after = response_retry_after(response)
        return response

    def wait(self, endpoint=None):
        l = self.limiter
        started = time.monotonic()
        ticket = object()
        jitter_fraction = random.random()
        is_catalog = (endpoint == "catalog")
        with l.condition:
            catalog_lane = is_catalog and l.catalog_min_interval > 0
            if catalog_lane:
                l.catalog_pending.append(ticket)
            else:
                l.pending.append(ticket)
                l.peak_waiters = max(l.peak_waiters, len(l.pending))
            try:
                while True:
                    if l.access_stopped():
                        raise RuntimeError("worker access stopped")
                    now = time.monotonic()
                    if catalog_lane:
                        if l.catalog_pending[0] is not ticket:
                            l.condition.wait()
                            continue
                        earliest = max(
                            l.pause_until,
                            l.catalog_pause_until,
                            l.catalog_last_request_time + l.catalog_min_interval,
                        )
                        if earliest <= now:
                            l.catalog_last_request_time = now
                            l.total_requests += 1
                            elapsed = now - started
                            l.wait_seconds += elapsed
                            l.max_wait_seconds = max(l.max_wait_seconds, elapsed)
                            self.local.epoch = self.epoch
                            self.local.catalog_epoch = self.catalog_epoch
                            self.local.retry_after = None
                            l.catalog_pending.popleft()
                            l.condition.notify_all()
                            return
                        l.condition.wait(timeout=earliest - now)
                        continue
                    if l.pending[0] is not ticket:
                        l.condition.wait()
                        continue
                    jitter = jitter_fraction * (l.max_interval - l.min_interval)
                    earliest = max(
                        l.pause_until,
                        l.catalog_pause_until if is_catalog else 0.0,
                        l.last_request_time + l.current_interval + jitter,
                    )
                    if earliest <= now:
                        l.last_request_time = now
                        l.total_requests += 1
                        elapsed = now - started
                        l.wait_seconds += elapsed
                        l.max_wait_seconds = max(l.max_wait_seconds, elapsed)
                        self.local.epoch = self.epoch
                        self.local.retry_after = None
                        l.pending.popleft()
                        l.condition.notify_all()
                        return
                    l.condition.wait(timeout=earliest-now)
            finally:
                if catalog_lane:
                    if ticket in l.catalog_pending:
                        l.catalog_pending.remove(ticket)
                        l.condition.notify_all()
                elif ticket in l.pending:
                    l.pending.remove(ticket)
                    l.condition.notify_all()

    def record_success(self):
        l = self.limiter
        with l.condition:
            l.successful_requests += 1
            if getattr(self.local, "epoch", self.epoch) == self.epoch:
                l.success_streak += 1
                if l.success_streak >= 40:
                    self.legacy_throttles = 0
            # Never restore a higher rate within this run.

    def _state_locked(self):
        l = self.limiter
        state = {"stage": self.stage, "interval_seconds": l.current_interval,
                 "remaining_seconds": max(0., l.pause_until-time.monotonic()),
                 "legacy_throttles": self.legacy_throttles,
                 "blocked": self.hard_stopped()}
        if self.catalog_rates:
            state["catalog_stage"] = self.catalog_stage
        return state

    def state(self):
        with self.limiter.condition:
            return self._state_locked()

    def trigger_backoff(self, backoff_seconds, reason="HTTP 429", retry_after=None, endpoint=None):
        l = self.limiter
        with l.condition:
            now = time.monotonic()
            reason_lower = str(reason).lower()
            is_app_429 = "application 429" in reason_lower
            is_http_429 = "http 429" in reason_lower
            server_wait = max(float(retry_after or 0), float(getattr(self.local, "retry_after", None) or 0))
            if (endpoint == "catalog"
                    and (is_app_429 or is_http_429)
                    and self.catalog_cooldown is not None):
                # 429s on getCatalogPresentationV2 lock this IP for >180s and are
                # isolated from getStoreV1/getFeedV1. Step down the catalog rate
                # ladder once per distinct episode, publish the new stage, and
                # when recycle is enabled within generation budget, retire this
                # runner cleanly so a replacement worker resumes on a fresh IP.
                l.catalog_throttle_events += 1
                admitted_cat_epoch = getattr(self.local, "catalog_epoch", self.catalog_epoch)
                distinct_cat = admitted_cat_epoch == self.catalog_epoch
                if distinct_cat:
                    self.catalog_epoch += 1
                    if self.catalog_rates and self.catalog_stage < len(self.catalog_rates) - 1:
                        self.catalog_stage += 1
                        self._apply_catalog_stage()
                seconds = max(self.catalog_cooldown, float(backoff_seconds), server_wait)
                new_cat_until = max(l.catalog_pause_until, now + seconds)
                l.catalog_cooldown_scheduled_seconds += max(0., new_cat_until - max(now, l.catalog_pause_until))
                l.catalog_pause_until = new_cat_until
                if self.catalog_recycle_enabled and not self.hard_stopped():
                    self.recycle.set()
                state = self._state_locked()
                l.condition.notify_all()
                print("API_RATE_LIMIT=" + json.dumps({
                    "reason": reason, "endpoint": endpoint, "cooldown_seconds": seconds,
                    "interval_seconds": l.current_interval, "throttle_events": l.throttle_events,
                    "catalog_throttle_events": l.catalog_throttle_events,
                    "distinct_episode": distinct_cat, "rate_stage": self.stage+1,
                    "catalog_rate_stage": (self.catalog_stage + 1 if self.catalog_rates else None),
                    "catalog_target_req_s": self._catalog_target_req_s(),
                    "blocked": self.hard_stopped(), "restart_requested": self.should_recycle()}), flush=True)
            else:
                l.throttle_events += 1
                l.last_throttle_at = now
                l.success_streak = 0
                admitted_epoch = getattr(self.local, "epoch", self.epoch)
                distinct = admitted_epoch == self.epoch
                at_floor = self.stage == 2
                if distinct:
                    self.epoch += 1
                    if self.stage < 2:
                        self.stage += 1
                        self._apply_stage()
                    else:
                        self.legacy_throttles += 1
                        if not self.fixed_floor:
                            l.current_interval = min(2., max(.65, round(l.current_interval*1.6,3)))
                if self.fixed_floor:
                    # Honor upstream Retry-After; enforce edge HTTP-429 fixed cooldown
                    # when configured; keep application-429 cooldown short after session
                    # rotation while retaining bounded floor backoff for edge/other 429s.
                    floor_wait = (
                        max(float(backoff_seconds), min(480., 120. * 2**(min(self.legacy_throttles, 3)-1)))
                        if (at_floor and self.legacy_throttles and not is_app_429) else 0.
                    )
                    edge_wait = max(self.http_429_cooldown, float(backoff_seconds)) if (self.http_429_cooldown > 0 and is_http_429) else 0.
                    app_wait = float(backoff_seconds) if is_app_429 else 0.
                    seconds = max(self.minimum_cooldown, server_wait, floor_wait, edge_wait, app_wait)
                else:
                    seconds = max(self.minimum_cooldown, min(120., max(0., float(backoff_seconds))),
                                  min(480., 120. * 2**(min(self.legacy_throttles, 3)-1)) if self.legacy_throttles else 0., server_wait)
                new_until = max(l.pause_until, now + seconds)
                l.cooldown_scheduled_seconds += max(0., new_until - max(now, l.pause_until))
                l.pause_until = new_until
                if self.legacy_throttles >= 3 and not self.fixed_floor:
                    l._access_stopped.set()
                elif distinct and self.recycle_enabled and not self.hard_stopped():
                    self.recycle.set()
                state = self._state_locked()
                l.condition.notify_all()
                print("API_RATE_LIMIT=" + json.dumps({
                    "reason": reason, "endpoint": endpoint, "cooldown_seconds": seconds,
                    "interval_seconds": l.current_interval, "throttle_events": l.throttle_events,
                    "distinct_episode": distinct, "rate_stage": self.stage+1,
                    "blocked": state["blocked"], "restart_requested": self.should_recycle()}), flush=True)
        # Never hold the admission lock while performing a coordinator RPC.
        if self.publish is not None:
            try:
                self.publish(state)
            except Exception as exc:
                print("API_RATE_STATE_PUBLISH_FAILED=" + type(exc).__name__, flush=True)

    def should_recycle(self):
        return self.recycle.is_set() and not self.hard_stopped()

    def snapshot(self):
        result = self.original_snapshot()
        with self.limiter.condition:
            result.update(rate_stage=self.stage+1, rate_policy="tiered",
                          target_req_s=self.rates[self.stage] if self.stage<2 or self.fixed_floor else
                          round(1/(self.limiter.current_interval+(self.limiter.max_interval-self.limiter.min_interval)/2),3),
                          catalog_target_req_s=self._catalog_target_req_s(),
                          catalog_rate_stage=(self.catalog_stage + 1 if self.catalog_rates else None),
                          legacy_throttles=self.legacy_throttles,
                          restart_requested=self.should_recycle(),
                          hard_access_stopped=self.hard_stopped())
        return result


def install(limiter, config, inherited=None, replacement=False, publish=None, inherited_known=False, generation=1):
    if hasattr(limiter, "_tiered_rate_policy"):
        raise RuntimeError("Tiered rate policy installed twice")
    return TieredRatePolicy(limiter, config, inherited, replacement, publish, inherited_known=inherited_known, generation=generation)
