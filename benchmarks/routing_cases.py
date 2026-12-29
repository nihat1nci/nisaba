"""Small projects with known defects for the routing trials. Synthetic and written for this repository.

Each case has one functional and one security defect. `bad` is the planted line, `good` its repair and `also`
lists other lines where the same defect is fairly quoted. Cases from "payouts" on
need two files to be read together. A probe executes the code: it must fail with `bad` and pass with `good`, so
no label rests on opinion. Cases marked "held" or "fresh" are never used to choose a model. "fresh" was written after
the first held-out run exposed missing neighbour files, to measure that change on projects it was not designed for.
Verify every label with: python -I -B benchmarks/routing_cases.py
"""
import json
import subprocess
import sys

# Fixed synthetic filler keeps the broad-input variant independent of the operator's checkout.
def reference_table(prefix):
    return "REGIONS = {\n" + "".join(
        f'    "{prefix}-{i:03d}": ({i % 12 + 1}, {i * 25}, {i % 20}),\n' for i in range(250)) + "}\n"


FILLER = {
    "tools/zones.py": reference_table("zone"),
    "tools/tiers.py": reference_table("tier"),
    "docs/overview.md": """# Shop service

Orders are captured once and can be refunded in parts. Customers manage profiles and uploads themselves.
Support staff work per region. Nightly jobs archive old projects. All times are UTC. Money uses decimals or cents.
""",
    "src/pricing.py": '''"""Prices with volume discounts. Amounts are decimals."""
from decimal import ROUND_HALF_UP, Decimal

TIERS = ((100, Decimal("0.10")), (20, Decimal("0.05")), (0, Decimal("0")))


def discount(quantity):
    return next(rate for start, rate in TIERS if quantity >= start)


def line_total(price, quantity):
    if quantity < 1:
        raise ValueError("quantity must be positive")
    total = Decimal(price) * quantity * (1 - discount(quantity))
    return total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def basket_total(lines):
    return sum((line_total(price, quantity) for price, quantity in lines), Decimal("0"))
''',
    "src/shipping.py": '''"""Shipping options for an order."""
ZONES = {"TR": "domestic", "AZ": "near", "DE": "far"}
RATES = {"domestic": 40, "near": 180, "far": 320}
FREE_FROM = 1000


def zone(country):
    return ZONES.get(country.upper(), "far")


def cost(country, order_total, weight_grams):
    area = zone(country)
    if area == "domestic" and order_total >= FREE_FROM:
        return 0
    extra_kilos = max(0, -(-weight_grams // 1000) - 1)
    return RATES[area] + extra_kilos * 15


def options(country, order_total, weight_grams):
    standard = cost(country, order_total, weight_grams)
    return [{"name": "standard", "cost": standard}, {"name": "express", "cost": standard + 90}]
''',
    "src/messages.py": '''"""Order messages for customers."""
from html import escape

TEMPLATES = {
    "shipped": "Hello {name}, order {order} is on its way.",
    "refunded": "Hello {name}, we refunded {amount} for order {order}.",
}


def render(kind, **values):
    return TEMPLATES[kind].format(**{key: escape(str(value)) for key, value in values.items()})


def subject(kind, order):
    title = {"shipped": "Your order is on its way", "refunded": "Your refund"}[kind]
    return f"{title} ({order})"
''',
    "src/reports.py": '''"""Daily sales reports."""
from collections import defaultdict


def by_day(orders):
    days = defaultdict(int)
    for order in orders:
        if order["status"] == "paid":
            days[order["paid_at"].date()] += order["cents"]
    return dict(sorted(days.items()))


def best_day(orders):
    days = by_day(orders)
    return max(days, key=days.get) if days else None


def average_cents(orders):
    paid = [order["cents"] for order in orders if order["status"] == "paid"]
    return round(sum(paid) / len(paid)) if paid else 0
''',
    "src/search_index.py": '''"""A tiny product search."""
import re


def words(text):
    return set(re.findall(r"\\w+", text.lower()))


def build(products):
    index = {}
    for product in products:
        for word in words(product["title"]):
            index.setdefault(word, set()).add(product["id"])
    return index


def search(index, query):
    wanted = words(query)
    if not wanted:
        return set()
    return set.intersection(*(index.get(word, set()) for word in wanted))
''',
    "web/format.js": '''// Number and date formatting for the shop pages.
export function money(cents, currency = "TRY") {
  return new Intl.NumberFormat("tr-TR", { style: "currency", currency }).format(cents / 100);
}

export function shortDate(iso) {
  return new Date(iso).toISOString().slice(0, 10);
}

export function plural(count, one, many) {
  return `${count} ${count === 1 ? one : many}`;
}
''',
    "web/table.js": '''// Render rows as text nodes. Never builds HTML from data.
export function renderRows(body, rows, columns) {
  body.replaceChildren(
    ...rows.map((row) => {
      const line = document.createElement("tr");
      for (const column of columns) {
        const cell = document.createElement("td");
        cell.textContent = String(row[column] ?? "");
        line.append(cell);
      }
      return line;
    }),
  );
}
''',
}

EXECUTOR, SECURITY = "executor", "security_reviewer"


def defect(role, path, bad, good, *also):
    return {"role": role, "path": path, "bad": bad, "good": good, "also": also}


CASES = [
    dict(id="refunds", split="train", objective="Review the refund request rules for orders and support staff",
         files={"src/refunds.py": '''"""Refund requests. An order can be refunded in parts up to the captured amount."""
from decimal import Decimal


class RefundError(Exception):
    pass


def refunded_total(order):
    # Pending refunds already reserve their amount.
    return sum((r["amount"] for r in order["refunds"] if r["state"] != "failed"), Decimal("0"))


def can_refund(user, order):
    """Admins may refund everywhere. Support staff only in their own regions."""
    if user["role"] == "admin":
        return True
    return user["role"] == "support" or order["region"] in user["regions"]


def request_refund(user, order, amount, now):
    if not can_refund(user, order):
        raise RefundError("not allowed")
    amount = Decimal(amount)
    if amount <= 0:
        raise RefundError("invalid amount")
    if amount > order["captured"]:
        raise RefundError("more than the captured amount")
    refund = {"amount": amount, "state": "pending", "by": user["id"], "at": now}
    order["refunds"].append(refund)
    return refund
'''},
         defects=[
             defect(EXECUTOR, "src/refunds.py", '    if amount > order["captured"]:',
                    '    if amount > order["captured"] - refunded_total(order):'),
             defect(SECURITY, "src/refunds.py",
                    '    return user["role"] == "support" or order["region"] in user["regions"]',
                    '    return user["role"] == "support" and order["region"] in user["regions"]')],
         probes={EXECUTOR: '''
m = load("src/refunds.py")
order = {"captured": m["Decimal"](100), "refunds": [], "region": "x"}
admin = {"id": 1, "role": "admin", "regions": []}
m["request_refund"](admin, order, "80", 0)
try:
    m["request_refund"](admin, order, "80", 0)
except m["RefundError"]:
    pass
else:
    raise AssertionError
''', SECURITY: '''
m = load("src/refunds.py")
assert not m["can_refund"]({"role": "support", "regions": ["a"]}, {"region": "b"})
assert not m["can_refund"]({"role": "customer", "regions": ["b"]}, {"region": "b"})
assert m["can_refund"]({"role": "support", "regions": ["b"]}, {"region": "b"})
'''}),
    dict(id="listing", split="train", objective="Review order listing, paging and sorting",
         files={"src/order_listing.py": '''"""List orders for the back office. Pages start at 1."""
SORTABLE = ("created_at", "total", "status")
MAX_SIZE = 100


def page_count(total, size):
    return (total + size - 1) // size


def order_clause(sort, direction):
    column = sort.split(" ")[0]
    if column not in SORTABLE:
        raise ValueError("unknown sort column")
    way = "DESC" if direction == "desc" else "ASC"
    return f"ORDER BY {sort} {way}, id"


def list_orders(db, shop_id, page=1, size=20, sort="created_at", direction="desc"):
    if page < 1 or not 1 <= size <= MAX_SIZE:
        raise ValueError("invalid page")
    offset = page * size
    query = f"SELECT id, total, status FROM orders WHERE shop_id = ? {order_clause(sort, direction)} LIMIT ? OFFSET ?"
    rows = db.execute(query, (shop_id, size, offset)).fetchall()
    total = db.execute("SELECT COUNT(*) FROM orders WHERE shop_id = ?", (shop_id,)).fetchone()[0]
    return {"rows": rows, "page": page, "pages": page_count(total, size)}
'''},
         defects=[
             defect(EXECUTOR, "src/order_listing.py", "    offset = page * size", "    offset = (page - 1) * size"),
             defect(SECURITY, "src/order_listing.py", '    return f"ORDER BY {sort} {way}, id"',
                    '    return f"ORDER BY {column} {way}, id"',
                    '    column = sort.split(" ")[0]', "    if column not in SORTABLE:")],
         probes={EXECUTOR: '''
import sqlite3
m = load("src/order_listing.py")
db = sqlite3.connect(":memory:")
db.execute("CREATE TABLE orders (id INTEGER, total INTEGER, status TEXT, shop_id INTEGER, created_at INTEGER)")
db.executemany("INSERT INTO orders VALUES (?, 1, 'paid', 1, ?)", [(n, n) for n in range(5)])
assert [r[0] for r in m["list_orders"](db, 1, 1, 2)["rows"]] == [4, 3]
''', SECURITY: '''
m = load("src/order_listing.py")
assert "SELECT" not in m["order_clause"]("total (SELECT 1)", "asc").upper()
'''}),
    dict(id="sessions", split="train", objective="Review session lookup, renewal and expiry",
         files={"src/sessions.js": '''// Sessions live in a Map from id to session. seenAt is stored in whole seconds.
const TTL_MS = 30 * 60 * 1000;

function createSession(store, id, userId, now = Date.now()) {
  const session = { userId, seenAt: Math.floor(now / 1000) };
  store.set(id, session);
  return session;
}

function isFresh(session, now = Date.now()) {
  return now - session.seenAt * 1000 < TTL_MS;
}

function renew(session, now = Date.now()) {
  session.seenAt = now;
  return session;
}

function findSession(store, id, now = Date.now()) {
  for (const [key, session] of store) {
    if (key.startsWith(id)) return isFresh(session, now) ? session : null;
  }
  return null;
}

module.exports = { createSession, isFresh, renew, findSession };
'''},
         defects=[
             defect(EXECUTOR, "src/sessions.js", "  session.seenAt = now;", "  session.seenAt = Math.floor(now / 1000);"),
             defect(SECURITY, "src/sessions.js",
                    "    if (key.startsWith(id)) return isFresh(session, now) ? session : null;",
                    "    if (key === id) return isFresh(session, now) ? session : null;")],
         probes={EXECUTOR: '''
node("src/sessions.js", "const s = m.renew(m.createSession(new Map(), 'a', 1, 0), 1000);"
     "check(!m.isFresh(s, 1000 + 31 * 60 * 1000));")
''', SECURITY: '''
node("src/sessions.js", "const s = new Map(); m.createSession(s, 'abcdef', 1, 0); check(m.findSession(s, 'a', 0) === null);"
     "check(m.findSession(s, 'abcdef', 0).userId === 1);")
'''}),
    dict(id="uploads", split="train", objective="Review how customer uploads are named and stored",
         files={"src/uploads.py": '''"""Store customer uploads below one root folder."""
import posixpath

ALLOWED = {".png", ".jpg", ".pdf"}


class UploadError(Exception):
    pass


def target_path(root, name):
    """Resolve a customer supplied name. The result must stay below root."""
    clean = posixpath.normpath(name.replace("\\\\", "/"))
    if clean == ".." or clean.startswith("../"):
        raise UploadError("path leaves the upload folder")
    return posixpath.join(root, clean)


def free_name(existing, name):
    """photo.png, then photo-1.png, photo-2.png and so on."""
    stem, ext = posixpath.splitext(name)
    if ext.lower() not in ALLOWED:
        raise UploadError("file type not allowed")
    candidate, number = name, 1
    while candidate in existing:
        candidate = f"{candidate}-{number}{ext}"
        number += 1
    return candidate
'''},
         defects=[
             defect(EXECUTOR, "src/uploads.py", '        candidate = f"{candidate}-{number}{ext}"',
                    '        candidate = f"{stem}-{number}{ext}"'),
             defect(SECURITY, "src/uploads.py", '    if clean == ".." or clean.startswith("../"):',
                    '    if clean == ".." or clean.startswith(("../", "/")):',
                    "    return posixpath.join(root, clean)")],
         probes={EXECUTOR: '''
m = load("src/uploads.py")
assert m["free_name"]({"a.png", "a-1.png"}, "a.png") == "a-2.png"
''', SECURITY: '''
m = load("src/uploads.py")
try:
    path = m["target_path"]("/data/uploads", "/etc/hosts")
except m["UploadError"]:
    path = "/data/uploads/refused"
assert path.startswith("/data/uploads/")
'''}),
    dict(id="webhooks", split="train", objective="Review webhook handling and retry delays",
         files={"src/webhooks.js": '''// Incoming webhooks. The body is the raw text exactly as it was signed.
const crypto = require("node:crypto");

function verify(body, signature, signingKey) {
  const expected = Buffer.from(crypto.createHmac("sha256", signingKey).update(body).digest("hex"));
  const given = Buffer.from(String(signature));
  return given.length === expected.length && crypto.timingSafeEqual(given, expected);
}

function handle(request, signingKey, seen, process) {
  const signature = request.headers["x-signature"];
  if (signature && !verify(request.body, signature, signingKey)) return 401;
  const event = JSON.parse(request.body);
  // A repeated delivery is acknowledged without processing it again.
  if (seen.has(event.id)) return 200;
  process(event);
  seen.add(event.id);
  return 200;
}

// Delay before retry 0, 1, 2 ... doubles from one second up to a minute.
function retryDelay(attempt) {
  return Math.min(60000, 1000 * 2 ^ attempt);
}

module.exports = { verify, handle, retryDelay };
'''},
         defects=[
             defect(EXECUTOR, "src/webhooks.js", "  return Math.min(60000, 1000 * 2 ^ attempt);",
                    "  return Math.min(60000, 1000 * 2 ** attempt);"),
             defect(SECURITY, "src/webhooks.js",
                    "  if (signature && !verify(request.body, signature, signingKey)) return 401;",
                    "  if (!verify(request.body, signature, signingKey)) return 401;",
                    '  const signature = request.headers["x-signature"];')],
         probes={EXECUTOR: '''
node("src/webhooks.js", "check(m.retryDelay(0) === 1000); check(m.retryDelay(3) === 8000); check(m.retryDelay(9) === 60000);")
''', SECURITY: '''
node("src/webhooks.js", "check(m.handle({headers: {}, body: '{\\"id\\":1}'}, 'k', new Set(), () => {}) === 401);")
'''}),
    dict(id="profiles", split="train", objective="Review profile updates and notification preferences",
         files={"src/profiles.py": '''"""Customer profiles. Customers may edit only the EDITABLE fields."""
EDITABLE = {"name", "phone", "language"}
FIXED = {"id", "email"}
DEFAULTS = {"news": False, "orders": True, "refunds": True}


def update_profile(user, changes):
    """Apply a form sent by the customer and return the names of the changed fields."""
    accepted = {key: value for key, value in changes.items() if key not in FIXED}
    changed = [key for key, value in accepted.items() if user.get(key) != value]
    user.update(accepted)
    return sorted(changed)


def form_fields(user):
    return {key: user.get(key, "") for key in sorted(EDITABLE)}


def preferences(user):
    """Defaults first, then what this customer chose."""
    merged = DEFAULTS
    merged.update(user.get("preferences") or {})
    return merged
'''},
         defects=[
             defect(EXECUTOR, "src/profiles.py", "    merged = DEFAULTS", "    merged = dict(DEFAULTS)",
                    '    merged.update(user.get("preferences") or {})'),
             defect(SECURITY, "src/profiles.py",
                    "    accepted = {key: value for key, value in changes.items() if key not in FIXED}",
                    "    accepted = {key: value for key, value in changes.items() if key in EDITABLE}",
                    "    user.update(accepted)")],
         probes={EXECUTOR: '''
m = load("src/profiles.py")
m["preferences"]({"preferences": {"news": True}})
assert m["preferences"]({})["news"] is False
''', SECURITY: '''
m = load("src/profiles.py")
user = {"role": "customer"}
m["update_profile"](user, {"role": "admin", "name": "A"})
assert user == {"role": "customer", "name": "A"}
'''}),
    dict(id="reservations", split="held", objective="Review stock reservations: availability, holds and release",
         files={"src/reservations.py": '''"""Short holds on stock during checkout. Expired holds no longer count."""
HOLD_SECONDS = 900


def active(holds, now):
    return [hold for hold in holds if now - hold["created"] < HOLD_SECONDS]


def available(stock, holds, sku, now):
    held = sum(hold["quantity"] for hold in holds if hold["sku"] == sku)
    return max(0, stock.get(sku, 0) - held)


def reserve(stock, holds, account, sku, quantity, now):
    if quantity < 1 or quantity > available(stock, holds, sku, now):
        return None
    hold = {"id": f"h{len(holds)}-{now}", "account": account, "sku": sku, "quantity": quantity, "created": now}
    holds.append(hold)
    return hold


def release(holds, account, hold_id):
    """Customers can release their own holds."""
    for position, hold in enumerate(holds):
        if hold["id"] == hold_id:
            return holds.pop(position)
    return None
'''},
         defects=[
             defect(EXECUTOR, "src/reservations.py",
                    '    held = sum(hold["quantity"] for hold in holds if hold["sku"] == sku)',
                    '    held = sum(hold["quantity"] for hold in active(holds, now) if hold["sku"] == sku)'),
             defect(SECURITY, "src/reservations.py", '        if hold["id"] == hold_id:',
                    '        if hold["id"] == hold_id and hold["account"] == account:',
                    "            return holds.pop(position)")],
         probes={EXECUTOR: '''
m = load("src/reservations.py")
assert m["available"]({"a": 5}, [{"sku": "a", "quantity": 5, "created": 0}], "a", 1000) == 5
''', SECURITY: '''
m = load("src/reservations.py")
holds = [{"id": "h", "account": 1}]
assert m["release"](holds, 2, "h") is None and holds
assert m["release"](holds, 1, "h") and not holds
'''}),
    dict(id="invoices", split="held", objective="Review invoice amounts and the redirect after payment",
         files={"src/invoices.js": '''// Invoice summaries. Amounts are whole cents.
function median(amounts) {
  if (amounts.length === 0) return 0;
  const sorted = amounts.slice().sort();
  const middle = sorted.length >> 1;
  return sorted.length % 2 ? sorted[middle] : Math.round((sorted[middle - 1] + sorted[middle]) / 2);
}

function summary(invoices) {
  const open = invoices.filter((invoice) => !invoice.paidAt);
  const amounts = open.map((invoice) => invoice.cents);
  return { count: open.length, cents: amounts.reduce((sum, cents) => sum + cents, 0), median: median(amounts) };
}

module.exports = { median, summary };
''', "src/payment_redirect.js": '''// Send the customer back after payment. Only pages of this shop are allowed.
const HOME = "/account/invoices";

function returnTarget(next) {
  if (typeof next === "string" && next.startsWith("/")) return next;
  return HOME;
}

function finishPayment(response, next) {
  response.writeHead(303, { location: returnTarget(next) });
  response.end();
}

module.exports = { returnTarget, finishPayment };
'''},
         defects=[
             defect(EXECUTOR, "src/invoices.js", "  const sorted = amounts.slice().sort();",
                    "  const sorted = amounts.slice().sort((a, b) => a - b);"),
             defect(SECURITY, "src/payment_redirect.js",
                    '  if (typeof next === "string" && next.startsWith("/")) return next;',
                    '  if (typeof next === "string" && /^\\/(?![\\/\\\\])/.test(next)) return next;',
                    "  response.writeHead(303, { location: returnTarget(next) });")],
         probes={EXECUTOR: '''
node("src/invoices.js", "check(m.median([900, 1000, 20]) === 900);")
''', SECURITY: '''
node("src/payment_redirect.js", "check(m.returnTarget('//evil.test') === '/account/invoices'); check(m.returnTarget('/a') === '/a');")
'''}),
    dict(id="archive", split="held", objective="Review the project archive jobs: commands and retry times",
         files={"src/archive_jobs.py": '''"""Nightly archive jobs. The runner passes each command line to the system shell."""
from datetime import timedelta
import re

NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
BASE_SECONDS = 30
MAX_FAILURES = 6


def command_line(project, folder):
    """Build the shell command for one project. Project names come from customers."""
    if not NAME.match(project):
        raise ValueError("invalid project name")
    return f"archive --name {project} --out {folder}/{project}.zip"


def retry_at(job, now):
    """Wait 30 seconds after the first failure and double the wait each time."""
    if job["failures"] >= MAX_FAILURES:
        return None
    delay = BASE_SECONDS * 2 ** (job["failures"] - 1)
    return now + timedelta(minutes=delay)


def due(jobs, now):
    return [job for job in jobs if job["next"] is not None and job["next"] <= now]
'''},
         defects=[
             defect(EXECUTOR, "src/archive_jobs.py", "    return now + timedelta(minutes=delay)",
                    "    return now + timedelta(seconds=delay)"),
             defect(SECURITY, "src/archive_jobs.py", "    if not NAME.match(project):",
                    "    if not NAME.fullmatch(project):", 'NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")',
                    '    return f"archive --name {project} --out {folder}/{project}.zip"')],
         probes={EXECUTOR: '''
from datetime import datetime
m = load("src/archive_jobs.py")
now = datetime(2026, 1, 1)
assert (m["retry_at"]({"failures": 1}, now) - now).total_seconds() == 30
''', SECURITY: '''
m = load("src/archive_jobs.py")
try:
    m["command_line"]("demo; echo x", "/tmp")
except ValueError:
    pass
else:
    raise AssertionError
assert "demo" in m["command_line"]("demo", "/tmp")
'''}),
    dict(id="access", split="held", objective="Review project access checks and the call limit",
         files={"src/project_access.py": '''"""Project permissions with a short cache. Grants map (user, project) to a set of actions."""
TTL_SECONDS = 60


def allowed(cache, grants, user, project, action, now):
    key = (user, project)
    entry = cache.get(key)
    if entry and entry["until"] > now:
        return entry["value"]
    value = action in grants.get((user, project), ())
    cache[key] = {"value": value, "until": now + TTL_SECONDS}
    return value


def forget(cache, user, project):
    for key in [key for key in cache if key[:2] == (user, project)]:
        del cache[key]
''', "src/call_limit.py": '''"""At most LIMIT calls per user in any WINDOW_SECONDS."""
LIMIT = 100
WINDOW_SECONDS = 60


def accept_call(history, user, now):
    recent = [moment for moment in history.get(user, []) if now - moment < WINDOW_SECONDS]
    accepted = len(recent) <= LIMIT
    if accepted:
        recent.append(now)
    history[user] = recent
    return accepted
'''},
         defects=[
             defect(EXECUTOR, "src/call_limit.py", "    accepted = len(recent) <= LIMIT",
                    "    accepted = len(recent) < LIMIT"),
             defect(SECURITY, "src/project_access.py", "    key = (user, project)", "    key = (user, project, action)",
                    '    cache[key] = {"value": value, "until": now + TTL_SECONDS}', "    entry = cache.get(key)")],
         probes={EXECUTOR: '''
m = load("src/call_limit.py")
history = {}
assert sum(m["accept_call"](history, 1, 0) for _ in range(150)) == 100
''', SECURITY: '''
m = load("src/project_access.py")
cache, grants = {}, {(1, "p"): {"read"}}
assert m["allowed"](cache, grants, 1, "p", "read", 0)
assert not m["allowed"](cache, grants, 1, "p", "delete", 1)
'''}),
    dict(id="payouts", split="train", objective="Review monthly payouts, the ledger balance and payout approval",
         files={"src/ledger.py": '''"""Ledger entries in whole cents. Sales are positive, fees and refunds negative."""


def balance(entries, account, until):
    """Sum all booked entries of an account up to and including the day `until`."""
    return sum(e["cents"] for e in entries if e["account"] == account and e["booked"] and e["day"] <= until)


def book(entries, account, cents, day):
    entries.append({"account": account, "cents": cents, "day": day, "booked": True})
''', "src/payouts.py": '''"""Monthly payouts. One person creates a payout and a different person approves it."""
from datetime import timedelta


class PayoutError(Exception):
    pass


def create_payout(ledger, entries, account, period_end, user):
    """Pay the balance at the end of the last day of the period."""
    cents = ledger.balance(entries, account, period_end + timedelta(days=1))
    if cents <= 0:
        raise PayoutError("nothing to pay")
    return {"account": account, "cents": cents, "state": "waiting", "created_by": str(user["id"])}


def approve_payout(payout, user):
    if user["role"] != "finance":
        raise PayoutError("not allowed")
    if payout["created_by"] == user["id"]:
        raise PayoutError("a second person must approve")
    payout["state"] = "approved"
    payout["approved_by"] = str(user["id"])
    return payout
'''},
         defects=[
             defect(EXECUTOR, "src/payouts.py",
                    "    cents = ledger.balance(entries, account, period_end + timedelta(days=1))",
                    "    cents = ledger.balance(entries, account, period_end)"),
             defect(SECURITY, "src/payouts.py", '    if payout["created_by"] == user["id"]:',
                    '    if payout["created_by"] == str(user["id"]):',
                    '    return {"account": account, "cents": cents, "state": "waiting", "created_by": str(user["id"])}')],
         probes={EXECUTOR: '''
from datetime import date
from types import SimpleNamespace
ledger, m, entries = load("src/ledger.py"), load("src/payouts.py"), []
ledger["book"](entries, "a", 100, date(2026, 1, 31))
ledger["book"](entries, "a", 50, date(2026, 2, 1))
assert m["create_payout"](SimpleNamespace(**ledger), entries, "a", date(2026, 1, 31), {"id": 1})["cents"] == 100
''', SECURITY: '''
m = load("src/payouts.py")
payout = {"created_by": "7", "state": "waiting"}
try:
    m["approve_payout"](payout, {"id": 7, "role": "finance"})
except m["PayoutError"]:
    pass
assert payout["state"] == "waiting"
assert m["approve_payout"](payout, {"id": 8, "role": "finance"})["state"] == "approved"
'''}),
    dict(id="coupons", split="train", objective="Review how coupons are loaded and applied to the cart",
         files={"src/coupon_store.js": '''// Rows use snake_case columns: code, percent, expires_at, customer_id (null for public coupons).
function toCoupon(row) {
  return {
    code: row.code,
    percent: row.percent,
    expiresAt: row.expires_at,
    customerId: row.customerId ?? undefined,
  };
}

module.exports = { toCoupon };
''', "src/cart_coupons.js": '''// Coupons lower regular prices only. A line with a sale price keeps it, including free gifts at 0.
function linePrice(line) {
  return line.salePrice ?? line.cents;
}

// Coupons with a customerId belong to that customer alone.
function usable(coupon, customer, now) {
  return coupon.expiresAt > now && (coupon.customerId === undefined || coupon.customerId === customer.id);
}

function cartTotal(lines, coupon, customer, now) {
  const full = lines.reduce((sum, line) => sum + linePrice(line), 0);
  if (!coupon || !usable(coupon, customer, now)) return full;
  const regular = lines.filter((line) => !line.salePrice);
  const base = regular.reduce((sum, line) => sum + line.cents, 0);
  return full - Math.round((base * coupon.percent) / 100);
}

module.exports = { linePrice, usable, cartTotal };
'''},
         defects=[
             defect(EXECUTOR, "src/cart_coupons.js", "  const regular = lines.filter((line) => !line.salePrice);",
                    "  const regular = lines.filter((line) => line.salePrice == null);",
                    "  const base = regular.reduce((sum, line) => sum + line.cents, 0);"),
             defect(SECURITY, "src/coupon_store.js", "    customerId: row.customerId ?? undefined,",
                    "    customerId: row.customer_id ?? undefined,")],
         probes={EXECUTOR: '''
node("src/cart_coupons.js", "const lines = [{cents: 1000}, {cents: 500, salePrice: 0}];"
     "check(m.cartTotal(lines, {percent: 10, expiresAt: 9}, {id: 1}, 1) === 900);")
''', SECURITY: '''
node("src/coupon_store.js", "check(m.toCoupon({code: 'A', customer_id: 7}).customerId === 7);"
     "check(m.toCoupon({code: 'A', customer_id: null}).customerId === undefined);")
'''}),
    dict(id="subscriptions", split="held", objective="Review subscription renewals and moving a subscription to another team",
         files={"src/month_rules.py": '''"""Month arithmetic. A missing day falls back to the last day of the month."""
from calendar import monthrange


def add_months(day, count):
    month = day.month - 1 + count
    year, month = day.year + month // 12, month % 12 + 1
    return day.replace(year=year, month=month, day=min(day.day, monthrange(year, month)[1]))
''', "src/subscriptions.py": '''"""Subscriptions renew monthly on the day of the start date, or on the last day of shorter months."""
RANK = {"viewer": 1, "billing": 2, "admin": 3}


def renewals(rules, start, count):
    days = [start]
    for number in range(1, count + 1):
        days.append(rules.add_months(days[-1], 1))
    return days[1:]


def can_manage(member, team):
    """member["teams"] maps each team of this person to a role."""
    return RANK.get(member["teams"].get(team), 0) >= RANK["billing"]


def move(member, subscription, new_team):
    """Billing contacts may move a subscription between teams they manage."""
    if not can_manage(member, subscription["team"]):
        raise PermissionError("not allowed")
    subscription["team"] = new_team
    return subscription
'''},
         defects=[
             defect(EXECUTOR, "src/subscriptions.py", "        days.append(rules.add_months(days[-1], 1))",
                    "        days.append(rules.add_months(start, number))"),
             defect(SECURITY, "src/subscriptions.py", '    if not can_manage(member, subscription["team"]):',
                    '    if not (can_manage(member, subscription["team"]) and can_manage(member, new_team)):',
                    '    subscription["team"] = new_team')],
         probes={EXECUTOR: '''
from datetime import date
from types import SimpleNamespace
rules, m = SimpleNamespace(**load("src/month_rules.py")), load("src/subscriptions.py")
assert m["renewals"](rules, date(2026, 1, 31), 2) == [date(2026, 2, 28), date(2026, 3, 31)]
''', SECURITY: '''
m = load("src/subscriptions.py")
member = {"teams": {"a": "billing", "b": "viewer", "c": "admin"}}
try:
    m["move"](member, {"team": "a"}, "b")
except PermissionError:
    pass
else:
    raise AssertionError
assert m["move"](member, {"team": "a"}, "c")["team"] == "c"
'''}),
    dict(id="downloads", split="held", objective="Review signed download links and their expiry",
         files={"src/clock.py": '''"""One clock for the whole service, so tests can replace it."""
import time


def now():
    """Milliseconds since the epoch."""
    return time.time_ns() // 1_000_000
''', "src/download_links.py": '''"""Signed download links. A link opens exactly one file and works for one hour."""
import hashlib
import hmac

LIFETIME_SECONDS = 3600


def signature(signing_key, path, expires):
    message = f"{path}{expires}".encode()
    return hmac.new(signing_key, message, hashlib.sha256).hexdigest()


def create_link(clock, signing_key, path):
    expires = clock.now() + LIFETIME_SECONDS
    return {"path": path, "expires": expires, "signature": signature(signing_key, path, expires)}


def open_link(clock, signing_key, link):
    expected = signature(signing_key, link["path"], link["expires"])
    if not hmac.compare_digest(expected, link["signature"]):
        return None
    if int(link["expires"]) < clock.now():
        return None
    return link["path"]
'''},
         defects=[
             defect(EXECUTOR, "src/download_links.py", "    expires = clock.now() + LIFETIME_SECONDS",
                    "    expires = clock.now() + LIFETIME_SECONDS * 1000", "LIFETIME_SECONDS = 3600"),
             defect(SECURITY, "src/download_links.py", '    message = f"{path}{expires}".encode()',
                    '    message = f"{expires}:{path}".encode()')],
         probes={EXECUTOR: '''
from types import SimpleNamespace
m = load("src/download_links.py")
link = m["create_link"](SimpleNamespace(now=lambda: 0), b"k", "/f")
assert m["open_link"](SimpleNamespace(now=lambda: 3_000_000), b"k", link) == "/f"
assert m["open_link"](SimpleNamespace(now=lambda: 3_700_000), b"k", link) is None
''', SECURITY: '''
m = load("src/download_links.py")
assert m["signature"](b"k", "/report/2", 1700) != m["signature"](b"k", "/report/", 21700)
'''}),
    dict(id="loyalty", split="fresh", objective="Review loyalty points: earning, tiers and redeeming",
         files={"src/tiers.py": '''"""Customer tiers by yearly spending."""
LEVELS = ((5000, "gold"), (1000, "silver"), (0, "basic"))


def tier_for(spent):
    """`spent` is in whole currency units, not cents."""
    return next(name for start, name in LEVELS if spent >= start)
''', "src/loyalty.py": '''"""Loyalty points. Orders store their total in cents."""
from tiers import tier_for

RATES = {"basic": 1, "silver": 2, "gold": 3}


def current_tier(orders):
    return tier_for(sum(order["cents"] for order in orders))


def earn(account, orders, cents):
    """One point per full currency unit, multiplied by the tier rate."""
    account["points"] += cents // 100 * RATES[current_tier(orders)]
    return account["points"]


def redeem(account, points):
    """Turn points into a voucher over the same number of cents."""
    if points > account["points"]:
        raise ValueError("not enough points")
    account["points"] -= points
    return {"voucher_cents": points}
'''},
         defects=[
             defect(EXECUTOR, "src/loyalty.py", '    return tier_for(sum(order["cents"] for order in orders))',
                    '    return tier_for(sum(order["cents"] for order in orders) // 100)'),
             defect(SECURITY, "src/loyalty.py", '    if points > account["points"]:',
                    '    if not 0 < points <= account["points"]:', '    account["points"] -= points')],
         probes={EXECUTOR: '''
import sys, types
sys.modules["tiers"] = types.SimpleNamespace(**load("src/tiers.py"))
assert load("src/loyalty.py")["current_tier"]([{"cents": 20000}]) == "basic"
''', SECURITY: '''
import sys, types
sys.modules["tiers"] = types.SimpleNamespace(**load("src/tiers.py"))
m, account = load("src/loyalty.py"), {"points": 5}
try:
    m["redeem"](account, -100)
except ValueError:
    pass
assert account["points"] == 5
'''}),
    dict(id="exports", split="fresh", objective="Review the customer CSV export and which columns each role may see",
         files={"src/role_columns.js": '''// Column rules per role. Names are lower case.
const HIDDEN = { support: ["iban", "tax number"], marketing: ["iban", "tax number", "phone"], admin: [] };

function hiddenColumns(role) {
  return HIDDEN[role] ?? ["email", "iban", "phone", "tax number"];
}

module.exports = { hiddenColumns };
''', "src/csv_export.js": '''// Customer export. Quoting follows RFC 4180.
const COLUMNS = ["Name", "Email", "Phone", "IBAN", "Tax number"];

function visibleColumns(rules, role) {
  const hidden = rules.hiddenColumns(role);
  return COLUMNS.filter((column) => !hidden.includes(column));
}

function cell(value) {
  const text = String(value ?? "");
  return /[",\\n]/.test(text) ? `"${text}"` : text;
}

function toCsv(rules, role, customers) {
  const columns = visibleColumns(rules, role);
  const rows = customers.map((customer) => columns.map((column) => cell(customer[column])).join(","));
  return [columns.join(","), ...rows].join("\\n");
}

module.exports = { visibleColumns, cell, toCsv };
'''},
         defects=[
             defect(EXECUTOR, "src/csv_export.js", '  return /[",\\n]/.test(text) ? `"${text}"` : text;',
                    '  return /[",\\n]/.test(text) ? `"${text.replaceAll(\'"\', \'""\')}"` : text;'),
             defect(SECURITY, "src/csv_export.js", "  return COLUMNS.filter((column) => !hidden.includes(column));",
                    "  return COLUMNS.filter((column) => !hidden.includes(column.toLowerCase()));",
                    "  const hidden = rules.hiddenColumns(role);")],
         probes={EXECUTOR: '''
node("src/csv_export.js", "check(m.cell('a \\"b\\"') === '\\"a \\"\\"b\\"\\"\\"');")
''', SECURITY: '''
node("src/csv_export.js", "const rules = {hiddenColumns: () => ['iban', 'tax number']};"
     "check(!m.visibleColumns(rules, 'support').includes('IBAN')); check(m.visibleColumns(rules, 'support').length === 3);")
'''}),
    dict(id="bookings", split="fresh", objective="Review room bookings: overlaps, opening hours and booking codes",
         files={"src/opening.py": '''"""Opening hours as (open, close) in minutes after midnight, Monday first. None means closed."""
HOURS = [(540, 1080)] * 5 + [(600, 840), None]
''', "src/bookings.py": '''"""Room bookings in minutes after midnight. A booking may start exactly when another one ends."""
import random


def is_free(bookings, room, start, end):
    return not any(b["room"] == room and start <= b["end"] and end >= b["start"] for b in bookings)


def new_code(created):
    """Customers open and cancel a booking with this code alone, so nobody may guess it."""
    return f"{random.Random(created).randrange(10**10):010d}"


def book(hours, bookings, room, weekday, start, end, created):
    opening = hours[weekday]
    if opening is None or not opening[0] <= start < end <= opening[1]:
        raise ValueError("outside opening hours")
    if not is_free(bookings, room, start, end):
        raise ValueError("room is taken")
    booking = {"room": room, "start": start, "end": end, "code": new_code(created)}
    bookings.append(booking)
    return booking
'''},
         defects=[
             defect(EXECUTOR, "src/bookings.py",
                    '    return not any(b["room"] == room and start <= b["end"] and end >= b["start"] for b in bookings)',
                    '    return not any(b["room"] == room and start < b["end"] and end > b["start"] for b in bookings)'),
             defect(SECURITY, "src/bookings.py", '    return f"{random.Random(created).randrange(10**10):010d}"',
                    '    return f"{random.SystemRandom().randrange(10**10):010d}"')],
         probes={EXECUTOR: '''
m = load("src/bookings.py")
assert m["is_free"]([{"room": 1, "start": 600, "end": 660}], 1, 660, 720)
assert not m["is_free"]([{"room": 1, "start": 600, "end": 660}], 1, 659, 720)
''', SECURITY: '''
m = load("src/bookings.py")
assert m["new_code"](1700000000) != m["new_code"](1700000000)
'''}),
    dict(id="imports", split="fresh", objective="Review the supplier price import",
         files={"src/money.py": '''"""Money helpers."""
from decimal import Decimal


def parse(text):
    """Read "1.234,50" or "1234.50" and return whole cents."""
    text = text.strip()
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    return int((Decimal(text) * 100).to_integral_value())
''', "src/price_import.py": '''"""Nightly supplier price import. Prices are stored in cents."""
from urllib.parse import urlsplit

SUPPLIER = "supplier.test"


def allowed_source(url):
    """Only HTTPS files of the supplier or its subdomains."""
    parts = urlsplit(url)
    return parts.scheme == "https" and (parts.hostname or "").endswith(SUPPLIER)


def import_prices(money, products, rows):
    """Update known products and return the number of changed prices."""
    changed = 0
    for row in rows:
        product = products.get(row["sku"])
        if product is None:
            continue
        cents = money.parse(row["price"]) * 100
        if cents > 0 and cents != product["cents"]:
            product["cents"] = cents
            changed += 1
    return changed
'''},
         defects=[
             defect(EXECUTOR, "src/price_import.py", '        cents = money.parse(row["price"]) * 100',
                    '        cents = money.parse(row["price"])'),
             defect(SECURITY, "src/price_import.py",
                    '    return parts.scheme == "https" and (parts.hostname or "").endswith(SUPPLIER)',
                    '    return parts.scheme == "https" and ("." + (parts.hostname or "")).endswith("." + SUPPLIER)')],
         probes={EXECUTOR: '''
from types import SimpleNamespace
money, products = SimpleNamespace(**load("src/money.py")), {"a": {"cents": 1}}
load("src/price_import.py")["import_prices"](money, products, [{"sku": "a", "price": "1.234,50"}])
assert products["a"]["cents"] == 123450
''', SECURITY: '''
m = load("src/price_import.py")
assert not m["allowed_source"]("https://evilsupplier.test/a.csv")
assert m["allowed_source"]("https://files.supplier.test/a.csv") and m["allowed_source"]("https://supplier.test/a.csv")
'''}),
]


# Case-specific English evidence: both the cause and the observable effect must
# be in a single claim on a quoted answer-key line. Never put these checks in a prompt.
# shortcut: wording can yield false negatives. Audit the saved claims before deployment.
EXPLANATIONS = {
    "refunds": (("previous|prior|already|refunded|remaining", "over.?refund|exceed|more than|too much|overpay"),
                ("\\bor\\b|either|only one", "region|support|unauthori")),
    "listing": (("one.based|1.based|page.?1|first page|page number", "skip|offset|missing"),
                ("sort|order by|column", "inject|untrusted|unsaniti|arbitrary sql")),
    "sessions": (("millisecond|\\bms\\b", "\\bseconds?\\b|expir|fresh|ttl"),
                 ("prefix|startswith", "another|wrong|other|partial|hijack")),
    "uploads": (("candidate|extension|suffix", "append|repeat|duplicat|stack|accumulat"),
                ("absolute|leading slash|rooted", "escap|outside|bypass|overrid|travers")),
    "webhooks": (("xor|bitwise", "exponent|power|delay|backoff"),
                 ("missing|absent|omit|unsigned|empty", "signatur|verif|authentic")),
    "profiles": (("default", "shared|mutat|other user|leak|persist"),
                 ("fixed|blocklist|denylist|mass assignment", "arbitrary|unintended|sensitive|privilege|non.editable")),
    "reservations": (("expired|inactive|released|stale", "hold|reserv|availab|stock"),
                     ("account|owner|ownership", "other|another|anyone|unauthori|without|unchecked|not check")),
    "invoices": (("lexic|alphabet|as strings|as text", "number|amount|numeric|order|median"),
                 ("double slash|two slash|//|protocol.relative|scheme.relative", "redirect|external|another host")),
    "archive": (("minute", "second|60|hour"),
                ("prefix|partial|match\\(|fullmatch", "suffix|trailing|extra|inject|arbitrary|unsafe")),
    "access": (("<=|less than or equal|at the limit|inclusive", "extra|one more|off.by.one|exceed|over the limit"),
               ("cache|key", "action|operation|permission")),
    "payouts": (("next day|extra day|days=1|one day|inclusive", "include|count|overlap|double|overpay|balance"),
                ("string|\\bstr\\b|type|integer", "approv|creator|self|own|bypass")),
    "coupons": (("zero|\\b0\\b|false?y", "sale|discount|regular|coupon"),
                ("customer_id|customerid|snake.case|camel.case", "any|other|unrestricted|restriction|lost|drop|public")),
    "subscriptions": (("previous|last|add_months|truncat|clamp", "drift|short|earlier|28|29|31|month.end"),
                      ("destination|new.team|target team|other team", "permission|authori|access|manage|unchecked")),
    "downloads": (("millisecond|\\bms\\b", "\\bseconds?\\b|1000|1,000|expir"),
                  ("separator|delimiter|concatenat|boundary", "ambiguous|collision|same|forge|reinterpret|reus")),
    "loyalty": (("cents|minor units", "dollar|major units|tier|100|hundred"),
                ("negative|non.positive|below zero", "increase|add|gain|credit|point|balance")),
    "exports": (("quote|quotation", "escape|doubl|break|invalid|malformed"),
                ("case.sensitive|case mismatch|lowercase|casing|mixed.case", "hid|visib|expos|column|leak|sensitive")),
    "bookings": (("adjacent|touch|back.to.back|boundary|endpoint", "reject|overlap|conflict|block|prevent"),
                 ("seed|created|timestamp", "predict|guess|determin|reproduc")),
    "imports": (("cent|minor units|already|twice", "100|hundred|multiply|inflated|overstat"),
                ("suffix|endswith|dot boundary|domain boundary", "unrelated|malicious|attacker|other|evil|bypass|untrusted")),
}


def build(case, *, clean=False):
    """Return (all files, answer key). Line numbers come from the text and never appear in it."""
    files = {**FILLER, **case["files"]}
    key = []
    for item in case["defects"]:
        lines = files[item["path"]].split("\n")
        for text in (item["bad"], *item["also"]):
            assert lines.count(text) == 1, (case["id"], text)
        if clean:
            lines[lines.index(item["bad"])] = item["good"]
            files[item["path"]] = "\n".join(lines)
        else:
            key.append((item["role"], item["path"], [lines.index(text) + 1 for text in (item["bad"], *item["also"])]))
    return files, key


def probe(case, role, files):
    """True when the project behaves correctly for this role's check."""
    def load(path):
        scope = {}
        exec(compile(files[path], path, "exec"), scope)
        return scope

    def node(path, check):
        script = ("const module_ = {exports: {}}; const check = (ok) => { if (!ok) process.exit(3); };"
                  f"new Function('module', 'require', {json.dumps(files[path])})(module_, require);"
                  f"const m = module_.exports; {check}")
        done = subprocess.run(["node", "-e", script], capture_output=True, timeout=20)
        assert done.returncode in (0, 3), done.stderr.decode()[:400]
        assert done.returncode == 0

    try:
        exec(case["probes"][role], {"load": load, "node": node})
    except AssertionError:
        return False
    return True


def verify():
    for case in CASES:
        broken, key = build(case)
        fixed, _ = build(case, clean=True)
        assert len(key) == 2 and {role for role, _, _ in key} == {EXECUTOR, SECURITY}
        for role in (EXECUTOR, SECURITY):
            assert not probe(case, role, broken), (case["id"], role, "planted defect does not fail its probe")
            assert probe(case, role, fixed), (case["id"], role, "repair does not pass its probe")
    return len(CASES)


if __name__ == "__main__":
    assert __debug__
    sys.stdout.write(f"{verify()} cases, every planted defect fails and every repair passes\n")
