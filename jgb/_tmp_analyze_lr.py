import frappe, json
def run():
    q = """
    SELECT pri.name, pri.item_code, pri.received_qty, pri.purchase_order
    FROM `tabPurchase Receipt Item` pri
    JOIN `tabPurchase Receipt` pr ON pr.name=pri.parent
    WHERE pr.docstatus=1 AND pri.purchase_order IS NOT NULL AND pri.purchase_order != ''
      AND (pri.purchase_order_item IS NULL OR pri.purchase_order_item='')
    """
    rows = frappe.db.sql(q, as_dict=1)
    groups = {}
    for r in rows:
        groups.setdefault((r.purchase_order, r.item_code), 0)
        groups[(r.purchase_order, r.item_code)] += r.received_qty
    out = []
    for (po, item), unlinked in groups.items():
        lines = frappe.db.sql("""SELECT name, qty, received_qty FROM `tabPurchase Order Item`
            WHERE parent=%s AND item_code=%s ORDER BY idx""", (po, item), as_dict=1)
        pending = sum(max(l.qty - l.received_qty, 0) for l in lines)
        n_dup = len(lines)
        # does unlinked qty exactly cover total pending on the dup lines?
        status = "exact_cover" if abs(pending - unlinked) < 0.001 else ("over" if unlinked > pending else "partial")
        out.append({"po": po, "item": item, "dup_lines": n_dup, "pending": pending, "unlinked": unlinked, "fit": status})
    print(json.dumps(out))
