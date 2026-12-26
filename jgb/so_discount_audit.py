"""Audit: SO fixed additional discount copied whole onto every partial SI.

ERPNext copies the SO's fixed discount_amount onto EVERY SI mapped from it, so
partial invoices each bill the full discount (customer under-billed). The
Dec-10-2026 fix (jgb.jgb.teampro.delivery_note.prorate_copied_discount) prorates
NEW docs only: correct share = SUM(qty x (SO Item rate - net_rate)).

This lists existing SIs (submitted + draft) whose discount exceeds that share,
grouped per Sales Order. Returns (credit notes) reported separately: a copied
discount shrinks the credit note, i.e. the customer is under-credited.

Run:
  bench --site erp.jgbksa.com execute jgb.so_discount_audit.run
  bench --site erp.jgbksa.com execute jgb.so_discount_audit.run --kwargs "{'export': 1}"
"""
from __future__ import annotations

import frappe
from frappe.utils import flt

TOL = 0.005
MATERIALITY = 5.0  # SAR; smaller residuals are per-row rounding, not corrections
SO_COND = (
	f"so.discount_amount > {TOL} and ifnull(so.additional_discount_percentage, 0) = 0"
)

BASE = "/home/ubuntu/frappe-bench/AI Reports/Financial Reports"


def _fetch(is_return: int):
	return frappe.db.sql(
		f"""
		select
			si.name as si, si.docstatus, si.posting_date, si.status,
			si.customer_name, si.discount_amount, si.base_discount_amount,
			si.currency as si_currency, si.conversion_rate, si.is_return,
			si.base_grand_total,
			sum(if({SO_COND}, sii.qty * (soi.rate - soi.net_rate), 0)) as correct_share,
			min(if({SO_COND}, so.currency, null)) as so_currency,
			group_concat(distinct if({SO_COND}, soi.parent, null)) as sos
		from `tabSales Invoice Item` sii
		join `tabSales Order Item` soi on soi.name = sii.so_detail
		join `tabSales Order` so on so.name = soi.parent
		join `tabSales Invoice` si on si.name = sii.parent
		where ifnull(sii.so_detail, '') != ''
		  and si.docstatus < 2
		  and ifnull(si.is_return, 0) = {is_return}
		  and ifnull(si.additional_discount_percentage, 0) = 0
		  and ifnull(si.is_cash_or_non_trade_discount, 0) = 0
		group by si.name
		having sum(if({SO_COND}, 1, 0)) > 0
		""",
		as_dict=1,
	)


def run(export: int = 0):
	sections = {}
	n_disc0_returns = 0
	for is_return, label in ((0, "INVOICES"), (1, "RETURNS (credit notes)")):
		over = []
		for r in _fetch(is_return):
			# copied-discount signature: actual discount exceeds the rows' share.
			# A return with disc ~0 at net rates is a fair mirror of its source, not a bug.
			if is_return and flt(r.discount_amount) <= TOL:
				n_disc0_returns += 1
				continue
			over_base = flt(r.base_discount_amount) - flt(r.correct_share) * flt(r.conversion_rate)
			r.update(over_base=over_base, curr_mismatch=r.si_currency != r.so_currency)
			if over_base <= TOL and flt(r.discount_amount) - flt(r.correct_share) <= TOL:
				continue
			over.append(r)
		sections[label] = over

	# split rounding noise (< MATERIALITY) out of the correction list
	noise = []
	for label, rows in sections.items():
		kept = [r for r in rows if r.over_base >= MATERIALITY]
		noise.extend(r for r in rows if r.over_base < MATERIALITY)
		sections[label] = kept

	if not any(sections.values()):
		print("No affected invoices found.")
		return

	so_names = sorted(
		{so for rows in sections.values() for r in rows for so in (r.sos or "").split(",") if so}
	)
	so_info = {
		d.name: d
		for d in frappe.get_all(
			"Sales Order",
			filters=[["name", "in", so_names]],
			fields=[
				"name", "customer_name", "transaction_date", "discount_amount",
				"base_discount_amount", "currency", "docstatus", "apply_discount_on",
				"base_grand_total", "billing_status", "per_billed",
			],
		)
	}

	grand = 0.0
	seen_si = set()
	multi_so = []
	for label, rows in sections.items():
		print(f"\n=== {label} ===")
		by_so = {}
		for r in rows:
			sos = [s for s in (r.sos or "").split(",") if s]
			if len(sos) > 1:
				multi_so.append(r.si)
			for so in sos:
				by_so.setdefault(so, []).append(r)
		for so in sorted(by_so):
			info = so_info.get(so, {})
			print(
				f"\n{so} (docstatus {info.get('docstatus')}) {info.get('customer_name')}"
				f" | SO disc {flt(info.get('discount_amount')):,.2f} {info.get('currency')}"
				f" | SO total {flt(info.get('base_grand_total')):,.2f} SAR"
				f" | billed {info.get('billing_status')} ({flt(info.get('per_billed')):.4f}%)"
			)
			so_total = 0.0
			for r in sorted(by_so[so], key=lambda x: x.posting_date or ""):
				state = {0: "DRAFT", 1: "submitted"}.get(r.docstatus, str(r.docstatus))
				flag = " [CURRENCY MISMATCH]" if r.curr_mismatch else ""
				print(
					f"    {r.si}  {r.posting_date}  {state:<9} {r.status or '':<12}"
					f" disc {flt(r.discount_amount):,.2f} {r.si_currency}"
					f" | correct {flt(r.correct_share):,.2f}"
					f" | OVER {r.over_base:,.2f} SAR{flag}"
				)
				so_total += r.over_base
				if r.si not in seen_si:
					seen_si.add(r.si)
					grand += r.over_base
			print(f"    SO total over-discount: {so_total:,.2f} SAR (net; x1.15 incl VAT)")

	n_so = len({so for rows in sections.values() for r in rows for so in (r.sos or "").split(",") if so})
	n_si = sum(len(rows) for rows in sections.values())
	tally = {}
	for so in {so for rows in sections.values() for r in rows for so in (r.sos or "").split(",") if so}:
		st = so_info.get(so, {}).get("billing_status") or "Unknown"
		tally[st] = tally.get(st, 0) + 1
	print("orders by SO billing status: " + ", ".join(f"{k}: {v}" for k, v in sorted(tally.items())))
	if multi_so:
		print(f"WARNING: invoice(s) spanning multiple discounted SOs, per-SO split approximate: {', '.join(multi_so)}")
	print(f"\n--- {n_so} order(s), {n_si} document(s). GRAND TOTAL over-discount: {grand:,.2f} SAR net ({grand * 1.15:,.2f} incl VAT)")
	if noise:
		print(f"rounding noise excluded (< {MATERIALITY:,.2f} SAR): {len(noise)} document(s), {sum(r.over_base for r in noise):,.2f} SAR total")
	if n_disc0_returns:
		print(f"{n_disc0_returns} return(s) with ~zero discount checked: fair mirrors of their source invoices, excluded")

	# self-check: the known verified case from AGENTS.md (SOJGBKSA3479 ~ 2,807.73 net)
	known = sum(
		r.over_base
		for rows in sections.values()
		for r in rows
		if "SOJGBKSA3479" in (r.sos or "")
	)
	if known:
		ok = abs(known - 2807.73) < 5
		print(f"self-check SOJGBKSA3479: computed {known:,.2f} vs known ~2,807.73 -> {'OK' if ok else 'MISMATCH, investigate'}")

	if export:
		_export(sections, so_info, grand)


def _export(sections, so_info, grand):
	import openpyxl
	from openpyxl.styles import Font
	from frappe.utils import nowdate

	wb = openpyxl.Workbook()
	wb.remove(wb.active)
	head = Font(bold=True)

	ws = wb.create_sheet("How to Correct")
	for i, line in enumerate([
		"Correction plan for Sales Invoices that copied the Sales Order's full additional discount (all created before the Dec-10-2026 prorate fix).",
		"Per line: issue a ZATCA Debit Note for the shortfall - accounting and ZATCA adjust together against the original invoice.",
		"",
		"1. Sales Invoice with is_debit_note = 1, Return Against = the original invoice (mandatory). ZATCA XML type 383 'Price adjustment or Additional charges'; BillingReference to the original is added automatically.",
		"2. One line item: same item code + income account as the original invoice's main line, qty 1, rate = 'Over-discount net (SAR)'. Copy the original's Cost Center and Project so divisional reports stay correct.",
		"3. Do NOT map the debit note from the Sales Order (leave so_detail empty) - the Dec-10 prorate fix would stamp a discount share onto it.",
		"4. Submit: GL posts automatically - Dr Accounts Receivable (total incl VAT) / Cr Revenue (net) / Cr VAT Output 2401 (15%). ZATCA clearance runs on submit as usual.",
		"5. To ABSORB instead (no collection from customer): create nothing - the original already stands in GL and ZATCA; document the write-off decision against this sheet.",
		"",
		"Fill 'Debit Note #' as notes are created. VAT assumed 15% standard - match the original invoice's tax template.",
	], 1):
		ws.cell(row=i, column=1, value=line)
	ws.column_dimensions["A"].width = 140

	ws = wb.create_sheet("Correction Lines")
	ws.append([
		"Sales Order", "Customer", "Original Invoice", "Invoice Date", "Invoice Status",
		"Actual Discount (SAR)", "Correct Share (SAR)", "Over-discount net (SAR)",
		"VAT 15% (SAR)", "Debit Note Total (SAR)", "ZATCA correction",
		"Accounting entries", "Debit Note #", "Notes",
	])
	for c in ws[1]:
		c.font = head
	seen = set()
	tot_net = 0.0
	for r in sorted(
		sections.get("INVOICES", []) + sections.get("RETURNS (credit notes)", []),
		key=lambda x: ((x.sos or ""), x.posting_date or ""),
	):
		if r.si in seen:
			continue
		seen.add(r.si)
		so = next((s for s in (r.sos or "").split(",") if s), "")
		info = so_info.get(so, {})
		net, vat, total = r.over_base, r.over_base * 0.15, r.over_base * 1.15
		tot_net += net
		if r.is_return:
			zatca, acc = f"REVIEW MANUALLY: return with copied discount vs {r.si}", ""
		else:
			zatca = f"Debit Note (383) - Return Against = {r.si}"
			acc = f"Dr AR {total:,.2f} / Cr Revenue {net:,.2f} / Cr VAT 2401 {vat:,.2f} (auto on submit)"
		note = "CN-2026-00063 was vs SI-00156, not this invoice" if r.si == "JGB-HVA-SI-2026-00238" else ""
		ws.append([
			so, info.get("customer_name"), r.si, r.posting_date, r.status,
			flt(r.base_discount_amount), flt(r.correct_share) * flt(r.conversion_rate),
			net, vat, total, zatca, acc, "", note,
		])
	ws.append([])
	ws.append(["TOTAL", "", "", "", "", "", "", tot_net, tot_net * 0.15, tot_net * 1.15])
	for c in ws[ws.max_row]:
		c.font = head
	for col, w in zip("ABCDEFGHIJKLMN", (16, 30, 20, 12, 14, 15, 15, 16, 13, 17, 36, 44, 14, 34)):
		ws.column_dimensions[col].width = w
	path = f"{BASE}/SO Discount Correction Plan {nowdate()}.xlsx"
	wb.save(path)
	print(f"Exported: {path}")
