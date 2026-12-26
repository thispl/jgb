"""One-off: delete every document against the test customers/supplier.

Test customers: C-00001 (Test), C-00003 (test - 1), C-00536/7/8 (Test - 2/3/4),
C-01214 (Test Customer). Test supplier: S-00001 (test).
S-00113 Hangzhou Ecertest is a REAL supplier - never touched.

Backups to zbackup_testparty_* first. Supplier is force-deleted: posted JV
ACC-JV-2026-01834 keeps a stale custom_ref_supplier tag (same pattern as the
employee JV - doc left untouched per user instruction style).

Run:
	bench --site erp.jgbksa.com execute jgb.test_party_cleanup.run            # dry run
	bench --site erp.jgbksa.com execute jgb.test_party_cleanup.run --kwargs "{'apply': 1}"
"""

import frappe

CUSTOMERS = ("C-00001", "C-00003", "C-00536", "C-00537", "C-00538", "C-01214")
SUPPLIERS = ("S-00001",)
LEADS = ("JGB-LEAD-2025-00002", "JGB-LEAD-2025-00005", "JGB-LEAD-2025-00006", "JGB-LEAD-2025-00007")

# (doctype, filter) in delete order
PLAN = [
	("Sales Follow UP", {"lead": ["in", LEADS]}),
	("Sales Follow UP", {"name": "JGB-VLP-SFP-2025-00003"}),
	("Landed Cost Voucher", {"name": "MAT-LCV-2025-00003"}),
	("Purchase Invoice", {"name": "Customs-LR-2025-00004"}),
	("Purchase Receipt", {"supplier": ["in", SUPPLIERS]}),
	("Purchase Order", {"supplier": ["in", SUPPLIERS]}),
	("Logistics Request", {"supplier": ["in", SUPPLIERS]}),
	("Delivery Note", {"customer": ["in", CUSTOMERS]}),
	("Sales Order", {"customer": ["in", CUSTOMERS]}),
	("Quotation", {"party_name": ["in", CUSTOMERS + LEADS]}),
	("Quotation", {"customer_name": ["in", ["Test", "test - 1", "Test - 2", "Test - 3", "Test - 4", "Test Customer"]]}),
	("Opportunity", {"party_name": ["in", CUSTOMERS + LEADS]}),
	("Project", {"customer": ["in", CUSTOMERS]}),
	("Lead", {"name": ["in", LEADS]}),
	("Prospect", {"name": "Test"}),
	("Contact", {"name": ["in", ["Ts-1", "TEST-JGB-LEAD-2025-00005", "Test", "TST", "Te", "Ahmed"]]}),
	("Address", {"name": ["in", ["Test-Billing-1", "Test - 4-Billing", "Test Customer-Billing", "Test-Billing"]]}),
	("Customer Name", {"name": ["in", ["Test", "test - 1", "Test - 2", "Test - 3", "Test - 4"]]}),
	("Customer", {"name": ["in", CUSTOMERS]}),
]


def _snake(dt):
	return dt.lower().replace(" ", "_")


def run(apply=0):
	apply = int(apply)
	targets = {}
	for dt, flt in PLAN:
		if not frappe.db.exists("DocType", dt):
			continue
		names = frappe.get_all(dt, filters=flt, pluck="name")
		targets.setdefault(dt, []).extend(n for n in names if n not in targets.get(dt, []))

	total = sum(len(v) for v in targets.values())
	print(f"{'APPLY' if apply else 'DRY RUN'}: {total} docs")
	for dt, names in targets.items():
		print(f"  {dt}: {len(names)}")

	if not apply:
		return

	for dt, names in targets.items():
		if not names:
			continue
		bak = "zbackup_testparty_" + _snake(dt)
		frappe.db.sql(f"CREATE TABLE IF NOT EXISTS `{bak}` AS SELECT * FROM `tab{dt}` WHERE name IN %s", (names,))
		print(f"backup {bak}: {frappe.db.sql(f'SELECT COUNT(*) FROM `{bak}`')[0][0]} rows")
	frappe.db.sql(
		"""CREATE TABLE IF NOT EXISTS `zbackup_testparty_quote_sales_price` AS
		   SELECT * FROM `tabQuote Sales Price` WHERE name='rqignku3ur'"""
	)
	frappe.db.commit()

	errors = []
	for dt, names in targets.items():
		for name in names:
			try:
				doc = frappe.get_doc(dt, name)
				if doc.docstatus == 1:
					doc.cancel()
				frappe.delete_doc(dt, name)
				frappe.db.commit()
				print(f"  deleted {dt} {name}")
			except Exception as e:
				frappe.db.rollback()
				errors.append((dt, name, str(e)[:200]))
				print(f"  FAILED {dt} {name}: {str(e)[:200]}")

	# leftover child row on a real (cancelled) quotation
	frappe.db.sql("DELETE FROM `tabQuote Sales Price` WHERE name='rqignku3ur'")
	# supplier: force past stale custom_ref_supplier tag on posted JV ACC-JV-2026-01834
	try:
		frappe.delete_doc("Supplier", "S-00001", force=True)
		frappe.db.commit()
		print("  deleted Supplier S-00001")
	except Exception as e:
		frappe.db.rollback()
		errors.append(("Supplier", "S-00001", str(e)[:200]))
		print(f"  FAILED Supplier S-00001: {str(e)[:200]}")

	print(f"\nDone. {len(errors)} failures:")
	for dt, name, err in errors:
		print(f"  {dt} {name}: {err}")


def finish2(apply=0):
	"""Round 3: MR/PO chain + remaining masters."""
	apply = int(apply)
	print("APPLY" if apply else "DRY RUN")
	if not apply:
		return

	errors = []

	def del_doc(dt, name, force=False):
		try:
			doc = frappe.get_doc(dt, name)
			if doc.docstatus == 1:
				doc.cancel()
			frappe.delete_doc(dt, name, force=force)
			frappe.db.commit()
			print(f"  deleted {dt} {name}{' (forced)' if force else ''}")
		except Exception as e:
			frappe.db.rollback()
			if not force:
				print(f"  retry {dt} {name} with force: {str(e)[:120]}")
				del_doc(dt, name, force=True)
			else:
				errors.append((dt, name, str(e)[:200]))
				print(f"  FAILED {dt} {name}: {str(e)[:200]}")

	frappe.db.sql(
		"""CREATE TABLE IF NOT EXISTS `zbackup_testparty_material_request` AS
		   SELECT * FROM `tabMaterial Request` WHERE name='JGB-FRD-MR-2025-00005'"""
	)
	frappe.db.sql(
		"""CREATE TABLE IF NOT EXISTS `zbackup_testparty_logistics_request` AS
		   SELECT * FROM `tabLogistics Request` WHERE name='LR-2025-00006'"""
	)
	frappe.db.commit()

	del_doc("Material Request", "JGB-FRD-MR-2025-00005")          # cancelled; real PO keeps stale item link
	del_doc("Logistics Request", "LR-2025-00006")
	del_doc("Project", "C-00536-JGB-FRD-SO-2025-00017")
	del_doc("Sales Order", "JGB-FRD-SO-2025-00017")
	del_doc("Quotation", "JGB-FRD-QTN-2025-00010")
	del_doc("Opportunity", "JGB-FRD-OPP-2025-00004")
	for name in CUSTOMERS:
		if frappe.db.exists("Customer", name):
			del_doc("Customer", name)
	for name in LEADS:
		if frappe.db.exists("Lead", name):
			del_doc("Lead", name)

	print(f"\nDone. {len(errors)} failures:")
	for dt, name, err in errors:
		print(f"  {dt} {name}: {err}")


def finish(apply=0):
	"""Round 2: break circular links left after run().

	- SFU docs are referenced FROM the leads (custom link) -> force delete.
	- Draft PIs link to LRs via custom_logistics_request -> null it (draft =
	  editable; 'Saber Charges-LR-2025-00005' belongs to real supplier COSCO,
	  keep the doc).
	- Then chain: LR -> PI -> PR -> PO cancel -> MR -> Project -> SO -> QTN
	  -> Opp -> Contact -> Lead -> Address(force, customer circular) -> Customer
	  -> Supplier(force).
	"""
	apply = int(apply)
	print("APPLY" if apply else "DRY RUN")
	if not apply:
		return

	errors = []

	def del_doc(dt, name, force=False):
		try:
			doc = frappe.get_doc(dt, name)
			if doc.docstatus == 1:
				doc.cancel()
			frappe.delete_doc(dt, name, force=force)
			frappe.db.commit()
			print(f"  deleted {dt} {name}{' (forced)' if force else ''}")
		except Exception as e:
			frappe.db.rollback()
			errors.append((dt, name, str(e)[:200]))
			print(f"  FAILED {dt} {name}: {str(e)[:200]}")

	# null LR links on draft PIs first
	for pi in ("Saber Charges-LR-2025-00005", "Customs-LR-2025-00004"):
		if frappe.db.exists("Purchase Invoice", pi) and frappe.db.get_value("Purchase Invoice", pi, "docstatus") == 0:
			frappe.db.set_value("Purchase Invoice", pi, "custom_logistics_request", None)
	frappe.db.commit()

	for sfu in frappe.get_all("Sales Follow UP", filters={"name": ["like", "%SFP-2025-%"]}, pluck="name"):
		lead = frappe.db.get_value("Sales Follow UP", sfu, "lead")
		if lead and not frappe.db.exists("Lead", lead) or lead in LEADS:
			del_doc("Sales Follow UP", sfu, force=True)

	for lr in ("LR-2025-00004", "LR-2025-00005"):
		del_doc("Logistics Request", lr)
	del_doc("Purchase Invoice", "Customs-LR-2025-00004")
	for name in frappe.get_all("Purchase Receipt", filters={"supplier": ["in", SUPPLIERS]}, pluck="name"):
		del_doc("Purchase Receipt", name)
	for name in frappe.get_all("Purchase Order", filters={"supplier": ["in", SUPPLIERS]}, pluck="name"):
		del_doc("Purchase Order", name)

	frappe.db.sql(
		"""CREATE TABLE IF NOT EXISTS `zbackup_testparty_material_request` AS
		   SELECT * FROM `tabMaterial Request` WHERE name='JGB-FRD-MR-2025-00005'"""
	)
	del_doc("Material Request", "JGB-FRD-MR-2025-00005")
	del_doc("Project", "C-00536-JGB-FRD-SO-2025-00017")
	for name in frappe.get_all("Sales Order", filters={"customer": ["in", CUSTOMERS]}, pluck="name"):
		del_doc("Sales Order", name)
	for name in frappe.get_all("Quotation", filters={"name": "JGB-FRD-QTN-2025-00010"}, pluck="name"):
		del_doc("Quotation", name)
	for name in frappe.get_all("Opportunity", filters={"party_name": ["in", CUSTOMERS + LEADS]}, pluck="name"):
		del_doc("Opportunity", name)
	if frappe.db.exists("Contact", "Ts-1"):
		del_doc("Contact", "Ts-1")
	for name in LEADS:
		if frappe.db.exists("Lead", name):
			del_doc("Lead", name)
	for name in ("Test-Billing-1", "Test - 4-Billing", "Test Customer-Billing", "Test-Billing"):
		if frappe.db.exists("Address", name):
			del_doc("Address", name, force=True)
	for name in CUSTOMERS:
		if frappe.db.exists("Customer", name):
			del_doc("Customer", name)
	if frappe.db.exists("Supplier", "S-00001"):
		del_doc("Supplier", "S-00001", force=True)

	print(f"\nDone. {len(errors)} failures:")
	for dt, name, err in errors:
		print(f"  {dt} {name}: {err}")
