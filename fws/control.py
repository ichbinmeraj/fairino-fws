"""Single-writer control lock and client-liveness watchdog.

Domain-scoped leases (motion, config, program). Stop, reads, and kinematics
are never lockable. Client disconnect is lease expiry: the holder stops
renewing, the lease lapses, and lapsing issues the stop. The lock prevents
contradictory commands; it is not a substitute for the physical E-stop.
"""
from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field

DOMAINS = ("motion", "config", "program")
DEFAULT_TTL_S = 30.0
MIN_TTL_S = 5.0
MAX_TTL_S = 600.0


@dataclass
class Lease:
    token: str
    client_id: str
    domains: tuple[str, ...]
    acquired_at: float
    expires_at: float
    renewals: int = 0

    def as_dict(self, *, redact: bool = True) -> dict:
        d = {
            "client_id": self.client_id,
            "domains": list(self.domains),
            "acquired_at": self.acquired_at,
            "expires_at": self.expires_at,
            "renewals": self.renewals,
            "expires_in_s": round(self.expires_at - time.time(), 2),
        }
        if not redact:
            d["token"] = self.token
        return d


@dataclass
class ControlLock:
    """Leases over named domains, with a lapse callback (the disconnect watchdog).

    on_lapse fires when a lease expires without renewal, called outside the
    internal lock so a stop does not hold up the other clients. It fires
    once for a lease, from the watchdog's thread or from a request for
    control that finds the lease first (acquire). The callback is guarded
    per lease, the reap loop cannot die, and watchdog() publishes liveness
    so "no lapses fired" and "nothing is watching" do not look alike.
    """

    on_lapse: object = None            # callable(reason: str, lease: Lease)
    # True: every state-changing route needs a lease on its domain, and a
    # write with no lease answers 428 even when nobody else holds it. Without
    # this the watchdog only covers clients that chose to take a lease, and a
    # writer that dies mid-spray has no safety net. See gate().
    require_lease: bool = True
    _leases: dict[str, Lease] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _stop: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None
    _last_reap: float | None = None
    _reap_errors: int = 0
    _last_reap_error: str | None = None
    _lapse_errors: int = 0
    _last_lapse_error: str | None = None
    # The lease on motion or program that was given last, also once it is
    # given back or has run out: in_charge() reads it.
    _last_given: Lease | None = None

    # ------------------------------------------------------------- lifecycle
    def start(self, interval_s: float = 1.0) -> None:
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._reap_loop, args=(interval_s,), daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()

    def _reap_loop(self, interval_s: float) -> None:
        while not self._stop.wait(interval_s):
            try:
                self.reap()
            except Exception as e:
                # This thread is the disconnect watchdog; letting it exit
                # removes the guarantee silently, so errors are counted and
                # published by watchdog() instead.
                self._reap_errors += 1
                self._last_reap_error = f"{type(e).__name__}: {e}"

    def reap(self) -> list[Lease]:
        """Expire lapsed leases and fire the watchdog for each."""
        now = time.time()
        with self._lock:
            lapsed = self._take_lapsed(now)
        self._fire_lapse(lapsed)
        self._last_reap = now
        return lapsed

    def _take_lapsed(self, now: float,
                     domains: list[str] | None = None) -> list[Lease]:
        """Remove the leases that have run out and return them, each once.
        With `domains`, only the ones that sit on one of those domains.

        The caller holds the lock. Whoever takes a lease out here owes it
        the watchdog (`_fire_lapse`): nobody else will find it again.
        """
        on = (list(self._leases.values()) if domains is None
              else [self._leases[d] for d in domains if d in self._leases])
        # Deduplicate by identity: one Lease covers several domains, and
        # firing the watchdog once per domain would issue several stops for
        # a single lapse. Lease is a mutable dataclass and therefore
        # unhashable, so a set() will not do.
        lapsed: list[Lease] = []
        for lease in on:
            if lease.expires_at <= now and not any(
                    lease is taken for taken in lapsed):
                lapsed.append(lease)
        # As a whole: a lease leaves every domain it sits on, also the ones
        # that were not asked about.
        for domain, lease in list(self._leases.items()):
            if any(lease is taken for taken in lapsed):
                del self._leases[domain]
        return lapsed

    def _fire_lapse(self, lapsed: list[Lease]) -> None:
        """The watchdog, for leases that `_take_lapsed` took out.

        Outside the lock on purpose: on_lapse issues a stop, which can block
        on the RPC channel. Holding the lock through that would stall every
        other client.
        """
        for lease in lapsed:
            if callable(self.on_lapse):
                try:
                    self.on_lapse("lease expired without renewal", lease)
                except Exception as e:
                    # Per lease, not per batch: one failing callback must not
                    # deny the watchdog to every other lapsed lease behind it.
                    self._lapse_errors += 1
                    self._last_lapse_error = f"{type(e).__name__}: {e}"

    def watchdog(self) -> dict:
        """Whether the watchdog thread is alive and whether it has been failing."""
        alive = bool(self._thread and self._thread.is_alive())
        age = (None if self._last_reap is None
               else round(time.time() - self._last_reap, 2))
        return {
            "running": alive,
            "last_reap_age_s": age,
            "reap_errors": self._reap_errors,
            "last_reap_error": self._last_reap_error,
            "lapse_callback_errors": self._lapse_errors,
            "last_lapse_callback_error": self._last_lapse_error,
            # A failed lapse callback means a stop was NOT issued for a
            # holder that went away. Counted cumulatively and never reset:
            # a stop that did not happen is not something to age out of the
            # health signal.
            "healthy": (alive and self._reap_errors == 0
                        and self._lapse_errors == 0),
            "means": ("when this is not running, leases still EXPIRE for the "
                      "purposes of who holds what -- but no stop is issued "
                      "when a holder goes away, which is the point of a "
                      "lease. Treat it as loss of the disconnect watchdog. "
                      "Error counts are cumulative and never reset."),
        }

    # ---------------------------------------------------------------- queries
    def holders(self) -> dict[str, dict]:
        now = time.time()
        with self._lock:
            return {d: le.as_dict() for d, le in self._leases.items()
                    if le.expires_at > now}

    def held_by(self, domain: str) -> Lease | None:
        with self._lock:
            lease = self._leases.get(domain)
            return lease if lease and lease.expires_at > time.time() else None

    def in_charge(self, since: float,
                  apart_from: Lease | None = None) -> str | None:
        """The client that answers for what moves: the one that holds
        `motion` or `program`, or else the last one that was given either
        at or after `since`, also when it has given it back. None when
        there is neither.

        For the watchdog's stop when it is tried again (fws/stop_again.py).
        A further try must not go into the work of a client that came after
        the one it is for. Holding control now is not all of that: a client
        that took control, started a program and gave control back has left
        that program running on purpose (release() stops nothing), and a
        try a few seconds later would stop it.

        `apart_from` is the lease the stop is for. Its own grant is no
        client that came after it, whatever the clock says of a lease that
        was broken in the moment it was given. What it still holds counts:
        a lease broken on one domain holds its other one, and its client
        is there.

        A lease that has run out and that the watchdog has not come to yet
        counts as held: its own stop is still to come.
        """
        with self._lock:
            for domain in ("motion", "program"):
                held = self._leases.get(domain)
                if held is not None:
                    return held.client_id
            last = self._last_given
            if (last is not None and last.acquired_at >= since
                    and (apart_from is None
                         or last.token != apart_from.token)):
                return last.client_id
        return None

    def check(self, domain: str, token: str | None) -> tuple[bool, str]:
        """(allowed, reason). Absence of a holder means the domain is free."""
        lease = self.held_by(domain)
        if lease is None:
            return True, "domain is unheld"
        if token and secrets.compare_digest(token, lease.token):
            return True, "token holds this domain"
        return False, (f"domain '{domain}' is held by {lease.client_id} "
                       f"until {lease.expires_at:.0f}")

    def gate(self, domain: str, token: str | None) -> None:
        """The one lease check every state-changing route uses.

        Raises LeaseRefused(428) when no valid lease is presented and one is
        required, LeaseRefused(423) when another client holds the domain.
        Stops never call this: a stop is never gated by the lease.
        """
        from .access import full_access  # late: access imports nothing here
        if full_access():
            return
        lease = self.held_by(domain)
        if lease is None:
            if not self.require_lease:
                return
            raise LeaseRefused(428, (
                f"hold the '{domain}' control lock (POST /api/v1/control with "
                f'{{"domains": ["{domain}"]}}) and send its token as '
                f"X-FWS-Control-Token. Every write needs a lease, so the "
                f"watchdog can make the cell safe if the writer disappears."))
        if token and secrets.compare_digest(token, lease.token):
            return
        if not token:
            raise LeaseRefused(428, (
                f"'{domain}' is held by {lease.client_id}; acquire the control "
                f"lock and send X-FWS-Control-Token"))
        raise LeaseRefused(423, (
            f"domain '{domain}' is held by {lease.client_id} "
            f"until {lease.expires_at:.0f}"))

    # --------------------------------------------------------------- mutation
    def acquire(self, client_id: str, domains: list[str],
                ttl_s: float = DEFAULT_TTL_S) -> Lease:
        bad = [d for d in domains if d not in DOMAINS]
        if bad:
            raise ValueError(f"unknown domain(s) {bad}; valid: {list(DOMAINS)}")
        if not domains:
            raise ValueError("at least one domain is required")
        ttl_s = max(MIN_TTL_S, min(MAX_TTL_S, ttl_s))

        while True:
            now = time.time()
            with self._lock:
                # A lease on one of these domains that has run out is owed
                # its stop, also when the watchdog has not come to it yet:
                # it looks about once a second. The new lease used to be
                # written over such a lease here, and the watchdog then
                # found nothing that had run out. The program of a client
                # that had gone away ran on, under the name of the next one
                # and with no stop in the record.
                lapsed = self._take_lapsed(now, domains)
                if not lapsed:
                    return self._grant(client_id, domains, now, ttl_s)
            # So the stop comes first, and the request waits for it: what
            # the new holder sends goes out after it and not into it. Then
            # everything is looked at again, because the lock was not held
            # in between. Another client may have the domain by now, or
            # another lease may have run out.
            self._fire_lapse(lapsed)

    def _grant(self, client_id: str, domains: list[str], now: float,
               ttl_s: float) -> Lease:
        """Give `client_id` a lease on `domains`, or raise Conflict. The
        caller holds the lock, and has taken out what had run out."""
        for d in domains:
            held = self._leases.get(d)
            if (held and held.expires_at > now
                    and held.client_id != client_id):
                raise Conflict(d, held)
        # The same client re-acquiring while its own lease is still live
        # (it restarted, or lost the token) replaces that lease outright:
        # the old token stops working and the new one takes over. No
        # other client could hold these domains, so no stop is involved.
        # Before this, a crashed client locked itself out for a full TTL.
        for d in domains:
            held = self._leases.get(d)
            if held and held.client_id == client_id:
                for dd in held.domains:
                    if self._leases.get(dd) is held:
                        del self._leases[dd]
        lease = Lease(token=secrets.token_urlsafe(32), client_id=client_id,
                      domains=tuple(domains), acquired_at=now,
                      expires_at=now + ttl_s)
        for d in domains:
            self._leases[d] = lease
        if {"motion", "program"} & set(domains):
            self._last_given = lease
        return lease

    def renew(self, token: str, ttl_s: float = DEFAULT_TTL_S) -> Lease | None:
        ttl_s = max(MIN_TTL_S, min(MAX_TTL_S, ttl_s))
        with self._lock:
            # One Lease object is shared by every domain it covers, so
            # iterating values() would renew it once per domain and inflate
            # the renewal count. Deduplicate by identity -- Lease is a mutable
            # dataclass and therefore unhashable, so a set() will not do.
            seen: list[int] = []
            for lease in self._leases.values():
                if id(lease) in seen:
                    continue
                seen.append(id(lease))
                if secrets.compare_digest(token, lease.token):
                    lease.expires_at = time.time() + ttl_s
                    lease.renewals += 1
                    return lease
        return None

    def find(self, token: str) -> Lease | None:
        """The lease `token` belongs to, or None."""
        with self._lock:
            for lease in self._leases.values():
                if secrets.compare_digest(token, lease.token):
                    return lease
        return None

    def release(self, token: str) -> bool:
        """Explicit release; does NOT fire the watchdog (a client that
        said goodbye has not disconnected)."""
        with self._lock:
            found = False
            for domain, lease in list(self._leases.items()):
                if secrets.compare_digest(token, lease.token):
                    del self._leases[domain]
                    found = True
            return found

    def break_lock(self, domain: str) -> Lease | None:
        """Administrative override for a stuck lease; does NOT fire the watchdog."""
        with self._lock:
            return self._leases.pop(domain, None)


class Conflict(RuntimeError):
    def __init__(self, domain: str, holder: Lease):
        self.domain = domain
        self.holder = holder
        super().__init__(f"domain '{domain}' is held by {holder.client_id}")


class LeaseRefused(RuntimeError):
    """A write was refused by the control lease. status is 428 (no valid
    lease presented) or 423 (another client holds the domain)."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
