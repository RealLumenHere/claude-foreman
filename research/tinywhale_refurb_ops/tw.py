#!/usr/bin/env python3
"""Tiny Whale bench-to-listing: SQLite inventory, photos, ZPL, eBay draft CSV, handling clock.
Stdlib only. Data lives in $TW_HOME (default ~/tinywhale). Nothing is published by this tool."""
import argparse, csv, datetime as dt, html, json, os, re, sqlite3, sys, time
from pathlib import Path

os.environ["TZ"] = "America/Los_Angeles"  # ship-by dates and unit IDs follow Pacific time
time.tzset()

HOME = Path(os.environ.get("TW_HOME", Path.home() / "tinywhale"))
# Days that do not count toward handling. Fewer entries = earlier deadline = safe side.
HOLIDAYS = {"2027-01-01", "2027-01-18", "2027-02-15", "2027-05-31", "2027-07-05",
            "2027-09-06", "2027-10-11", "2027-11-11", "2027-11-25"}
# eBay US leaf categories, from the Taxonomy API 2026-12-28. Re-check yearly.
CATEGORY = {"laptop": "177", "tablet": "171485", "desktop": "179", "monitor": "80053",
            "network": "51168", "ram": "170083", "ssd": "175669"}
PARTS = ("ram", "ssd")
DDL = """
CREATE TABLE IF NOT EXISTS unit(id TEXT PRIMARY KEY, kind TEXT NOT NULL, serial TEXT,
  source TEXT, cost_cents INTEGER NOT NULL DEFAULT 0, parent TEXT REFERENCES unit(id),
  descr TEXT, receipt TEXT, wipe TEXT, status TEXT NOT NULL DEFAULT 'intake', created TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS unit_serial ON unit(serial, kind) WHERE serial IS NOT NULL;
CREATE TABLE IF NOT EXISTS sale(unit_id TEXT PRIMARY KEY REFERENCES unit(id), order_ref TEXT,
  paid TEXT NOT NULL, ship_by TEXT NOT NULL, shipped TEXT, tracking TEXT);
CREATE TABLE IF NOT EXISTS event(ts TEXT, unit_id TEXT REFERENCES unit(id), what TEXT);
"""


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def db():
    HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
    c = sqlite3.connect(HOME / "tw.db")
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.executescript(DDL)
    return c


def event(c, uid, what, status=None):
    c.execute("INSERT INTO event VALUES(?,?,?)", (now(), uid, what))
    if status:
        c.execute("UPDATE unit SET status=? WHERE id=?", (status, uid))


def get(c, uid):
    row = c.execute("SELECT * FROM unit WHERE id=?", (uid,)).fetchone()
    if not row:
        sys.exit(f"unknown unit {uid}")
    return row


def new_id(c):
    prefix = dt.date.today().strftime("TW-%y%m-")
    last = c.execute("SELECT max(id) FROM unit WHERE id LIKE ?", (prefix + "%",)).fetchone()[0]
    return f"{prefix}{int(last[-4:]) + 1 if last else 1:04d}"


def add(c, kind, **cols):
    uid = new_id(c)
    cols.update(id=uid, kind=kind, created=now())
    c.execute(f"INSERT INTO unit({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
              list(cols.values()))
    event(c, uid, "created")
    return uid


def specs(r):
    s, mem = r["system"], r["memory"]
    vendor = re.sub(r"[\s,]*(Inc\.?|Corporation|Corp\.?|Co\.,? Ltd\.?)\s*$", "",
                    s.get("vendor") or "", flags=re.I)
    lenovo = vendor.upper() == "LENOVO" and s.get("version")
    model = (s["version"] if lenovo else s.get("product")) or "unknown model"
    if not model.lower().startswith(vendor.lower()):
        model = f"{vendor} {model}"
    full = re.sub(r"\((?:R|TM)\)", "", r["cpu"]["model"] or "")
    m = re.search(r"(i[3579]-\w+|Ryzen \d(?: PRO)? \w+|Core Ultra \d \w+|E[357]-\d{4}\w*(?: v\d)?"
                  r"|Xeon (?:Gold|Silver|Bronze|Platinum) \d{4}\w*|Celeron \w+|Pentium(?: Silver| Gold)? \w+|N\d{2,4}\b)", full)
    gb = 0
    for mod in mem["modules"]:
        n, unit = mod["size"].split()[:2]
        gb += int(n) if unit == "GB" else int(n) // 1024
    # marketed sizes: a 240 or 500 GB drive must never be listed as 256 or 512
    sizes = (16, 32, 64, 120, 128, 240, 250, 256, 480, 500, 512, 960, 1000, 1920, 2000, 3840, 4000, 8000)
    disks = [(min(sizes, key=lambda x: abs(x - d["bytes"] / 1e9)), "HDD" if d.get("hdd") else "SSD")
             for d in r["storage"]]
    return {"model": model, "cpu": m.group(1) if m else full, "ram_gb": gb or round(mem["total_mib"] / 1024),
            "disks": disks,
            "battery": min((b["health_pct"] for b in r["battery"] if b["health_pct"]), default=None),
            "screen": next((d for d in r["display"] if d["internal"]), None)}


def size(gb):
    return f"{gb // 1000}TB" if gb >= 1000 else f"{gb}GB"


def drives(s):
    d = [f"{size(gb)} {kind}" for gb, kind in s["disks"]]
    return " + ".join(d) if len(d) <= 2 else f"{len(d)} drives"


def title(r):
    s = specs(r)
    parts = [s["model"], s["cpu"], f"{s['ram_gb']}GB RAM"]
    if s["disks"]:
        parts.append(drives(s))
    if s["screen"] and s["screen"].get("diag_in"):
        parts.append(f"{s['screen']['diag_in']}in")
    while len(" ".join(parts)) > 80 and len(parts) > 1:
        parts.pop()
    return " ".join(parts)[:80]


def description(u, r, problems):
    if not r:
        return f"<p>{html.escape(u['descr'] or '')}</p><p>Tiny Whale item {u['id']}.</p>"
    s = specs(r)
    li = [f"Processor: {r['cpu']['model']}", f"Memory: {s['ram_gb']} GB"]
    for d, (gb, kind) in zip(r["storage"], s["disks"]):
        wear = f", wear {d['percent_used']}%" if d["percent_used"] is not None else ""
        li.append(f"Storage: {size(gb)} {kind}, SMART {d['verdict']}{wear}")
    if s["battery"]:
        li.append(f"Battery: {s['battery']}% of design capacity at test time")
    if s["screen"] and s["screen"].get("native"):
        li.append(f"Display: {s['screen']['native']}")
    ok = sorted(k for k, v in r["checks"].items() if v == "pass")
    if ok:
        li.append("Checked and passed: " + ", ".join(ok).replace("_", " "))
    if u["wipe"]:
        li.append(f"Storage sanitized (NIST SP 800-88 {json.loads(u['wipe'])['method']})")
    out = "<ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in li) + "</ul>"
    if problems:
        out += "<p><b>Known issues:</b> " + html.escape("; ".join(problems)) + "</p>"
    return out + f"<p>Tiny Whale item {u['id']}. See photos for the exact unit.</p>"


def zpl_text(s, n):
    return re.sub(r"[\^~]", " ", str(s or ""))[:n]


def label(uid, lines, width=406, height=203):
    """2x1 in at 203 dpi: three text lines and a Code 128 of the unit ID."""
    body = "".join(f"^FO20,{y}^A0N,{h},{h}^FD{zpl_text(t, 36)}^FS"
                   for t, y, h in zip(lines, (10, 38, 63), (24, 20, 20)))
    return (f"^XA^CI28^PW{width}^LL{height}^LH0,0{body}"
            f"^BY2^FO36,92^BCN,72,Y,N,N^FD{zpl_text(uid, 12)}^FS^XZ\n")


def ship_mark(width=406, height=203):
    return (f"^XA^PW{width}^LL{height}^FO10,10^GB{width - 20},{height - 20},4^FS"
            f"^FO20,55^A0N,28,26^FB{width - 40},1,0,C^FDRestricted Electronic Device^FS"
            f"^FO20,115^A0N,28,24^FB{width - 40},1,0,C^FDSURFACE TRANSPORTATION ONLY^FS^XZ\n")


def strip_jpeg(data):
    """Drop EXIF/XMP/IPTC/comment segments without re-encoding."""
    if data[:2] != b"\xff\xd8":
        raise ValueError("not a JPEG")
    out, i = bytearray(data[:2]), 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if marker == 0xDA:
            end = data.find(b"\xff\xd9", i)
            return bytes(out + (data[i:end + 2] if end >= 0 else data[i:]))
        n = int.from_bytes(data[i + 2:i + 4], "big")
        if not (0xE1 <= marker <= 0xEF or marker == 0xFE):
            out += data[i:i + 2 + n]
        i += 2 + n
    raise ValueError("corrupt JPEG")


def ship_by(paid, handling=3):
    day, n = paid, 0
    while n < handling:
        day += dt.timedelta(days=1)
        if day.weekday() < 5 and day.isoformat() not in HOLIDAYS:
            n += 1
    return day


def photos_of(uid):
    return sorted((HOME / "photos" / uid).glob("*.jpg"))


def write_draft(template, out, values):
    """Reuse the header row of the template downloaded from Seller Hub; never invent one."""
    rows = list(csv.reader(open(template, newline="", encoding="utf-8-sig")))
    hi = next((i for i, r in enumerate(rows) if r and r[0].startswith("Action")), None)
    if hi is None:
        sys.exit("template has no Action header row")
    names = ["action" if h.startswith("Action") else h.strip().lower() for h in rows[hi]]
    missing = set(values) - set(names)
    if missing:
        sys.exit(f"template lacks columns {sorted(missing)}; download a fresh one")
    fresh = not Path(out).exists()
    with open(out, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if fresh:
            w.writerows(rows[:hi + 1])
        w.writerow([values.get(n, "") for n in names])


def cmd_draft(c, a):
    u = get(c, a.unit)
    r = json.loads(u["receipt"]) if u["receipt"] else None
    stop, problems = [], []
    if u["status"] in ("sold", "shipped", "harvested", "drafted"):
        stop.append(f"status is {u['status']}")
    if len(photos_of(a.unit)) < a.min_photos:
        stop.append(f"fewer than {a.min_photos} photos")
    if u["kind"] not in PARTS and u["kind"] != "monitor" and not r:
        stop.append("no bench receipt")
    if (u["kind"] == "ssd" or (r and r["storage"])) and not u["wipe"]:
        stop.append("storage not recorded as sanitized")
    if r:
        stop += [f"lock {k} is {v} (never listable)" for k, v in r["locks"].items() if v != "clear"]
        problems = [p for p in r["verdict"]["problems"] if p.split()[0] not in r["locks"]]
        if problems and not a.as_is:
            stop.append(f"bench problems {problems} (fix, or --as-is to disclose them)")
    if stop:
        sys.exit("REFUSED " + a.unit + ": " + "; ".join(stop))
    write_draft(a.template, a.out, {
        "action": "Draft", "custom label (sku)": a.unit, "category id": CATEGORY[u["kind"]],
        "title": (a.title or (title(r) if r else u["descr"]) or "")[:80], "price": f"{a.price:.2f}",
        "quantity": "1", "condition id": a.condition, "format": "FixedPrice",
        "description": description(u, r, problems)})
    event(c, a.unit, f"draft row written, price {a.price:.2f}", "drafted")
    print(f"{a.out}: row for {a.unit}. Upload in Seller Hub > Reports > Uploads, then add photos.")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def cmd(name, *args):
        p = sub.add_parser(name)
        for flag, kw in args:
            p.add_argument(flag, **kw)

    unit = ("unit", {})
    req = {"required": True}
    kinds = {"required": True, "choices": sorted(CATEGORY)}
    cmd("intake", ("receipt", {}), ("--kind", kinds), ("--cost", dict(type=float, **req)), ("--source", req))
    cmd("part", ("--kind", kinds), ("--descr", req), ("--serial", {}), ("--parent", {}),
        ("--cost", dict(type=float, default=0)))
    cmd("wiped", unit, ("--method", dict(choices=["clear", "purge", "destroy"], **req)),
        ("--technique", req), ("--tool", req))
    cmd("cert", unit)
    cmd("photos", unit, ("--src", req))
    cmd("label", unit)
    cmd("shipmark")
    cmd("draft", unit, ("--price", dict(type=float, **req)), ("--template", req), ("--out", req),
        ("--title", {}), ("--condition", {"default": "USED"}), ("--min-photos", dict(type=int, default=4)),
        ("--as-is", {"action": "store_true"}))
    cmd("sold", unit, ("--paid", req), ("--order", {}))
    cmd("shipped", unit, ("--tracking", req))
    cmd("due")
    cmd("backup")
    a = ap.parse_args()
    c = db()
    with c:
        if a.cmd == "intake":
            r = json.load(open(a.receipt))
            if r.get("schema") != "tw-receipt/1":
                sys.exit("not a tw-receipt/1 file")
            if "surface" in (r["system"]["product"] or "").lower():
                sys.exit("Surface hardware: out of scope. Not recorded.")
            serial = r["system"]["serial"]
            old = c.execute("SELECT id FROM unit WHERE serial=? AND kind=?", (serial, a.kind)).fetchone()
            if old:
                c.execute("UPDATE unit SET receipt=? WHERE id=?", (json.dumps(r), old["id"]))
                event(c, old["id"], "re-benched")
                print(old["id"])
            else:
                print(add(c, a.kind, serial=serial, source=a.source, receipt=json.dumps(r),
                          cost_cents=round(a.cost * 100)))
        elif a.cmd == "part":
            print(add(c, a.kind, descr=a.descr, serial=a.serial, parent=a.parent,
                      cost_cents=round(a.cost * 100)))
            if a.parent:
                event(c, a.parent, f"part pulled: {a.descr}", "harvested")
        elif a.cmd == "wiped":
            u = get(c, a.unit)
            if u["kind"] == "ssd" and not u["serial"]:
                sys.exit("record the SSD serial (part --serial) before certifying it")
            media = json.loads(u["receipt"])["storage"] if u["receipt"] else []
            cert = {"date": now(), "method": a.method, "technique": a.technique, "tool": a.tool,
                    "media": [{"model": d["model"], "serial": d["serial"]} for d in media]
                    or [{"model": u["descr"], "serial": u["serial"]}]}
            c.execute("UPDATE unit SET wipe=? WHERE id=?", (json.dumps(cert), a.unit))
            event(c, a.unit, f"sanitized ({a.method})", "wiped")
        elif a.cmd == "cert":
            print(get(c, a.unit)["wipe"] or "no sanitization recorded")
        elif a.cmd == "photos":
            get(c, a.unit)
            found = sorted(p for p in Path(a.src).rglob("*") if a.unit in p.name
                           and p.suffix.lower() in (".jpg", ".jpeg"))
            dest = HOME / "photos" / a.unit
            dest.mkdir(parents=True, exist_ok=True)
            for n, p in enumerate(found, 1):
                (dest / f"{a.unit}_{n:02d}.jpg").write_bytes(strip_jpeg(p.read_bytes()))
            event(c, a.unit, f"{len(found)} photos")
            print(f"{len(found)} photos -> {dest}")
        elif a.cmd == "label":
            u = get(c, a.unit)
            if u["receipt"]:
                r = json.loads(u["receipt"])
                s = specs(r)
                batt = f"  BAT {s['battery']:.0f}%" if s["battery"] else ""
                lines = (s["model"], f"{s['cpu']}  {s['ram_gb']}GB  "
                         f"{drives(s) or 'NO DRIVE'}",
                         f"{r['checks'].get('grade', '-')}{batt}  {r['captured_at'][:10]}")
            else:
                lines = (u["descr"], u["kind"].upper(), u["created"][:10])
            sys.stdout.write(label(a.unit, lines))
        elif a.cmd == "shipmark":
            sys.stdout.write(ship_mark())
        elif a.cmd == "draft":
            cmd_draft(c, a)
        elif a.cmd == "sold":
            get(c, a.unit)
            paid = dt.datetime.fromisoformat(a.paid).date()
            due = ship_by(paid)
            c.execute("INSERT INTO sale(unit_id,order_ref,paid,ship_by) VALUES(?,?,?,?)",
                      (a.unit, a.order, a.paid, due.isoformat()))
            event(c, a.unit, "sold", "sold")
            print(f"{a.unit} ship by {due:%a %Y-%m-%d}")
        elif a.cmd == "shipped":
            done = c.execute("UPDATE sale SET shipped=?, tracking=? WHERE unit_id=?",
                             (now(), a.tracking, a.unit)).rowcount
            if not done:
                sys.exit(f"no sale recorded for {a.unit}")
            event(c, a.unit, "shipped", "shipped")
        elif a.cmd == "due":
            today = dt.date.today().isoformat()
            for s in c.execute("SELECT * FROM sale WHERE shipped IS NULL ORDER BY ship_by"):
                flag = "OVERDUE" if s["ship_by"] < today else "TODAY" if s["ship_by"] == today else "open"
                print(f"{s['ship_by']}  {s['unit_id']}  {flag}")
        elif a.cmd == "backup":
            dest = HOME / "backup" / f"tw-{dt.datetime.now():%Y%m%d-%H%M%S}.db"
            dest.parent.mkdir(exist_ok=True)
            d = sqlite3.connect(dest)
            c.backup(d)
            d.close()
            print(dest)


if __name__ == "__main__":
    main()
