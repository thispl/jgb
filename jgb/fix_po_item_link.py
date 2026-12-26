"""Repair purchase_order_item / po_detail links lost by the old client-side
LR 'Create PR' flow, then recompute the PO counters the status updater owns.

Usage:
    bench --site erp.jgbksa.com execute jgb.fix_po_item_link.run --kwargs "{'po': 'POJGBKSA2222'}"
    bench --site erp.jgbksa.com execute jgb.fix_po_item_link.run --kwargs "{'po': 'POJGBKSA2222', 'apply': 1}"

Rows are linked only when exactly one Purchase Order Item row on that PO
carries the same item_code (PR row) or can be resolved 1:1 through the
linked PR row (PI row via pr_detail). Anything ambiguous is reported, never
guessed. Old values are snapshotted to zbackup_po_link_fix before writing.
"""

import frappe


def _snapshot_doc(doc, tag):
    frappe.db.sql(
        """create table if not exists `zbackup_po_link_fix` (
            row_doctype varchar(140), row_name varchar(140), parent varchar(140),
            fieldname varchar(140), old_value varchar(255),
            tag varchar(140), backed_up_at datetime,
            primary key (row_name, fieldname))"""
    )
    for field in ("per_received", "per_billed", "status"):
        frappe.db.sql(
            """insert ignore into `zbackup_po_link_fix`
               (row_doctype, row_name, parent, fieldname, old_value, tag, backed_up_at)
               values (%s, %s, %s, %s, %s, %s, now())""",
            (doc.doctype, doc.name, doc.name, field, doc.get(field) or "", tag),
        )
    for item in doc.items:
        for field in ("received_qty", "billed_amt"):
            frappe.db.sql(
                """insert ignore into `zbackup_po_link_fix`
                   (row_doctype, row_name, parent, fieldname, old_value, tag, backed_up_at)
                   values (%s, %s, %s, %s, %s, %s, now())""",
                ("Purchase Order Item", item.name, doc.name, field, item.get(field) or "", tag),
            )


def run(po, apply=0):
    po_doc = frappe.get_doc("Purchase Order", po)
    if po_doc.docstatus != 1:
        frappe.throw(f"{po} is not submitted")
    out = _fix_po(po_doc, apply)
    frappe.msgprint(frappe.as_json(out, indent=2))
    return out


def run_all(apply=0):
    """Fix every PO referenced by a broken PR row. Per-PO commit + snapshot."""
    pos = frappe.db.sql_list(
        """select distinct pri.purchase_order
           from `tabPurchase Receipt Item` pri
           join `tabPurchase Receipt` pr on pr.name = pri.parent
           where pr.docstatus = 1
             and pri.purchase_order is not null and pri.purchase_order != ''
             and (pri.purchase_order_item is null or pri.purchase_order_item = '')
           order by 1"""
    )
    results = {}
    for po in pos:
        try:
            doc = frappe.get_doc("Purchase Order", po)
            if doc.docstatus != 1:
                results[po] = {"skipped": f"docstatus={doc.docstatus}"}
                continue
            results[po] = _fix_po(doc, apply)
        except Exception as e:
            frappe.db.rollback()
            results[po] = {"error": str(e)[:300]}
    summary = {
        "apply": bool(apply),
        "pos_total": len(pos),
        "pos_fixed": sum(1 for r in results.values() if r.get("result")),
        "rows_fixed": sum(
            len(r.get("pr_item_rows", {}).get("fix", []))
            + len(r.get("pi_item_rows", {}).get("fix", []))
            for r in results.values()
        ),
        "skipped_or_errors": {p: r for p, r in results.items() if not r.get("result")},
    }
    frappe.db.commit()  # persist the skipped/errors bookkeeping is harmless; fixes already committed per-PO
    frappe.msgprint(frappe.as_json(summary, indent=2))
    return results


def _fix_po(po_doc, apply):
    po = po_doc.name
    po_items = {}
    for d in po_doc.items:
        po_items.setdefault(d.item_code, []).append(d.name)

    out = {"po": po, "apply": bool(apply)}

    # --- PR item rows linked to this PO but missing purchase_order_item
    pr_rows = frappe.db.sql(
        """select pri.name, pri.parent pr, pri.item_code, pri.idx, pri.received_qty
           from `tabPurchase Receipt Item` pri
           join `tabPurchase Receipt` pr on pr.name = pri.parent
           where pri.purchase_order = %s and pr.docstatus = 1
             and (pri.purchase_order_item is null or pri.purchase_order_item = '')""",
        po,
        as_dict=True,
    )
    # pending per PO item row, kept in line order
    po_pending = {}
    for d in po_doc.items:
        po_pending.setdefault(d.item_code, []).append((d.name, (d.qty or 0) - (d.received_qty or 0)))

    pr_fix, pr_skip = [], []
    multi = {}
    for r in pr_rows:
        cand = po_items.get(r.item_code, [])
        if len(cand) == 1:
            pr_fix.append((r, cand))
        else:
            multi.setdefault((r.pr, r.item_code), []).append(r)

    # duplicated item_code on the PO: PR rows were created in PO line order,
    # so pair the Nth broken PR row of a (PR, item) group with the Nth still
    # pending PO line — but only when every row's received_qty exactly fills
    # that line's pending qty. Anything else is reported, never guessed.
    for (pr, item_code), rows in multi.items():
        rows = sorted(rows, key=lambda r: r.idx)
        pend = [p for p in po_pending.get(item_code, []) if p[1] > 0]
        cand_names = [n for n, _p in po_pending.get(item_code, [])]
        if len(rows) != len(pend):
            pr_skip += [(r, cand_names) for r in rows]
            continue
        pairs = list(zip(rows, pend))
        if all(abs((r.received_qty or 0) - p) < 0.0001 for r, (_n, p) in pairs):
            pr_fix += [(r, [n]) for r, (n, _p) in pairs]
        else:
            pr_skip += [(r, cand_names) for r, _p in pairs]

    out["pr_item_rows"] = {
        "fix": [{"row": r.name, "pr": r.pr, "item_code": r.item_code, "to": c[0]} for r, c in pr_fix],
        "skip": [{"row": r.name, "pr": r.pr, "item_code": r.item_code, "candidates": c} for r, c in pr_skip],
    }

    # --- PI item rows tied to this PO but missing po_detail
    pi_rows = frappe.db.sql(
        """select pii.name, pii.parent pi, pii.item_code, pii.pr_detail
           from `tabPurchase Invoice Item` pii
           join `tabPurchase Invoice` pi on pi.name = pii.parent
           where pi.docstatus = 1
             and (pii.po_detail is null or pii.po_detail = '')
             and (pii.purchase_order = %s
                  or pii.pr_detail in (select name from `tabPurchase Receipt Item`
                                       where purchase_order = %s))""",
        (po, po),
        as_dict=True,
    )
    pr_item_link = {r.name: c[0] for r, c in pr_fix}
    pi_fix, pi_skip = [], []
    for r in pi_rows:
        cand = po_items.get(r.item_code, [])
        via_pr = pr_item_link.get(r.pr_detail) or frappe.db.get_value(
            "Purchase Receipt Item", r.pr_detail, "purchase_order_item"
        )
        if via_pr:
            pi_fix.append((r, via_pr))
        elif len(cand) == 1:
            pi_fix.append((r, cand[0]))
        else:
            pi_skip.append((r, cand))
    out["pi_item_rows"] = {
        "fix": [{"row": r.name, "pi": r.pi, "item_code": r.item_code, "to": t} for r, t in pi_fix],
        "skip": [{"row": r.name, "pi": r.pi, "item_code": r.item_code, "candidates": c} for r, c in pi_skip],
    }

    if not apply:
        out["note"] = "dry run - pass apply=1 to write"
        return out

    tag = frappe.generate_hash(length=10)
    _snapshot_doc(po_doc, tag)
    for r, _c in pr_fix:
        frappe.db.sql(
            """insert ignore into `zbackup_po_link_fix`
               (row_doctype, row_name, parent, fieldname, old_value, tag, backed_up_at)
               values (%s, %s, %s, %s, %s, %s, now())""",
            ("Purchase Receipt Item", r.name, r.pr, "purchase_order_item", "", tag),
        )
    for r, _t in pi_fix:
        frappe.db.sql(
            """insert ignore into `zbackup_po_link_fix`
               (row_doctype, row_name, parent, fieldname, old_value, tag, backed_up_at)
               values (%s, %s, %s, %s, %s, %s, now())""",
            ("Purchase Invoice Item", r.name, r.pi, "po_detail", "", tag),
        )

    # --- write links
    for r, cand in pr_fix:
        frappe.db.set_value("Purchase Receipt Item", r.name, "purchase_order_item", cand[0])
    for r, target in pi_fix:
        frappe.db.set_value("Purchase Invoice Item", r.name, "po_detail", target)

    # --- recompute received_qty + billed_amt exactly like status_updater
    for item in po_doc.items:
        received = frappe.db.sql(
            """select
                 (select ifnull(sum(pri.received_qty),0) from `tabPurchase Receipt Item` pri
                    join `tabPurchase Receipt` pr on pr.name = pri.parent
                    where pri.purchase_order_item = %s and pr.docstatus = 1)
               + (select ifnull(sum(pii.received_qty),0) from `tabPurchase Invoice Item` pii
                    join `tabPurchase Invoice` pi on pi.name = pii.parent
                    where pii.po_detail = %s and pi.docstatus = 1 and pi.update_stock = 1)""",
            (item.name, item.name),
        )[0][0] or 0
        billed = frappe.db.sql(
            """select ifnull(sum(pii.amount),0) from `tabPurchase Invoice Item` pii
                 join `tabPurchase Invoice` pi on pi.name = pii.parent
                 where pii.po_detail = %s and pi.docstatus = 1""",
            item.name,
        )[0][0] or 0
        frappe.db.set_value(
            "Purchase Order Item",
            item.name,
            {"received_qty": received, "billed_amt": billed},
            update_modified=False,
        )

    # --- recompute per_received / per_billed (status_updater formula)
    frappe.db.sql(
        """update `tabPurchase Order`
           set per_received = round(
                 ifnull((select ifnull(sum(case when abs(qty) > abs(received_qty) then abs(received_qty) else abs(qty) end),0)
                         / sum(abs(qty)) * 100
                         from `tabPurchase Order Item` where parent=%(po)s and parenttype='Purchase Order'
                         having sum(abs(qty)) > 0), 0), 6),
               per_billed = round(
                 ifnull((select ifnull(sum(case when abs(amount) > abs(billed_amt) then abs(billed_amt) else abs(amount) end),0)
                         / sum(abs(amount)) * 100
                         from `tabPurchase Order Item` where parent=%(po)s and parenttype='Purchase Order'
                         having sum(abs(amount)) > 0), 0), 6)
           where name = %(po)s""",
        {"po": po},
    )

    po_doc.reload()
    po_doc.set_status(update=True)
    out["result"] = {
        "per_received": po_doc.per_received,
        "per_billed": po_doc.per_billed,
        "status": po_doc.status,
        "snapshot_tag": tag,
    }
    frappe.db.commit()
    return out
