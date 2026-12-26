"""One-off: restore dropped SO link on an SI item row (SOJGBKSA2972).

JGB-VLP-SI-2026-00240 item VLP-INS-000055 was billed via the Delivery Note
link only: dn_detail=2n0bj47usk was set but sales_order/so_detail stayed NULL,
so the Sales Order status_updater join never counted its 19,715.50 toward
`Sales Order Item.billed_amt` -> per_billed stuck at 27.79% ("To Bill") even
though the invoice covers the full order and is Paid.

Fix = set the two link fields to the values the DN row already carries
(so_detail=mmnfa897q9, matching the sibling row's shape: both dn_detail and
so_detail set), then re-run SalesInvoice.update_prevdoc_status() which
recomputes billed_amt / per_billed / billing_status / status idempotently.
No GL impact: only link and cached status fields change.

Run:
	bench --site erp.jgbksa.com execute jgb.so2972_billing_fix.run            # audit
	bench --site erp.jgbksa.com execute jgb.so2972_billing_fix.run --kwargs "{'apply': 1}"
"""

import frappe

SI = "JGB-VLP-SI-2026-00240"
SI_ITEM = "o1u8t2gq0v"  # VLP-INS-000055 row
SO = "SOJGBKSA2972"
SO_DETAIL = "mmnfa897q9"  # Sales Order Item row; matches DN item 2n0bj47usk.so_detail
BACKUP = "zbackup_so2972_billing_fix"


def _state():
	so = frappe.db.get_value(
		"Sales Order", SO, ["status", "billing_status", "per_billed"], as_dict=True
	)
	items = frappe.db.get_all(
		"Sales Order Item",
		filters={"parent": SO},
		fields=["name", "item_code", "billed_amt"],
	)
	si_item = frappe.db.get_value(
		"Sales Invoice Item", SI_ITEM, ["sales_order", "so_detail", "dn_detail"], as_dict=True
	)
	return so, items, si_item


def run(apply=0):
	so, items, si_item = _state()
	print(f"SO {SO}: status={so.status} billing_status={so.billing_status} per_billed={so.per_billed}")
	for i in items:
		print(f"  SO item {i.name} {i.item_code}: billed_amt={i.billed_amt}")
	print(
		f"SI item {SI_ITEM}: sales_order={si_item.sales_order} "
		f"so_detail={si_item.so_detail} dn_detail={si_item.dn_detail}"
	)

	if not int(apply):
		print('\nAudit only. Re-run with --kwargs "{\'apply\': 1}" to fix.')
		return

	frappe.db.sql_ddl(f"DROP TABLE IF EXISTS `{BACKUP}`")
	frappe.db.sql(
		f"""CREATE TABLE `{BACKUP}` AS
		SELECT 'Sales Order' AS dt, name, NULL AS parent, NULL AS sales_order, NULL AS so_detail,
		       NULL AS billed_amt, per_billed, billing_status, status
		FROM `tabSales Order` WHERE name=%(so)s
		UNION ALL
		SELECT 'Sales Order Item', name, parent, NULL, NULL, billed_amt, NULL, NULL, NULL
		FROM `tabSales Order Item` WHERE parent=%(so)s
		UNION ALL
		SELECT 'Sales Invoice Item', name, parent, sales_order, so_detail, NULL, NULL, NULL, NULL
		FROM `tabSales Invoice Item` WHERE name=%(si_item)s""",
		{"so": SO, "si_item": SI_ITEM},
	)

	frappe.db.set_value("Sales Invoice Item", SI_ITEM, "sales_order", SO, update_modified=False)
	frappe.db.set_value("Sales Invoice Item", SI_ITEM, "so_detail", SO_DETAIL, update_modified=False)

	frappe.get_doc("Sales Invoice", SI).update_prevdoc_status()
	frappe.db.commit()

	print("\nAfter:")
	so, items, si_item = _state()
	print(f"SO {SO}: status={so.status} billing_status={so.billing_status} per_billed={so.per_billed}")
	for i in items:
		print(f"  SO item {i.name} {i.item_code}: billed_amt={i.billed_amt}")
	print(f"SI item {SI_ITEM}: sales_order={si_item.sales_order} so_detail={si_item.so_detail}")
