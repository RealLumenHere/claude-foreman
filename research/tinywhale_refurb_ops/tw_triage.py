#!/usr/bin/env python3
"""Tiny Whale triage: whole vs harvest vs lot. Feed it SOLD comps, not asking prices.
--option NAME=MINUTES:PRICE/SHIP_CHARGED/SHIP_COST/PACKING[:next sale...]"""
import argparse

FEE_RATE = 0.136  # eBay US most categories; per order $0.30 (<= $10) or $0.40


def net(price, ship_in, ship_out, pack, tax, reserve):
    total = (price + ship_in) * (1 + tax)  # fee base includes shipping and sales tax
    fee = total * FEE_RATE + (0.30 if total <= 10 else 0.40)
    return price + ship_in - fee - ship_out - pack - price * reserve


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cost", type=float, required=True, help="what the unit cost you")
    ap.add_argument("--option", action="append", required=True)
    ap.add_argument("--rate", type=float, default=20.0, help="your labor, $/hour")
    ap.add_argument("--tax", type=float, default=0.08, help="assumed buyer sales tax")
    ap.add_argument("--reserve", type=float, default=0.05, help="assumed returns reserve")
    ap.add_argument("--min-profit", type=float, default=10.0)
    a = ap.parse_args()
    results = []
    for spec in a.option:
        name, rest = spec.split("=", 1)
        fields = rest.split(":")
        minutes = float(fields[0])
        cash = sum(net(*map(float, s.split("/")), a.tax, a.reserve) for s in fields[1:])
        profit = cash - a.cost - minutes / 60 * a.rate
        results.append((profit, name, cash, minutes))
        print(f"{name:10s} net ${cash:8.2f}   after cost+labor ${profit:8.2f}   {minutes:.0f} min")
    profit, name, *_ = max(results)
    verdict = name if profit >= a.min_profit else f"DO NOT BUY (already own it: {name})"
    print("=> " + verdict)


if __name__ == "__main__":
    main()
