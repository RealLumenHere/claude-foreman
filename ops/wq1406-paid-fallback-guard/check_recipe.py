#!/usr/bin/env python3
"""wq#5347: read-only check of the wq#1588 D2 boundary (no local/free -> paid edge) in a recipe
and a LiteLLM config. Run by audit_fallback_chains.py and wq1617 merge_litellm_fragment.py.
usage: check_recipe.py RECIPE.yaml LITELLM_CONFIG.yaml   exit 0 clean, 1 violations"""
import ipaddress
import sys
from urllib.parse import urlparse

import yaml

TERMINAL = ("local", "free")
KINDS = ("fallbacks", "context_window_fallbacks", "content_policy_fallbacks")
TAILNET = ipaddress.ip_network("100.64.0.0/10")


def cost_class(entry):
    """local | free | paid from the entry itself. Anything unproven is paid."""
    p, info = entry.get("litellm_params") or {}, entry.get("model_info") or {}
    host = urlparse(p.get("api_base") or "").hostname or ""
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip in TAILNET:
            return "local"
    except ValueError:
        if host == "localhost":
            return "local"
    cost = [p.get(k, info.get(k)) for k in ("input_cost_per_token", "output_cost_per_token")]
    return "free" if all(c is not None and float(c) == 0 for c in cost) else "paid"


def check(recipe, cfg):
    bad, classes = [], recipe["cost_classes"]
    for name in TERMINAL:
        c = classes[name]
        if c.get("terminal") is not True or c["may_fall_to"] != [name] or c["on_exhausted"] != "block":
            bad.append(f"recipe: cost class {name} is not terminal")
    for name, steps in recipe["ladders"].items():
        got = {recipe["levels"][s]["cost_class"] for s in steps}
        if got & set(TERMINAL) and len(got) > 1:
            bad.append(f"recipe: ladder {name} crosses the boundary: {sorted(got)}")

    groups = {}
    for e in cfg["model_list"]:
        groups.setdefault(e["model_name"], set()).add(cost_class(e))
    rs, ls = cfg.get("router_settings") or {}, cfg.get("litellm_settings") or {}
    alias = {k: v if isinstance(v, str) else v["model"]
             for k, v in (rs.get("model_group_alias") or {}).items()}

    def cls(name):                       # a mixed or unknown group counts as its worst member
        got = groups.get(alias.get(name, name), {"paid"})
        return next(c for c in ("paid", "free", "local") if c in got)

    for level, names in recipe["slots"].items():
        for n in names:
            if cls(n) != recipe["levels"][level]["cost_class"]:
                bad.append(f"recipe: slot {level}/{n} is {cls(n)} in the gateway")
    for where, s in (("router_settings", rs), ("litellm_settings", ls)):
        for kind in KINDS:
            for row in s.get(kind) or []:
                for src, targets in row.items():
                    members = groups.get(alias.get(src, src), {"paid"})
                    for prev in members & set(TERMINAL):
                        bad += [f"gateway: {where}.{kind}: {src} ({prev}) -> {t} ({cls(t)})"
                                for t in targets if cls(t) not in classes[prev]["may_fall_to"]]
        if s.get("default_fallbacks"):
            for g, got in groups.items():
                for prev in got & set(TERMINAL):
                    bad += [f"gateway: {where}.default_fallbacks: {g} ({prev}) -> {t} ({cls(t)})"
                            for t in s["default_fallbacks"] if cls(t) not in classes[prev]["may_fall_to"]]
    return bad


if __name__ == "__main__":
    recipe, cfg = (yaml.safe_load(open(p)) for p in sys.argv[1:3])
    out = check(recipe, cfg)
    print("\n".join(out) or "clean: no local/free rung falls to another cost class")
    sys.exit(1 if out else 0)
