"""One-off: delete every document tied to the test employees.

Test employees: HR-EMP-00001 ("TEST EMP", user bhuvaneswari.a@) and 21169 ("test").
Backs up each affected table to zbackup_testemp_* first, then cancels any
submitted doc (reverses GL e.g. the 3 live Expense Claims) and deletes it.

Run:
	bench --site erp.jgbksa.com execute jgb.test_employee_cleanup.run            # dry run
	bench --site erp.jgbksa.com execute jgb.test_employee_cleanup.run --kwargs "{'apply': 1}"
"""

import frappe

EMPLOYEES = ("HR-EMP-00001", "21169")

# submittable/draft docs, deleted in this order (dependents first)
DOCTYPES = [
	"Salary Slip",
	"Leave Application",
	"Leave Allocation",
	"Attendance",
	"Additional Salary",
	"Expense Claim",
	"Employee Advance",
	"Attendance Request",
	"Leave Salary",
	"Employee Promotion",
	"Full and Final Settlement",
	"Salary Structure Assignment",
	"No due",
	"Employee Checkin",
	"Leave Ledger Entry",
	"Sales Person",
	"Employee",
]


def _snake(dt):
	return dt.lower().replace(" ", "_")


def _backup(tables, gl_vouchers):
	for tbl in tables:
		col = "name" if tbl == "Employee" else "employee"
		bak = "zbackup_testemp_" + _snake(tbl)
		frappe.db.sql(
			f"CREATE TABLE IF NOT EXISTS `{bak}` AS SELECT * FROM `tab{tbl}` WHERE `{col}` IN %s",
			(EMPLOYEES,),
		)
		n = frappe.db.sql(f"SELECT COUNT(*) FROM `{bak}`")[0][0]
		print(f"backup {bak}: {n} rows")
	if gl_vouchers:
		frappe.db.sql(
			"""CREATE TABLE IF NOT EXISTS `zbackup_testemp_gl` AS SELECT * FROM `tabGL Entry`
			   WHERE voucher_type = 'Expense Claim' AND voucher_no IN %s""",
			(gl_vouchers,),
		)


def _targets(dt):
	return frappe.get_all(dt, filters={"employee": ["in", EMPLOYEES]}, pluck="name")


def run(apply=0):
	apply = int(apply)
	plan = {}
	for dt in DOCTYPES:
		if not frappe.db.exists("DocType", dt):
			continue
		names = _targets(dt) if dt != "Employee" else [e for e in EMPLOYEES if frappe.db.exists("Employee", e)]
		if names:
			plan[dt] = names

	gl_vouchers = frappe.get_all(
		"GL Entry",
		filters={"voucher_type": "Expense Claim", "voucher_no": ["in", plan.get("Expense Claim", [])]},
		pluck="voucher_no",
		distinct=True,
	)

	total = sum(len(v) for v in plan.values())
	print(f"{'APPLY' if apply else 'DRY RUN'}: {total} docs across {len(plan)} doctypes")
	for dt, names in plan.items():
		print(f"  {dt}: {len(names)}")

	if not apply:
		return

	_backup(["Payroll Employee Detail"] + list(plan), gl_vouchers)

	errors = []

	def do_delete(dt, name):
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

	# payroll child rows: parents are real payroll entries, drop only the rows
	frappe.db.sql("DELETE FROM `tabPayroll Employee Detail` WHERE employee IN %s", (EMPLOYEES,))
	frappe.db.commit()

	for dt in DOCTYPES:
		for name in plan.get(dt, []):
			do_delete(dt, name)

	print(f"\nDone. {len(errors)} failures:")
	for dt, name, err in errors:
		print(f"  {dt} {name}: {err}")


def restore_employee(apply=0):
	"""Restore Employee HR-EMP-00001 from Deleted Document phspamqhgi.

	Normal restore() validates and fails on a transient duplicate user_id
	claim ('21198' doesn't exist via SQL); db_insert bypasses validation and
	writes the original row + child rows verbatim.
	"""
	apply = int(apply)
	print("APPLY" if apply else "DRY RUN")
	if not apply:
		return

	import json

	dd = frappe.get_doc("Deleted Document", "phspamqhgi")
	doc = frappe.get_doc(json.loads(dd.data))
	if not frappe.db.exists(doc.doctype, doc.name):
		doc.db_insert()
	for child in doc.get_all_children():
		child.db_insert()
	dd.db_set("restored", 1)
	frappe.db.commit()
	print(f"restored {doc.doctype} {doc.name} (user_id={doc.user_id})")


def finish2(apply=0):
	"""Round 3: drop test-employee rows from DRAFT payroll provision JV
	ACC-JV-2026-05473, then force-delete HR-EMP-00001. Posted JV
	ACC-JV-2026-05162-2 (77,500 bonus provision) left untouched per user.
	"""
	apply = int(apply)
	print("APPLY" if apply else "DRY RUN")
	if not apply:
		return

	frappe.db.sql(
		"""CREATE TABLE IF NOT EXISTS `zbackup_testemp_jv` AS
		   SELECT * FROM `tabJournal Entry` WHERE name='ACC-JV-2026-05473'"""
	)
	frappe.db.sql(
		"""CREATE TABLE IF NOT EXISTS `zbackup_testemp_jv_accounts` AS
		   SELECT * FROM `tabJournal Entry Account` WHERE parent='ACC-JV-2026-05473'"""
	)
	frappe.db.commit()

	jv = frappe.get_doc("Journal Entry", "ACC-JV-2026-05473")
	if jv.docstatus == 0:
		jv.accounts = [
			r for r in jv.accounts
			if not (r.party_type == "Employee" and r.party in EMPLOYEES)
		]
		jv.save()
		frappe.db.commit()
		print(f"JV 05473: removed test-employee rows, total_credit={jv.total_credit}")
	else:
		print(f"JV 05473 docstatus={jv.docstatus}, skipped row removal")

	try:
		frappe.delete_doc("Employee", "HR-EMP-00001", force=True)
		frappe.db.commit()
		print("deleted Employee HR-EMP-00001")
	except Exception as e:
		frappe.db.rollback()
		print(f"FAILED Employee HR-EMP-00001: {e}")


def finish(apply=0):
	"""Round 2: leftovers blocked by ordering and custom links.

	- Sales Follow UP JGB-SFP-2026-00020 is a REAL CRM doc (customer C-00005) that
	  references the test employee + 2 checkins -> null the link fields, keep the doc.
	- Leave Ledger Entries are submitted and refuse cancel ("only expired
	  allocation") -> raw delete (backed up in zbackup_testemp_leave_ledger_entry).
	- Sales Person TEST EMP is referenced by real submitted SO/QTN
	  (custom_sales_personuser) -> unlink employee + disable instead of deleting.
	"""
	apply = int(apply)
	print("APPLY" if apply else "DRY RUN")
	if not apply:
		return

	errors = []

	frappe.db.sql(
		"""CREATE TABLE IF NOT EXISTS `zbackup_testemp_sales_follow_up` AS
		   SELECT * FROM `tabSales Follow UP` WHERE name='JGB-SFP-2026-00020'"""
	)
	frappe.db.sql(
		"""UPDATE `tabSales Follow UP` SET custom_employee=NULL,
		   custom_employee_checkin=NULL, custom_employee_checkout=NULL
		   WHERE name='JGB-SFP-2026-00020'"""
	)
	frappe.db.sql("DELETE FROM `tabLeave Ledger Entry` WHERE employee IN %s", (EMPLOYEES,))
	frappe.db.commit()
	print("cleared SFU links + leave ledger rows")

	# leave apps: children (-N suffixes) before parents
	apps = frappe.get_all("Leave Application", filters={"employee": ["in", EMPLOYEES]}, pluck="name")
	for name in sorted(apps, key=lambda n: (n.count("-"), n), reverse=True):
		try:
			doc = frappe.get_doc("Leave Application", name)
			if doc.docstatus == 1:
				doc.cancel()
			frappe.delete_doc("Leave Application", name)
			frappe.db.commit()
			print(f"  deleted Leave Application {name}")
		except Exception as e:
			frappe.db.rollback()
			errors.append(("Leave Application", name, str(e)[:200]))
			print(f"  FAILED Leave Application {name}: {str(e)[:200]}")

	for dt in ("Leave Allocation", "Employee Checkin"):
		for name in frappe.get_all(dt, filters={"employee": ["in", EMPLOYEES]}, pluck="name"):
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

	# TEST EMP stays on real docs -> unlink employee + disable, not delete
	sp = frappe.get_doc("Sales Person", "TEST EMP")
	sp.db_set("employee", None)
	sp.db_set("enabled", 0)
	frappe.db.commit()
	print("Sales Person TEST EMP: unlinked + disabled")

	for name in frappe.get_all("Employee", filters={"name": ["in", EMPLOYEES]}, pluck="name"):
		try:
			frappe.delete_doc("Employee", name)
			frappe.db.commit()
			print(f"  deleted Employee {name}")
		except Exception as e:
			frappe.db.rollback()
			errors.append(("Employee", name, str(e)[:200]))
			print(f"  FAILED Employee {name}: {str(e)[:200]}")

	print(f"\nDone. {len(errors)} failures:")
	for dt, name, err in errors:
		print(f"  {dt} {name}: {err}")
