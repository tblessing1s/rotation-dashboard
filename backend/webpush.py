"""Native Web Push (VAPID) — the browser/PWA push channel.

The PWA registers a service worker and subscribes to the browser's push
service; that subscription (endpoint + keys) is POSTed to /api/push/subscribe
and stored in state.json under ``alerts.push_subscriptions``. When an alert
batch is dispatched, :func:`send` signs a payload with the server's VAPID
private key and hands it to each subscription's push endpoint (FCM on Android
Chrome). The browser wakes the service worker, which shows the notification —
so alerts reach the phone's lock screen even when the app is closed.

Why this AND ntfy: ntfy needs a separate app; Web Push is self-contained in the
installed PWA. Both are wired as channels so either (or both) can be enabled.

Keys are NOT required config. If you set them explicitly (both env vars) they
are used verbatim; otherwise the app generates a keypair ONCE and persists it to
``DATA_DIR/.vapid_keys.json`` (0600, on the Fly volume), reused across deploys
and restarts — the same self-configuring pattern as the session-signing key in
auth.py. So push works out of the box with zero setup; explicit keys are only
for operators who want to manage them centrally.

    VAPID_PUBLIC_KEY   base64url raw public key — also handed to the browser as
                       the applicationServerKey at subscribe time.
    VAPID_PRIVATE_KEY  base64url raw private key — signs the push JWT.
    VAPID_SUBJECT      contact URI for the push service (mailto:you@… or a URL).

Keys stay STABLE once generated (rotating them invalidates every device's
subscription), which is exactly why they're persisted rather than regenerated
per boot.
"""
from __future__ import annotations

import base64
import json
import logging
import os

import config
import logging_handler as log
import notifier

logger = logging.getLogger("cfm.alerts")

# Subscriptions the push service has permanently rejected get pruned on send.
_GONE_STATUS = {404, 410}

# How long the push service may hold a message for a device that is not
# reachable right now. pywebpush defaults to a TTL of 0, which RFC 8030 defines
# as "deliver immediately or discard" — a phone in Doze, with the radio asleep
# or briefly off-network is "unreachable" to FCM/APNs at that instant, so the
# alert silently vanished. A day covers an overnight phone-off; the alert stays
# active in the dashboard regardless, so a late delivery is still correct.
TTL_SECONDS = 24 * 60 * 60

# Every batch is a lock-screen alert the operator explicitly opted into, and all
# of them are time-sensitive (kill switch, roll, assignment). "high" urgency is
# what lets Android deliver through Doze instead of batching it for later.
URGENCY = "high"

# Auto-generated keypair persisted here when the env vars are not set.
_VAPID_FILE = os.path.join(config.DATA_DIR, ".vapid_keys.json")
_cache: dict | None = None  # in-memory {"public":…, "private":…}


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _generate_keypair() -> dict:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    priv = _b64url(key.private_numbers().private_value.to_bytes(32, "big"))
    pub = _b64url(key.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint))
    return {"public": pub, "private": priv}


def _persisted_keys() -> dict:
    """Load the persisted VAPID pair, generating+saving it once on first use.

    Never raises: if the keypair can't be persisted (read-only FS) it is kept in
    memory for this process — push still works until restart. Returns {} only if
    key generation itself fails (cryptography missing), disabling the channel.
    """
    global _cache
    if _cache:
        return _cache
    try:
        with open(_VAPID_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        if data.get("public") and data.get("private"):
            _cache = {"public": data["public"], "private": data["private"]}
            return _cache
    except (OSError, ValueError):
        pass
    try:
        _cache = _generate_keypair()
    except Exception as e:  # noqa: BLE001 — no crypto -> channel simply stays off
        logger.error("VAPID key generation failed: %s", e)
        return {}
    try:
        os.makedirs(config.DATA_DIR, exist_ok=True)
        fd = os.open(_VAPID_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(_cache, fh)
    except OSError:
        pass  # in-memory only (resets on restart) — still usable this run
    return _cache


def _keys() -> dict:
    """Explicit env pair (only when BOTH are set) else the persisted pair."""
    epub = (os.environ.get("VAPID_PUBLIC_KEY") or "").strip()
    epriv = (os.environ.get("VAPID_PRIVATE_KEY") or "").strip()
    if epub and epriv:
        return {"public": epub, "private": epriv}
    return _persisted_keys()


def public_key() -> str:
    """The VAPID application server key the browser needs to subscribe."""
    return _keys().get("public", "")


def _private_key() -> str:
    return _keys().get("private", "")


def _subject() -> str:
    # A valid VAPID "sub" claim must be a mailto: or https: URI.
    subj = (os.environ.get("VAPID_SUBJECT") or "").strip()
    return subj or "mailto:alerts@example.com"


def keys_configured() -> bool:
    """True when a VAPID keypair is available (explicit or auto-generated)."""
    k = _keys()
    return bool(k.get("public") and k.get("private"))


# ---------------------------------------------------------------------------
# Subscription storage (state.json: alerts.push_subscriptions — list of dicts,
# each the raw browser PushSubscription JSON keyed by its unique endpoint URL).
# ---------------------------------------------------------------------------
def _subs_container(state: dict) -> list[dict]:
    return state.setdefault("alerts", {}).setdefault("push_subscriptions", [])


def list_subscriptions(state: dict | None = None) -> list[dict]:
    state = state or log.load_state()
    return list(_subs_container(state))


def all_subscriptions() -> list[dict]:
    """Every device registered on ANY book, deduped by endpoint.

    A phone is registered once, by whichever account happened to be on screen —
    but it is the operator's phone, not that account's, and an alert raised on a
    second book is exactly as urgent. So DELIVERY reads the union while the
    subscription record itself stays in the book it was made from (state.json is
    the only store there is). Degrades to the active book if the registry can't
    be read: fewer devices is recoverable, a crashed alert run is not.
    """
    try:
        import accounts
    except Exception:  # noqa: BLE001
        return list_subscriptions()
    seen: set[str] = set()
    out: list[dict] = []
    for acct in accounts.list_accounts(include_archived=True):
        try:
            with accounts.use(acct["id"]):
                subs = list_subscriptions()
        except Exception as e:  # noqa: BLE001 — one unreadable book must not mute the rest
            logger.warning("could not read push subscriptions for account %s: %s",
                           acct["id"], e)
            continue
        for sub in subs:
            endpoint = sub.get("endpoint")
            if endpoint and endpoint not in seen:
                seen.add(endpoint)
                out.append(sub)
    return out


def subscription_count() -> int:
    return len(all_subscriptions())


def add_subscription(sub: dict) -> dict:
    """Persist a browser PushSubscription (idempotent on its endpoint)."""
    endpoint = (sub or {}).get("endpoint")
    if not endpoint or not (sub.get("keys") or {}).get("p256dh") or not sub["keys"].get("auth"):
        raise ValueError("invalid push subscription (missing endpoint/keys)")
    state = log.load_state()
    subs = _subs_container(state)
    record = {"endpoint": endpoint, "keys": sub["keys"],
              "added_at": log.utcnow()}
    for i, existing in enumerate(subs):
        if existing.get("endpoint") == endpoint:
            record["added_at"] = existing.get("added_at", record["added_at"])
            subs[i] = record
            log.save_state(state)
            return {"ok": True, "updated": True, "count": len(subs)}
    subs.append(record)
    log.save_state(state)
    return {"ok": True, "updated": False, "count": len(subs)}


def _drop_endpoints(endpoints: set[str]) -> int:
    """Remove these endpoints from EVERY book.

    Unsubscribing a device (or pruning one the push service says is gone) has to
    reach every account, or the phone keeps getting alerts from the books the
    removal didn't touch."""
    removed = 0
    try:
        import accounts
        account_ids = [a["id"] for a in accounts.list_accounts(include_archived=True)]
    except Exception:  # noqa: BLE001 — degrade to the active book
        account_ids = [None]

    def drop_here() -> int:
        state = log.load_state()
        subs = _subs_container(state)
        before = len(subs)
        subs[:] = [s for s in subs if s.get("endpoint") not in endpoints]
        if len(subs) != before:
            log.save_state(state)
        return before - len(subs)

    for account_id in account_ids:
        try:
            if account_id is None:
                removed += drop_here()
            else:
                import accounts
                with accounts.use(account_id):
                    removed += drop_here()
        except Exception as e:  # noqa: BLE001 — one book must not block the others
            logger.warning("could not drop push subscription(s) from account %s: %s",
                           account_id, e)
    return removed


def remove_subscription(endpoint: str) -> dict:
    removed = _drop_endpoints({endpoint})
    return {"ok": True, "removed": removed, "count": subscription_count()}


def _prune(endpoints: set[str]) -> None:
    """Drop endpoints the push service has permanently rejected, from every book."""
    if not endpoints:
        return
    _drop_endpoints(endpoints)


def configured() -> bool:
    """Channel is deliverable only when keys are set AND a device subscribed."""
    return keys_configured() and subscription_count() > 0


# ---------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------
def _payload(subject: str, body: str, alerts: list[dict]) -> str:
    # The batch arrives in EVALUATOR order, not severity order — and the daily
    # digest (LOW) is evaluated first, so on the first pass of a day it leads
    # every batch. The severity here drives the service worker's
    # requireInteraction (CRITICAL must not be dismissable by accident), so it
    # has to be the WORST in the batch, exactly as the subject line reports it.
    worst = "ALERT"
    if alerts:
        worst = min(alerts, key=lambda a: notifier.SEVERITY_ORDER.get(
            a.get("severity"), 9)).get("severity") or "ALERT"
    tickers = sorted({a["ticker"] for a in alerts if a.get("ticker")})
    # A single ACTIONABLE alert deep-links straight to its prefilled ticket; a
    # batch with several (no single right action to jump to) opens the
    # dashboard. Informational alerts with no link (the daily digest) do not
    # count — a roll that trips alongside the morning digest still lands on its
    # roll ticket.
    #
    # Tab links (the monthly payout summary's /?tab=Payouts, a game screen) only
    # open a screen to read; an action link (/?action=…, a prefilled ticket) is
    # what the page is FOR. On the first days of a month the monthly summary
    # rides in the same batch as a routine roll — before this, the two links
    # made it "several" and the roll page opened the bare dashboard. So: one
    # action link wins over any number of tab links.
    linked = [a["action_url"] for a in alerts if a.get("action_url")]
    actions = [u for u in linked if "action=" in u]
    if actions:
        url = actions[0] if len(actions) == 1 else None
    else:
        url = linked[0] if len(linked) == 1 else None
    # Notifications sharing a tag replace each other on the lock screen, so a
    # delivery check (alerts.test_delivery) gets its own tag: it must never
    # overwrite a real page the operator has not looked at yet.
    is_test = bool(alerts) and all(a.get("test") for a in alerts)
    return json.dumps({
        "title": subject,
        "body": body,
        "severity": worst,
        "count": len(alerts),
        "tickers": tickers,
        "tag": "cfm-test" if is_test else "cfm-alerts",
        "url": url or "/",
    })


def _rejected_for_good(code: int | None, response) -> bool:
    """True when the push service says this subscription can never work again.

    404/410 is the device having unsubscribed (or the browser data wiped). FCM
    also answers 403 ``VapidPkHashMismatch`` when the subscription was created
    against a DIFFERENT application-server key than the one signing this push —
    i.e. the server's VAPID pair changed after the phone enrolled. That
    subscription is dead for this server; keeping it just fails every batch.
    The device re-enrolls with the current key the next time the app opens
    (see frontend/src/push.js), which is the only cure.
    """
    if code in _GONE_STATUS:
        return True
    if code == 403:
        text = str(getattr(response, "text", "") or "")
        return "mismatch" in text.lower()
    return False


def send(subject: str, body: str, alerts: list[dict]) -> None:
    """Push one batch to every stored subscription. Prunes dead subscriptions.

    Raises on a hard misconfiguration (missing library/keys) so the notifier
    records the channel as failed; per-subscription delivery errors are absorbed
    (one dead phone must not block the others).
    """
    if not keys_configured():
        raise RuntimeError("VAPID keys not configured")
    try:
        from pywebpush import WebPushException, webpush
    except ImportError as e:  # pragma: no cover - dep missing in a stripped env
        raise RuntimeError("pywebpush not installed") from e

    # Every registered device, whichever book it was registered from — see
    # all_subscriptions().
    subs = all_subscriptions()
    if not subs:
        return
    data = _payload(subject, body, alerts)
    claims = {"sub": _subject()}
    priv = _private_key()
    dead: set[str] = set()
    sent = 0
    errors: list[str] = []
    for sub in subs:
        info = {"endpoint": sub["endpoint"], "keys": sub["keys"]}
        try:
            webpush(subscription_info=info, data=data,
                    vapid_private_key=priv, vapid_claims=dict(claims),
                    ttl=TTL_SECONDS, headers={"Urgency": URGENCY}, timeout=20)
            sent += 1
        except WebPushException as e:  # noqa: PERF203 — per-sub isolation
            response = getattr(e, "response", None)
            code = getattr(response, "status_code", None)
            if _rejected_for_good(code, response):
                dead.add(sub["endpoint"])
            errors.append(f"{code or 'error'}: {str(e).splitlines()[0]}")
            logger.error("web push to %s… failed (%s): %s",
                         sub["endpoint"][:40], code, e)
        except Exception as e:  # noqa: BLE001 — never let one sub sink the batch
            errors.append(str(e).splitlines()[0] if str(e) else type(e).__name__)
            logger.error("web push to %s… errored: %s", sub["endpoint"][:40], e)
    _prune(dead)
    if sent == 0 and subs:
        # Surface the push service's own reason (status + first line) so the
        # "Send test" toast and the alert log say WHY, not just "0 devices".
        detail = "; ".join(dict.fromkeys(errors))[:300]
        pruned = f", {len(dead)} dead subscription(s) removed" if dead else ""
        raise RuntimeError(f"web push reached 0/{len(subs)} devices{pruned}"
                           + (f" — {detail}" if detail else ""))
