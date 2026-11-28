import hashlib
import hmac
import ipaddress
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


class BudgetExceeded(Exception):
    pass


class BudgetStore:
    """Persistent atomic counters; no raw client IPs are stored."""

    def __init__(self, path: str, daily_limit: int, rate_limit: int, global_rate_limit: int = 30):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path, self.daily_limit, self.rate_limit = path, daily_limit, rate_limit
        self.global_rate_limit = global_rate_limit
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS counters (bucket TEXT PRIMARY KEY, count INTEGER NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO settings VALUES ('rate_salt', ?)", (secrets.token_hex(32),))
            self.salt = db.execute("SELECT value FROM settings WHERE key='rate_salt'").fetchone()[0].encode()

    def connect(self):
        return sqlite3.connect(self.path, timeout=5)

    def reserve(self, bucket: str, limit: int):
        self.reserve_many([(bucket, limit)])

    def reserve_many(self, buckets: list[tuple[str, int]]):
        """Atomically reserve multiple counters, without partial consumption."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for bucket, limit in buckets:
                count = db.execute("SELECT count FROM counters WHERE bucket=?", (bucket,)).fetchone()
                if count and count[0] >= limit:
                    if bucket.startswith("ip:"):
                        message = "Hourly request limit reached"
                    elif bucket.startswith("jobs:"):
                        message = "Hourly job limit reached"
                    else:
                        message = "Daily inference limit reached"
                    raise BudgetExceeded(message)
            for bucket, _ in buckets:
                db.execute("INSERT INTO counters VALUES (?,1) ON CONFLICT(bucket) DO UPDATE SET count=count+1", (bucket,))

    def llm(self):
        self.reserve("llm:" + datetime.now(timezone.utc).strftime("%Y-%m-%d"), self.daily_limit)

    def llm_count(self):
        bucket = "llm:" + datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self.connect() as db:
            row = db.execute("SELECT count FROM counters WHERE bucket=?", (bucket,)).fetchone()
        return row[0] if row else 0

    def client_key(self, address: str) -> str:
        """Return a salted digest for a /24, /64, or shared invalid-address group."""
        try:
            parsed = ipaddress.ip_address(address.strip())
            if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped:
                parsed = parsed.ipv4_mapped
            network = ipaddress.ip_network(
                f"{parsed}/{24 if parsed.version == 4 else 64}", strict=False
            )
            identity = str(network)
        except (AttributeError, ValueError):
            identity = "unknown"
        return hmac.new(self.salt, identity.encode(), hashlib.sha256).hexdigest()

    def client(self, address: str):
        digest = self.client_key(address)
        hour = datetime.now(timezone.utc).strftime("%Y-%m-%d-%H")
        self.reserve("ip:" + hour + ":" + digest, self.rate_limit)

    def job_budgets(self, address: str):
        """Reserve both hourly network and global accepted-job budgets."""
        hour = datetime.now(timezone.utc).strftime("%Y-%m-%d-%H")
        digest = self.client_key(address)
        self.reserve_many([
            ("ip:" + hour + ":" + digest, self.rate_limit),
            ("jobs:" + hour, self.global_rate_limit),
        ])

