import datetime as dt
import hashlib
import json
import os
import sys
import time

import firebase_admin
from firebase_admin import credentials, firestore
from nepse import Nepse

OPEN_BY = dt.time(11, 30)   # never open by this time = holiday, stop
STOP_AT = dt.time(15, 5)    # last snapshot, just after the 15:00 close
EVERY = 60                  # seconds between snapshots
HEARTBEAT = 300             # write at least this often, even if nothing changed


def npt_now():
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) + dt.timedelta(hours=5, minutes=45)


def new_client():
    n = Nepse()
    n.setTLSVerification(False)
    return n


def market_open(n):
    st = n.isNepseOpen()
    v = st.get("isOpen", st.get("status")) if isinstance(st, dict) else st
    if isinstance(v, bool):
        return v
    return str(v).strip().upper() in ("OPEN", "TRUE", "1")


def safe(fn):
    try:
        return fn()
    except Exception as e:
        print("  optional call failed:", repr(e), flush=True)
        return None


def build(n):
    is_open = market_open(n)
    live = n.getLiveMarket()
    rows = [
        {
            "s": r.get("symbol"), "n": r.get("securityName"),
            "o": r.get("openPrice"), "h": r.get("highPrice"), "l": r.get("lowPrice"),
            "c": r.get("lastTradedPrice"), "p": r.get("previousClose"),
            "pc": r.get("percentageChange"),
            "q": r.get("totalTradeQuantity"), "v": r.get("totalTradeValue"),
            "t": r.get("lastUpdatedDateTime"),
        }
        for r in live if r.get("symbol")
    ]
    payload = {"prices": rows, "index": safe(n.getNepseIndex), "summary": safe(n.getSummary)}
    return is_open, json.dumps(payload, separators=(",", ":"), default=str)


def main():
    once = len(sys.argv) > 1 and sys.argv[1] == "once"   # test mode: one snapshot, any time
    if not once:
        now = npt_now()
        if now.weekday() > 4 or now.time() >= STOP_AT:
            print("Outside trading hours, nothing to do")
            return
    firebase_admin.initialize_app(credentials.Certificate(json.loads(os.environ["FIREBASE_KEY"])))
    ref = firestore.client().collection("live").document("latest")

    n, opened_seen, last_hash, last_write, errors = None, False, "", 0.0, 0
    while True:
        t0 = time.time()
        try:
            if n is None:
                n = new_client()
            is_open, text = build(n)
            opened_seen = opened_seen or is_open
            h = hashlib.sha1(text.encode()).hexdigest() + str(is_open)
            if once or h != last_hash or time.time() - last_write >= HEARTBEAT:
                ref.set({"asOf": npt_now().isoformat(timespec="seconds"), "isOpen": is_open, "json": text})
                last_hash, last_write = h, time.time()
                print(npt_now().strftime("%H:%M:%S"), "written", len(text), "bytes, open =", is_open, flush=True)
            errors = 0
        except Exception as e:
            errors += 1
            n = None   # rebuild the NEPSE client next cycle
            print("cycle failed:", repr(e), flush=True)
            if once or errors >= 30:
                sys.exit(1)   # a red run emails you
        if once:
            return
        now = npt_now().time()
        if now >= STOP_AT:
            print("Market finished")
            return
        if not opened_seen and now >= OPEN_BY:
            print("Market did not open today (holiday?)")
            return
        time.sleep(max(1, EVERY - (time.time() - t0)))


main()
