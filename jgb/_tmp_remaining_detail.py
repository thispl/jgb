import frappe, json
def run():
    q = """
    SELECT pri.parent pr, pri.name pr_row, pri.idx pr_idx, pri.item_code, pri.received_qty,
           pri.purchase_order po, pr.custom_logistics_request lr
    FROM `tabPurchase Receipt Item` pri
    JOIN `tabPurchase Receipt` pr ON pr.name=pri.parent
    WHERE pr.docstatus=1 AND pri.purchase_order IS NOT NULL AND pri.purchase_order != ''
      AND (pri.purchase_order_item IS NULL OR pri.purchase_order_item='')
    ORDER BY pri.purchase_order, pri.parent, pri.idx
    """
    rows = frappe.db.sql(q, as_dict=1)
    out = []
    # group rows by (po, pr, item) preserving order for positional mapping
    from collections import OrderedDict
    for r in rows:
        lines = frappe.db.sql("""SELECT name, idx, qty, received_qty FROM `tabPurchase Order Item`
            WHERE parent=%s AND item_code=%s ORDER BY idx""", (r.po, r.item_code), as_dict=1)
        pending_lines = [l for l in lines if l.qty > l.received_qty]
        # positional: rank this row among same (pr,po,item) group by idx
        same_group = [x for x in rows if x.pr==r.pr and x.po==r.po and x.item_code==r.item_code]
        k = sorted([x.pr_idx for x in same_group]).index(r.pr_idx)
        proposed = pending_lines[k].name if k < len(pending_lines) else None
        proposed_idx = pending_lines[k].idx if k < len(pending_lines) else None
        ok = proposed and abs(r.received_qty - (pending_lines[k].qty - pending_lines[k].received_qty)) < 0.001
        out.append({"po": r.po, "po_line_idx": proposed_idx, "po_line_name": proposed,
                    "pr": r.pr, "pr_row_idx": r.pr_idx, "item": r.item_code,
                    "pr_received_qty": r.received_qty,
                    "line_pending": (pending_lines[k].qty - pending_lines[k].received_qty) if proposed else None,
                    "qty_check": "OK" if ok else "MISMATCH",
                    "lr": r.lr, "candidates": len(lines)})
    print(json.dumps(out))
