# Tiny Whale: refurbishment, diagnostics and content automation playbook

2026-12-28. Tools: `research/tinywhale_refurb_ops/` (same PR). Prices are a dated snapshot.

## 0. Read first: what is true today

| Assumed | Found | Effect |
|---|---|---|
| GK420d is ready | Last recorded 2026-08-13 on `apep`, since decommissioned | **The printer needs a host** before any label prints |
| 4K photo station | BenQ ideaCam S1 Pro: 8 MP stills (3264x2448). Station `microscope` offline since 2026-11-16 | Use 8 MP; bring the station up or move the camera |
| Hugo site | tiny-whale.com is Astro on Cloudflare Pages; no Hugo project found on Lumen | Pipeline emits Hugo bundles as asked; going live needs a decision (section 3) |
| eBay API drafts | `ebay-token` mints an application token only | Drafts go through Seller Hub CSV upload |
| Any device | Surface hardware is outside this automation | Bench and intake refuse it |

**Tested:** the bench script ran read-only on Lumen (a Dell tower, nine drives), the receipt validated against the schema, and the RAM path passed with a 64 MiB test. The inventory, label, draft and content tools pass `test_tw.sh` on synthetic data; listing names and drive sizes were also checked against the real receipt. The label layout was checked in a software ZPL renderer and its barcode decoded.

**Not tested:** a live-USB boot, a real laptop (battery, panel, operator prompts, USB port loop), a physical label, a real eBay template upload, the camera station. The first laptop you bench is the acceptance test.

## 1. Bench: one boot, one receipt, under three minutes

### Boot media

Write a Debian live image to one stick with Balena Etcher (never `dd`). Keep a second, ordinary stick labelled `TWDATA` holding `tw_bench.py`; receipts are saved back onto it. A bench unit is untrusted hardware with unknown firmware, so it gets no SSH key, no fleet password and no connection to Lumen.

Two existing projects are worth knowing. eReuse's [workbench-script](https://github.com/eReuse/workbench-script) boots a device from USB or PXE, collects hardware details and sends them to DeviceHub. [Usody](https://github.com/usody) publishes a Debian-based live system for hardware data, component tests and secure erasure. Take the eReuse route if you later want a server and netboot for several machines at once. The script here exists because listing, label and content steps need one small, predictable JSON file.

### Run it

In the live session on the bench unit (the package install needs a network once; alternatively carry the `.deb` files on the data stick):

```bash
sudo apt-get update && sudo apt-get install -y smartmontools memtester dmidecode python3
sudo mkdir -p /mnt/tw && sudo mount /dev/disk/by-label/TWDATA /mnt/tw
sudo python3 /mnt/tw/tw_bench.py --interactive --out /mnt/tw/receipts
sudo umount /mnt/tw
```

Use a text console (Ctrl+Alt+F3) for the screen test so the colour fills cover the panel. Exit code 0 means clean, 2 means something needs attention.

### Time budget

| Stage | Time | Basis |
|---|---|---|
| Inventory and SMART | about 1 s | Measured on the nine-drive tower |
| RAM screen | 90 s window, runs in the background | Setting (`--mem-seconds`) |
| Screen, keys, ports, locks | 60 to 90 s | Estimate, not yet timed |

Boot time is extra and unmeasured. A 90-second memtester window is a screen, not a memory certification: a result of `no_errors_in_window` means exactly that. Send any unit with crashes or odd behaviour to an overnight Memtest86+ run.

### What the receipt holds

Full schema: `tw-receipt.schema.json`. Shape, trimmed:

```json
{"schema":"tw-receipt/1",
 "system":{"vendor":"LENOVO","product":"20L6...","version":"ThinkPad T480","serial":"..."},
 "cpu":{"model":"...i5-8350U...","threads":8},
 "memory":{"total_mib":15800,"modules":[{"size":"8 GB","type":"DDR4"}],"test":{"result":"pass"}},
 "storage":[{"model":"...","bytes":256060514304,"hdd":false,"percent_used":4,"tb_written":9.1,"verdict":"pass"}],
 "battery":[{"health_pct":82.4,"cycles":311}],
 "display":[{"connector":"eDP-1","internal":true,"native":"1920x1080","diag_in":14.0}],
 "checks":{"screen":"pass","usb_ports":["1-1","1-2"],"grade":"B"},
 "locks":{"bios_password":"clear","absolute":"clear","mdm_autopilot":"clear"},
 "verdict":{"status":"pass","problems":[]},"duration_s":150}
```

Verdict thresholds are Tiny Whale policy, so change them if they prove wrong. A drive fails on a SMART failure, NVMe critical warning, media errors, or pending or uncorrectable sectors. It warns at 80% NVMe wear or any reallocated sector. A battery under 70% of design capacity is flagged. eMMC storage usually reports no SMART data and will show `unknown`.

### Locks decide whether a unit is sellable

Record all three from firmware setup and first-run setup. A BIOS password, an active Absolute (formerly Computrace) agent or a company enrolment can survive a wipe. For Windows Autopilot, a [reset followed by setup on a network](https://venture-lab.org/2026/used-laptop-mdm-lock-check-resellers/) is the practical test, and only the former owner can release the device. Go back to the seller; do not attempt a bypass. Anything not `clear` cannot be listed by these tools.

### Sanitization

[NIST SP 800-88 Rev. 2](https://csrc.nist.gov/pubs/sp/800/88/r2/final) (September 2025) is the current reference, with technique detail delegated to standards such as IEEE 2883. For resale, aim for Purge (NVMe or ATA sanitize, via Usody or an equivalent tool); destroy any drive that fails. This document deliberately has no copy-paste wipe command. After wiping, record it, and the listing step will not proceed without that record.

## 2. Bench to listing

Order of work: bench, intake, wipe, photograph, label, draft, upload, review, publish.

### One-time setup

```bash
ssh lumen@100.117.66.102 'mkdir -p /home/lumen/tinywhale/inbox && chmod 700 /home/lumen/tinywhale'
```

`/home/lumen/tinywhale/` holds the SQLite database, photos and serial numbers. It stays out of git. It is **not** covered by any backup until you add it to a restic set; `tw.py backup` makes a local copy only.

### Intake and wipe record

From the root of the data stick on your computer, copy the receipts over:

```bash
scp -p receipts/*.json lumen@100.117.66.102:/home/lumen/tinywhale/inbox/
```

Take in the newest receipt. You supply `--kind`, `--cost` and `--source`; the command prints the unit ID.

```bash
ssh lumen@100.117.66.102 'cd /home/lumen/foreman/research/tinywhale_refurb_ops && python3 tw.py intake "$(ls -t /home/lumen/tinywhale/inbox/*.json | head -1)" --kind laptop --cost 60 --source lot-2026-12'
```

In the commands below, `U=` is the one value you change.

```bash
ssh lumen@100.117.66.102 'U=TW-2612-0001; cd /home/lumen/foreman/research/tinywhale_refurb_ops && python3 tw.py wiped $U --method purge --technique "NVMe sanitize, block erase" --tool Usody'
```

### Photos

Shoot at least four: front with screen on, back, each side's ports, and every defect close up. Keep serial stickers out of frame. On the station, the existing `~/lab/scripts/burst.sh 6 TW-2612-0001` puts captures in `~/lab/captures/`. For any other V4L2 camera, list its modes first with `v4l2-ctl -d /dev/video0 --list-formats-ext` and capture at an advertised size.

Import matches any JPEG with the unit ID in its name and strips EXIF, XMP and comment blocks. It assumes Lumen can SSH to the station, which I could not check while it was offline.

```bash
ssh lumen@100.117.66.102 'U=TW-2612-0001; scp "microscope@100.127.49.102:lab/captures/*$U*" /home/lumen/tinywhale/inbox/ && cd /home/lumen/foreman/research/tinywhale_refurb_ops && python3 tw.py photos $U --src /home/lumen/tinywhale/inbox'
```

### Labels on the GK420d

The GK420d is a 203 dpi printer with about 4.09 inches of print width that understands ZPL II and EPL2. It is discontinued, so treat it as use-until-it-fails. The layout assumes 2 x 1 inch stock; check your roll. Plugging the printer into Lumen is the simplest host:

```bash
ssh lumen@100.117.66.102 'lsusb | grep -i 0a5f; ls -l /dev/usb/lp0'
ssh lumen@100.117.66.102 'U=TW-2612-0001; cd /home/lumen/foreman/research/tinywhale_refurb_ops && python3 tw.py label $U | sudo tee /dev/usb/lp0 >/dev/null'
```

If `/dev/usb/lp0` is missing, CUPS may own the device; find the queue with `lpstat -p` and use `lp -d` with `-o raw`. If the label prints as text or nothing happens, confirm the printer is in ZPL mode. The label shows model, CPU, RAM, storage, grade, battery, date and a Code 128 of the unit ID. No serial number.

### Drafts

Why CSV: Inventory API offers [do not appear as Seller Hub drafts](https://community.ebay.com/forum/selling-api-57967/topic/drafts-not-showing-up-in-468440/) and listings made that way cannot be edited there. The drafts template does create editable drafts, and [images may be added afterwards](https://www.ebay.com/help/selling/selling-tools/seller-hub-reports?id=4096).

Your step, once: Seller Hub, Reports, Uploads, Get template, Listings, Create drafts. Save the file as `/home/lumen/tinywhale/ebay-drafts-template.csv`. The tool reuses that file's header row and stops if a column it needs is missing.

```bash
ssh lumen@100.117.66.102 'U=TW-2612-0001; cd /home/lumen/foreman/research/tinywhale_refurb_ops && python3 tw.py draft $U --price 189 --template /home/lumen/tinywhale/ebay-drafts-template.csv --out /home/lumen/tinywhale/drafts.csv'
scp lumen@100.117.66.102:/home/lumen/tinywhale/drafts.csv .
```

Upload the CSV in Seller Hub, add the photos from `/home/lumen/tinywhale/photos/`, review, publish. Each run appends to `drafts.csv`, so move it aside after uploading.

A draft is refused for: a lock not clear, no wipe record, too few photos, no receipt, or bench problems. `--as-is` lists a faulty unit and prints the faults in the description; it never overrides a lock or a missing wipe.

Category IDs come from eBay's Taxonomy API: laptops 177, tablets 171485, desktops and mini PCs 179, monitors 80053, firewalls 51168, RAM 170083, SSDs 175669. The default condition value is `USED`, taken from a [community report](https://community.ebay.com/t5/Seller-Tools/Seller-Hub-CSV-Uploads-templates-review-and-tips/td-p/33626111), so check it against your template's notes. Do not describe stock as "Seller Refurbished" or "Certified": eBay [retired Seller Refurbished in selected categories](https://www.ebay.com/sellercenter/news/2025-july/category-expansion), and refurbished grades require [program approval](https://www.ebay.com/sellercenter/ebay-for-business/ebay-refurbished-program).

### Keeping a 3-business-day handling time

eBay measures handling from payment to the carrier's acceptance scan, in business days. Set three days in the shipping policy, and aim to ship the next business day.

The way to hold it is to finish all slow work **before** listing. A listed unit is already tested, wiped, photographed and, ideally, weighed with its box chosen. After a sale you only print, pack and drop off.

```bash
ssh lumen@100.117.66.102 'U=TW-2612-0001; cd /home/lumen/foreman/research/tinywhale_refurb_ops && python3 tw.py sold $U --paid 2026-12-30T14:00'
ssh lumen@100.117.66.102 'cd /home/lumen/foreman/research/tinywhale_refurb_ops && python3 tw.py due'
```

Enter Pacific time for `--paid`, then record the scan with `tw.py shipped TW-2612-0001 --tracking` and the number. This week matters: a payment on Wednesday 12-30 is due Tuesday 01-05. The holiday list in `tw.py` is editable; leaving a holiday out only makes a deadline earlier. Sales are entered by hand because pulling orders needs a user token. eBay's export-seller guidance puts the Top Rated late-shipment ceiling at 3%; see the [seller standards page](https://www.ebay.com/help/selling/selling-seller-performance/seller-performance-standards?id=4347) for your account.

Optional reminder, for you to add with `crontab -e` on Lumen (15:15 UTC, weekday mornings Pacific):

```bash
15 15 * * 1-5 o=$(cd /home/lumen/foreman/research/tinywhale_refurb_ops && /usr/bin/python3 tw.py due); [ -n "$o" ] && /home/lumen/bin/ntfy-send -t lumen-fleet -T "Tiny Whale ship queue" "$o"
```

Used devices with lithium batteries should go by ground service with restricted-device markings ([carrier guide](https://swappa.com/blog/shipping-devices-with-lithium-batteries/)). `tw.py shipmark` prints a label with that wording; confirm size and placement against USPS Publication 52 before relying on it.

## 3. Repair notes to walkthroughs

### What makes a page worth publishing

Google's [people-first guidance](https://developers.google.com/search/docs/fundamentals/creating-helpful-content) asks for visible first-hand experience. E-E-A-T is not a single ranking factor, and trust is the part it weighs most. For Tiny Whale that means: publish only a repair with a real finding; use your own photos and measured numbers; say what did not work. Skip routine clean-and-wipe jobs. Mass-produced text with no human review is the thing to avoid.

### Notes template

```markdown
---
unit: TW-2612-0001
title: "ThinkPad T480 that would not charge"
slug: t480-would-not-charge
---
## Symptom
## Diagnosis
## Fix
## Result
## What I would check first next time
## Private
```

Only the first five headings are ever copied. Buyer details, costs and anything else go under `Private` or any other heading and stay behind. Write in plain language.

### Build

Add the names that must never appear (node names, vendors, people) once:

```bash
ssh lumen@100.117.66.102 'printf "%s\n" lumen horus thoth thor maat anubis seshat wadjet nephthys apep > /home/lumen/tinywhale/deny.txt'
```

Then build, from a notes file you saved as `/home/lumen/tinywhale/notes.md`:

```bash
ssh lumen@100.117.66.102 'cd /home/lumen/foreman/research/tinywhale_refurb_ops && python3 tw_post.py /home/lumen/tinywhale/notes.md --site /home/lumen/tinywhale/site --photos-checked'
```

The result is `content/walkthroughs/SLUG/index.md` with its photos, a bench-numbers table and `draft: true`. The gate refuses the whole page, writing nothing, on: IP or MAC addresses, email, phone, street address, order or tracking numbers, file paths, dollar amounts, long hashes, denied terms, any serial in the database, thin sections, or fewer than two photos.

A text gate cannot see inside a photo or recognise an unlisted name. `--photos-checked` is your statement that you looked for stickers, shipping labels, addresses and screens. Read the page once before flipping `draft`.

### Getting it live

The bundle is Hugo-shaped. The live site is Astro and already has leak checks (`tools/validate-projects.mjs`, `tools/check-dist.py`). **Recommendation:** stay on Astro and add a `walkthroughs` content collection that accepts this front matter; do not run a second generator. That collection is not built.

Workers KV is not needed here, and I saw no KV binding in the site repo. If you add it, store public-safe status only, never inventory or serials. The free tier allows [1,000 writes a day and one per second per key](https://developers.cloudflare.com/kv/platform/limits), and [changes can take 60 seconds or more](https://developers.cloudflare.com/workers/kv/) to appear elsewhere.

## 4. Unit economics triage

### Inputs

eBay's [standard fee](https://www.ebay.com/sellercenter/selling/start-selling-on-ebay/seller-fees) in most categories is 13.6% plus $0.30 or $0.40 per order, charged on a total that includes shipping and sales tax. Some store subscriptions lower it for computer categories.

Live asking prices, 2026-12-28, fixed price, 50 results each. Asking is not sold.

| Item (used) | 25th percentile | Median |
|---|---|---|
| 8 GB DDR4-3200 SODIMM | $28 | $31 |
| 16 GB DDR4-3200 SODIMM | $51 | $60 |
| 256 GB NVMe 2280 | $30 | $39 |
| 512 GB NVMe 2280 | $54 | $58 |
| FortiGate 60E | $41 | $50 |
| Meraki MX64 | $25 | $37 |
| Sophos XG 115 rev 3 (12 mixed results, noisy) | $80 | $138 |

One tracker shows 16 GB SODIMMs [selling around $59](https://pcprice.watch/search/DDR4_16GB_SODIMM), while instant [buyback offers](https://goroostr.com/sell/ram) are $22 to $23. Memory prices have been [moving](https://buysellram.com/blog/ram-and-ssd-prices-2026-outlook-2027/), so refresh comps weekly:

```bash
ssh lumen@100.117.66.102 '/home/lumen/bin/ebay-search "16GB DDR4 3200 SODIMM used" --limit 50'
```

### Matrix

| Situation | Action |
|---|---|
| Any lock, account claim or unclear ownership | Do not list. Resolve with the seller or return |
| Boots, drives pass, sold comps clear cost, labor and $10 | Refurbish and sell whole |
| Dead board or broken panel, RAM and SSD healthy and removable | Harvest; sell the shell for parts |
| Drive fails | Destroy the drive; never sell it |
| $30 to $40 firewall | Do not buy at that price |
| Margin under $10 and already owned, claim-free | Lot it, unless you have idle bench time |

### Worked cases

Assumptions, all yours to change: labor $20 an hour, 8% buyer tax, 5% returns reserve, shipping and packing as in the command. The laptop, shell and lot prices are placeholders, not comps.

| Case | Cash after fees and shipping | After cost and labor | Decision |
|---|---|---|---|
| Firewall, $35 cost, sold at $41 + $10 shipping | $29.56 | -$15.44 | Do not buy |
| Laptop 16/256, $60 cost, whole at $150 | $113.86 | $28.86 | Sell whole |
| Same laptop harvested | $65.99 | -$5.67 | Worse |
| Dead board 8/256, $25 cost, harvested | $44.24 | $7.57 | Below $10: pay about $22 at most |

```bash
ssh lumen@100.117.66.102 'cd /home/lumen/foreman/research/tinywhale_refurb_ops && python3 tw_triage.py --cost 60 --option whole=75:150/15/15/4 --option harvest=35:51/0/5/1:30/0/5/1:25/20/20/3'
```

Each option is `name=minutes:price/shipping-charged/shipping-cost/packing`, with one group per separate sale.

### The $30 to $40 firewall question

At a $35 cost, even the median asking price of $50 leaves $1.79 of cash before labor. With 30 minutes of work the break-even item price is $60.50 plus $10 shipping. Claims make it worse. Per Meraki documentation ("Cisco Meraki Devices Purchased Second Hand"), a unit claimed to another organisation cannot be added by the buyer, support will not release it, and licences do not transfer. Fortinet community guidance is that a FortiGate registration must be released by the previous owner. Consider only x86 appliances that you have confirmed can run open firewall software on that exact revision, with sold comps above break-even. If you already own claim-free units and have the time, single sales beat a $15-per-unit lot ($19.56 against $6.48 after labor).

Record harvested parts against their parent, then draft them like any unit:

```bash
ssh lumen@100.117.66.102 'cd /home/lumen/foreman/research/tinywhale_refurb_ops && python3 tw.py part --kind ram --descr "16GB DDR4-3200 SODIMM" --parent TW-2612-0001'
```

## 5. Rollout, in order

1. Give the GK420d a host and print one label.
2. Bench one laptop end to end and time it. Fix what breaks.
3. Download the drafts template and upload one draft.
4. Bring the camera station online, or move the camera to Lumen.
5. Add `/home/lumen/tinywhale` to a restic set.
6. Decide the Astro collection.
7. Only if manual order entry hurts: grant an eBay user token once, which enables order pulls.

## Other sources

Listed inline where used. Also: [drafts template columns](https://community.ebay.com/t5/Selling/eBay-Reports-Bulk-Upload-File-Exchange-Template-Changing-Action/td-p/33910243), [eBay handling and delivery dates](https://www.ebay.com/help/selling/shipping-items/delivery-date-options-sellers?id=4086).
