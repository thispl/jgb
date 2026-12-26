"""One-off: restore dropped Sales Order links on Sales Invoice item rows.

Scope: the 10 Sales Orders found by the 2026-12-09 audit - SI item rows that
carry dn_detail (billed from a Delivery Note) but have sales_order/so_detail
empty, while the linked Delivery Note Item row already knows its SO
(against_sales_order + so_detail). The SO status_updater join only counts
rows with so_detail set, so these SOs under-report billed_amt/per_billed.

Fix: copy the link the DN row already documents (no guessing - the JOIN
verifies `Sales Order Item`.parent == the DN row's against_sales_order),
then re-run SalesInvoice.update_prevdoc_status() per invoice, which
recomputes billed_amt / per_billed / billing_status / status idempotently.

Credit notes (is_return=1) are handled in a separate pass: their negative
amount correctly reduces SO billed_amt once linked.

Closed/On Hold SOs get their status restored after the recompute -
set_status() would otherwise reopen them (e.g. SOJGBKSA2253/2538).

No GL, payment, stock, qty, rate or tax fields are touched.

Run:
	bench --site erp.jgbksa.com execute jgb.so_billing_link_fix.run             # audit
	bench --site erp.jgbksa.com execute jgb.so_billing_link_fix.run --kwargs "{'apply': 1}"
"""

import frappe

SCOPE = (
	"SOJGBKSA2253",
	"SOJGBKSA2538",
	"SOJGBKSA2872",
	"SOJGBKSA2972",
	"SOJGBKSA3163",
	"SOJGBKSA3168",
	"SOJGBKSA3329-1",
	"SOJGBKSA3370",
	"SOJGBKSA3444",
	"SOJGBKSA3554",
)
BACKUP = "zbackup_so_billing_link_fix"
PROTECTED_STATUS = ("Closed", "On Hold")


def _missing():
	return frappe.db.sql(
		"""
		SELECT sii.name AS si_item, sii.parent AS si, si.is_return,
		       sii.item_code, sii.amount,
		       dni.name AS dn_item, dni.against_sales_order AS so, dni.so_detail
		FROM `tabSales Invoice Item` sii
		JOIN `tabSales Invoice` si ON si.name = sii.parent
		JOIN `tabDelivery Note Item` dni ON dni.name = sii.dn_detail
		JOIN `tabSales Order Item` soi ON soi.name = dni.so_detail
		WHERE sii.docstatus = 1
		  AND (sii.so_detail IS NULL OR sii.so_detail = '')
		  AND dni.so_detail IS NOT NULL AND dni.so_detail != ''
		  AND soi.parent = dni.against_sales_order
		  AND soi.parent IN %(scope)s
		ORDER BY soi.parent, sii.parent, sii.idx
		""",
		{"scope": SCOPE},
		as_dict=True,
	)


def _so_state():
	return {
		r.name: r
		for r in frappe.db.get_all(
			"Sales Order",
			filters={"name": ["in", SCOPE]},
			fields=["name", "status", "billing_status", "per_billed"],
		)
	}


def _print(rows, state):
	for so_name in SCOPE:
		s = state[so_name]
		print(f"{so_name:16s} {s.status:22s} {s.billing_status:14s} per_billed={s.per_billed}")
		for r in rows:
			if r.so == so_name:
				kind = "CN" if r.is_return else "SI"
				print(
					f"    {kind} {r.si:22s} {r.si_item} {r.item_code:16s} "
					f"{r.amount:>12,.2f}  -> so_detail={r.so_detail} (via DN item {r.dn_item})"
				)


def _backup(rows, sos):
	si_items = ", ".join(frappe.db.escape(r.si_item) for r in rows)
	so_names = ", ".join(frappe.db.escape(s) for s in sos)
	frappe.db.sql_ddl(f"DROP TABLE IF EXISTS `{BACKUP}`")
	frappe.db.sql(
		f"""CREATE TABLE `{BACKUP}` AS
		SELECT 'Sales Order' AS dt, name, NULL AS parent, NULL AS sales_order, NULL AS so_detail,
		       NULL AS billed_amt, per_billed, billing_status, status
		FROM `tabSales Order` WHERE name IN ({so_names})
		UNION ALL
		SELECT 'Sales Order Item', name, parent, NULL, NULL, billed_amt, NULL, NULL, NULL
		FROM `tabSales Order Item` WHERE parent IN ({so_names})
		UNION ALL
		SELECT 'Sales Invoice Item', name, parent, sales_order, so_detail, NULL, NULL, NULL, NULL
		FROM `tabSales Invoice Item` WHERE name IN ({si_items})"""
	)
	print(f"Backed up to {BACKUP}")


def _fix_invoice(si, rows_by_si):
	"""Link the missing rows on one invoice, then recompute. Returns error str or None."""
	try:
		for r in rows_by_si:
			frappe.db.set_value(
				"Sales Invoice Item", r.si_item, "sales_order", r.so, update_modified=False
			)
			frappe.db.set_value(
				"Sales Invoice Item", r.si_item, "so_detail", r.so_detail, update_modified=False
			)
		frappe.get_doc("Sales Invoice", si).update_prevdoc_status()
		frappe.db.commit()
		return None
	except Exception as e:  # noqa: BLE001 - report and move on, never kill the batch
		frappe.db.rollback()
		return str(e)


def run(apply=0):
	rows = _missing()
	regular = [r for r in rows if not r.is_return]
	credit_notes = [r for r in rows if r.is_return]

	print("=== BEFORE ===")
	_print(rows, _so_state())
	print(f"\n{len(regular)} invoice rows + {len(credit_notes)} credit-note rows missing the SO link")

	if not int(apply):
		print('\nAudit only. Re-run with --kwargs "{\'apply\': 1}" to fix.')
		return

	sos = sorted({r.so for r in rows})
	_backup(rows, sos)
	original_status = {s: state.status for s, state in _so_state().items()}

	for label, group in (("Invoices", regular), ("Credit notes", credit_notes)):
		by_si = {}
		for r in group:
			by_si.setdefault(r.si, []).append(r)
		for si, si_rows in by_si.items():
			err = _fix_invoice(si, si_rows)
			print(f"{label}: {si} - {len(si_rows)} row(s) - {'FAILED: ' + err if err else 'fixed'}")

	# restore statuses the recompute must not disturb (Closed / On Hold)
	for so_name, status in original_status.items():
		if status in PROTECTED_STATUS:
			current = frappe.db.get_value("Sales Order", so_name, "status")
			if current != status:
				frappe.db.set_value(
					"Sales Order", so_name, "status", status, update_modified=False
				)
				print(f"Restored {so_name} status {current} -> {status}")
	frappe.db.commit()

	print("\n=== AFTER ===")
	_print(_missing(), _so_state())
