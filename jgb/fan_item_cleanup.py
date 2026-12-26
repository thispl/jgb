import json

import frappe

HVA = "HVAC Division - (HVA)"
FAN_PREFIX = "HVA-FAN-"


def _wrong_items():
    return frappe.db.sql(
        """select name, item_name, item_group from tabItem
        where (item_name like 'EAF-%%' or item_name like 'EX.F%%')
        and item_group != %s order by name""",
        HVA,
        as_dict=True,
    )


def _next_fan_code(state):
    while frappe.db.exists("Item", state["next"]) or state["next"] in state["used"]:
        state["n"] += 1
        state["next"] = f"{FAN_PREFIX}{state['n']:06d}"
    code = state["next"]
    state["used"].add(code)
    state["n"] += 1
    state["next"] = f"{FAN_PREFIX}{state['n']:06d}"
    return code


def build_plan():
    wrong = _wrong_items()
    names = list({i.item_name for i in wrong})
    hva_rows = (
        frappe.db.sql(
            "select name, item_name from tabItem where item_group=%s and item_name in %s",
            (HVA, tuple(names)),
            as_dict=True,
        )
        if names
        else []
    )
    hva_map = {}
    for r in hva_rows:
        hva_map.setdefault(r.item_name, []).append(r.name)

    last = frappe.db.sql(
        """select max(cast(substring_index(name,'-',-1) as unsigned))
        from tabItem where name like 'HVA-FAN-%%'"""
    )[0][0] or 0
    state = {"n": int(last) + 1, "next": "", "used": set()}
    state["next"] = f"{FAN_PREFIX}{state['n']:06d}"

    merges, renames, stray_renames = [], [], []

    for it in wrong:
        cands = hva_map.get(it.item_name, [])
        hvac_coded = sorted([c for c in cands if c.startswith("HVA-")])
        if hvac_coded:
            target = sorted(hvac_coded, key=lambda c: (0 if c.startswith(FAN_PREFIX) else 1, c))[0]
            merges.append({"old": it.name, "new": target, "item_name": it.item_name})
        elif cands:
            # duplicate exists in HVA group but itself has a wrong code -> fix it first, then merge
            stray = sorted(cands)[0]
            new = _next_fan_code(state)
            stray_renames.append({"old": stray, "new": new, "item_name": it.item_name})
            merges.append({"old": it.name, "new": new, "item_name": it.item_name})
        else:
            renames.append(
                {"old": it.name, "new": _next_fan_code(state), "item_name": it.item_name}
            )

    # wrong-prefixed fan codes already inside HVA group (not needed as targets)
    planned = {m["old"] for m in merges} | {r["old"] for r in renames} | {s["old"] for s in stray_renames}
    strays = frappe.db.sql(
        """select name, item_name from tabItem
        where item_group=%s and name not like 'HVA-%%'
        and (item_name like 'EAF-%%' or item_name like 'EX.F%%')""",
        HVA,
        as_dict=True,
    )
    for s in strays:
        if s.name not in planned:
            renames.append({"old": s.name, "new": _next_fan_code(state), "item_name": s.item_name})

    return {"stray_renames": stray_renames, "merges": merges, "renames": renames}


def plan():
    p = build_plan()
    out = {
        "merges": len(p["merges"]),
        "renames": len(p["renames"]),
        "stray_renames": len(p["stray_renames"]),
        "rows": p["stray_renames"] + p["merges"] + p["renames"],
    }
    frappe.logger().info(json.dumps(out))
    print(json.dumps(out))


def _bin_conflict(old, new):
    return frappe.db.sql(
        """select a.warehouse from tabBin a join tabBin b
        on a.warehouse=b.warehouse where a.item_code=%s and b.item_code=%s""",
        (old, new),
    )


def run(apply=0):
    p = build_plan()
    results = {"merged": [], "renamed": [], "skipped": [], "failed": []}

    # fix wrong-prefixed duplicate targets first so merges land on HVA-FAN codes
    for s in p["stray_renames"]:
        _do_rename(s["old"], s["new"], results)

    for m in p["merges"]:
        old, new = m["old"], m["new"]
        if not frappe.db.exists("Item", old):
            results["skipped"].append([old, new, "already gone"])
            continue
        if _bin_conflict(old, new):
            results["skipped"].append([old, new, "bin conflict same warehouse"])
            continue
        if not apply:
            results["renamed" if False else "merged"].append([old, new, "DRY"])
            continue
        try:
            frappe.rename_doc("Item", old, new, merge=True)
            frappe.db.commit()
            results["merged"].append([old, new, "ok"])
        except Exception as e:
            frappe.db.rollback()
            results["failed"].append([old, new, str(e)[:200]])

    for r in p["renames"]:
        _do_rename(r["old"], r["new"], results, apply=apply)

    print(json.dumps({k: len(v) for k, v in results.items()}))
    print(json.dumps(results))
    return results


def _do_rename(old, new, results, apply=0):
    if not frappe.db.exists("Item", old):
        results["skipped"].append([old, new, "already gone"])
        return
    if frappe.db.exists("Item", new):
        results["skipped"].append([old, new, "target exists"])
        return
    if not apply:
        results["renamed"].append([old, new, "DRY"])
        return
    try:
        frappe.rename_doc("Item", old, new)
        frappe.db.set_value("Item", new, "item_group", HVA)
        frappe.db.commit()
        results["renamed"].append([old, new, "ok"])
    except Exception as e:
        frappe.db.rollback()
        results["failed"].append([old, new, str(e)[:200]])
