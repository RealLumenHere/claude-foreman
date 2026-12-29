#!/usr/bin/env python3
"""Tiny Whale bench: read-only hardware receipt (JSON). Stdlib only; run as root.
Never writes to a disk under test. Surface hardware is refused (out of scope)."""
import argparse, datetime, glob, json, os, re, shutil, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor


def read(p):
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read().strip() or None
    except OSError:
        return None


def num(p):
    v = read(p)
    return int(v) if v and v.isdigit() else None


def run(cmd, timeout=30):
    if not shutil.which(cmd[0]):
        return ""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except subprocess.TimeoutExpired:
        return ""


def jrun(cmd):
    try:
        return json.loads(run(cmd) or "{}")
    except ValueError:
        return {}


def system():
    d = "/sys/class/dmi/id/"
    return {"vendor": read(d + "sys_vendor"), "product": read(d + "product_name"),
            "version": read(d + "product_version"), "serial": read(d + "product_serial"),
            "bios": read(d + "bios_version")}


def cpu():
    m = re.search(r"model name\s*:\s*(.+)", read("/proc/cpuinfo") or "")
    return {"model": m.group(1).strip() if m else None, "threads": os.cpu_count()}


def meminfo(key):
    m = re.search(key + r":\s*(\d+) kB", read("/proc/meminfo") or "")
    return int(m.group(1)) // 1024 if m else 0


def memory():
    mods = []
    for blk in run(["dmidecode", "-t", "17"]).split("\n\n"):
        f = dict(re.findall(r"^\t([A-Za-z ]+): (.+)$", blk, re.M))
        if "Size" in f and f["Size"][0].isdigit():
            mods.append({k: f.get(v) for k, v in (("size", "Size"), ("type", "Type"),
                         ("speed", "Speed"), ("form", "Form Factor"), ("part", "Part Number"))})
    return {"total_mib": meminfo("MemTotal"), "modules": mods}


def memtest(mib, seconds):
    out = {"mib": mib, "window_s": seconds}
    if not shutil.which("memtester"):
        return dict(out, result="not_run", note="memtester not installed")
    try:
        r = subprocess.run(["memtester", f"{mib}M", "1"], capture_output=True, timeout=seconds)
        text, rc = r.stdout + r.stderr, r.returncode
    except subprocess.TimeoutExpired as e:
        text, rc = (e.stdout or b"") + (e.stderr or b""), None
    if b"FAILURE" in text or (rc or 0) & 0x06:
        return dict(out, result="fail")
    if rc is None:
        return dict(out, result="no_errors_in_window")
    return dict(out, result="pass" if rc == 0 else "not_run")


def drive_verdict(s):
    if s["passed"] is False or any((s.get(k) or 0) > 0 for k in
                                   ("critical_warning", "media_errors", "pending", "uncorrectable")):
        return "fail"
    if (s.get("percent_used") or 0) >= 80 or (s.get("reallocated") or 0) > 0:
        return "warn"
    return "pass" if s["passed"] else "unknown"


def storage():
    out = []
    cols = "NAME,TYPE,SIZE,MODEL,SERIAL,TRAN,RM,ROTA"
    for d in jrun(["lsblk", "-J", "-b", "-d", "-o", cols]).get("blockdevices", []):
        if d["type"] != "disk" or d.get("rm") or d.get("tran") == "usb" \
                or d["name"].startswith(("zram", "ram", "loop", "md", "nbd", "zd")):
            continue
        j = jrun(["smartctl", "-j", "-a", "/dev/" + d["name"]])
        nv = j.get("nvme_smart_health_information_log", {})
        at = {a["id"]: a["raw"]["value"] for a in j.get("ata_smart_attributes", {}).get("table", [])}
        duw = nv.get("data_units_written")
        s = {"dev": d["name"], "bus": d.get("tran"), "model": (d.get("model") or "").strip(),
             "serial": d.get("serial"), "bytes": int(d["size"]), "hdd": bool(d.get("rota")),
             "passed": j.get("smart_status", {}).get("passed"),
             "power_on_hours": j.get("power_on_time", {}).get("hours"),
             "temp_c": j.get("temperature", {}).get("current"),
             "percent_used": nv.get("percentage_used"),
             "tb_written": round(duw * 512000 / 1e12, 2) if duw is not None else None,
             "critical_warning": nv.get("critical_warning"), "media_errors": nv.get("media_errors"),
             "reallocated": at.get(5), "pending": at.get(197), "uncorrectable": at.get(198)}
        s["verdict"] = drive_verdict(s)
        out.append(s)
    return out


def battery():
    out = []
    for d in sorted(glob.glob("/sys/class/power_supply/*")):
        if read(d + "/type") != "Battery" or read(d + "/scope") == "Device":
            continue
        full = num(d + "/energy_full") or num(d + "/charge_full")
        design = num(d + "/energy_full_design") or num(d + "/charge_full_design")
        out.append({"name": os.path.basename(d), "model": read(d + "/model_name"),
                    "health_pct": round(100 * full / design, 1) if full and design else None,
                    "cycles": num(d + "/cycle_count") or None})
    return out


def edid(path):
    try:
        with open(path, "rb") as f:
            b = f.read()
    except OSError:
        return {}
    if len(b) < 128 or b[:8] != bytes([0, 255, 255, 255, 255, 255, 255, 0]):
        return {}
    v = (b[8] << 8) | b[9]
    d = {"mfg": "".join(chr(((v >> s) & 31) + 64) for s in (10, 5, 0)), "year": 1990 + b[17]}
    if b[21] and b[22]:
        d["diag_in"] = round((b[21] ** 2 + b[22] ** 2) ** 0.5 / 2.54, 1)
    if b[54] or b[55]:
        d["native"] = f"{b[56] | ((b[58] & 0xF0) << 4)}x{b[59] | ((b[61] & 0xF0) << 4)}"
    return d


def display():
    out = []
    for c in sorted(glob.glob("/sys/class/drm/card*-*")):
        if read(c + "/status") == "connected":
            name = os.path.basename(c).split("-", 1)[1]
            out.append(dict(connector=name, internal=name.startswith(("eDP", "LVDS", "DSI")),
                            **edid(c + "/edid")))
    return out


def io_presence():
    nics = [n for n in glob.glob("/sys/class/net/*") if os.path.exists(n + "/device")]
    wifi = sum(os.path.exists(n + "/phy80211") for n in nics)
    return {"ethernet": len(nics) - wifi, "wifi": wifi,
            "bluetooth": len(glob.glob("/sys/class/bluetooth/hci*")),
            "camera_nodes": len(glob.glob("/sys/class/video4linux/video*")),
            "typec_ports": len(glob.glob("/sys/class/typec/port[0-9]")),
            "audio": "[" in (read("/proc/asound/cards") or ""),
            "backlight": bool(glob.glob("/sys/class/backlight/*"))}


def usb_devices():
    return {n for n in os.listdir("/sys/bus/usb/devices") if re.match(r"\d+-[\d.]+$", n)}


def ask(prompt, choices):
    while True:
        a = input(f"{prompt} [{'/'.join(choices)}]: ").strip().lower()
        if a in choices:
            return a


def interactive():
    c = {}
    input("Screen test: use a text console (Ctrl+Alt+F3). Enter steps through colours.")
    for code in (47, 40, 41, 42, 44):
        sys.stdout.write(f"\x1b[{code}m\x1b[2J\x1b[H")
        sys.stdout.flush()
        input()
    sys.stdout.write("\x1b[0m\x1b[2J\x1b[H")
    for k in ("screen", "keyboard", "pointer", "speakers", "charging", "hinges_case"):
        c[k] = ask(k, ("pass", "fail", "na"))
    base, ports = usb_devices(), []
    while input("Move test stick to next USB port, wait 2s, Enter (q = done): ") != "q":
        new = sorted(usb_devices() - base)
        print("  detected:", new or "NOTHING")
        ports.append(new[0] if new else "dead")
    c["usb_ports"] = ports
    c["grade"] = ask("cosmetic grade", ("a", "b", "c", "parts")).upper()
    return c


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="receipts")
    ap.add_argument("--interactive", action="store_true")
    ap.add_argument("--mem-mib", type=int, default=512)
    ap.add_argument("--mem-seconds", type=int, default=90)
    a = ap.parse_args()
    if os.geteuid() != 0:
        sys.exit("run as root (serials, dmidecode, smartctl, memtester need it)")
    sysinfo = system()
    if "surface" in (sysinfo["product"] or "").lower():
        sys.exit("Surface hardware: out of scope for this tool. Nothing recorded.")
    t0 = time.monotonic()
    pool = ThreadPoolExecutor(1)
    mib = max(64, min(a.mem_mib, meminfo("MemAvailable") // 2))
    mt = pool.submit(memtest, mib, a.mem_seconds)   # runs while the operator works
    locks = dict.fromkeys(("bios_password", "absolute", "mdm_autopilot"), "unchecked")
    r = {"schema": "tw-receipt/1",
         "captured_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
         "system": sysinfo, "cpu": cpu(), "memory": memory(), "storage": storage(),
         "battery": battery(), "display": display(), "io": io_presence(),
         "checks": {}, "locks": locks}
    if a.interactive:
        r["checks"] = interactive()
        for k in locks:
            locks[k] = ask(f"{k} (check firmware setup / OS first-run)", ("clear", "locked", "unchecked"))
    r["memory"]["test"] = mt.result()
    problems = [f"drive {s['dev']} {s['verdict']}" for s in r["storage"] if s["verdict"] != "pass"]
    problems += [f"battery {b['health_pct']}%" for b in r["battery"]
                 if b["health_pct"] is not None and b["health_pct"] < 70]
    problems += [f"{k} failed" for k, v in r["checks"].items() if v == "fail"]
    problems += [f"{k} {v}" for k, v in locks.items() if v != "clear"]
    if r["memory"]["test"]["result"] in ("fail", "not_run"):
        problems.append("memory " + r["memory"]["test"]["result"])
    if "dead" in r["checks"].get("usb_ports", []):
        problems.append("dead usb port")
    r["verdict"] = {"status": "attention" if problems else "pass", "problems": problems}
    r["duration_s"] = round(time.monotonic() - t0, 1)
    os.makedirs(a.out, exist_ok=True)
    tag = re.sub(r"[^A-Za-z0-9]", "", sysinfo["serial"] or "noserial")[-8:]
    path = os.path.join(a.out, f"{datetime.datetime.now():%Y%m%d-%H%M%S}-{tag}.json")
    with open(path, "w") as f:
        json.dump(r, f, indent=2)
    print(f"{path}\n{r['verdict']['status']} in {r['duration_s']}s: {problems or 'no problems'}")
    sys.exit(2 if problems else 0)


if __name__ == "__main__":
    main()
