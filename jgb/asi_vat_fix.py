import frappe

SERVER_SCRIPT_NAME = "ASI Sync VAT Split"
SERVER_SCRIPT = """
gross = frappe.utils.flt(doc.paid_amount)
if gross and doc.taxes and not frappe.utils.cint(doc.get("custom_is_historical_import")):
    rate = frappe.utils.flt(doc.taxes[0].rate)
    net = round(gross / (1 + rate / 100), 2)
    tax = round(gross - net, 2)
    if (
        abs(frappe.utils.flt(doc.total) - net) >= 0.01
        or abs(frappe.utils.flt(doc.total_taxes_and_charges) - tax) >= 0.01
    ):
        doc.total_adv = net
        doc.total = net
        doc.base_total = net
        doc.total_taxes_and_charges_adv = tax
        doc.total_taxes_and_charges = tax
        doc.grand_total_adv = gross
        doc.grand_total = gross
        t = doc.taxes[0]
        t.tax_amount = tax
        t.base_tax_amount = tax
        t.total = gross
        t.base_total = gross
        if doc.get("custom_item"):
            it = doc.custom_item[0]
            it.rate = net
            it.amount = net
            it.net_amount = net
            it.base_amount = net
        if doc.get("references"):
            doc.references[0].allocated_amount = gross
        if frappe.utils.flt(doc.total_so):
            doc.custom_advance_percentage = round(
                net / frappe.utils.flt(doc.total_so) * 100, 2
            )
""".strip()


OLD_BLOCK = """     paid_amount(frm){
        // Recalculate when paid_amount changes (gross incl. VAT)
        frm.events.recalc_advance_totals(frm);
    },
    total_adv(frm){
        // Recalculate when net advance amount changes
        frm.events.recalc_advance_totals(frm);
    },

    recalc_advance_totals(frm){
        // Derive tax rate from the taxes table (first row)
        let tax_rate = 0;
        if (frm.doc.taxes && frm.doc.taxes.length > 0) {
            tax_rate = flt(frm.doc.taxes[0].rate) || 0;
        }

        // paid_amount is gross (incl. VAT); total_adv is net (excl. VAT)
        let net_adv   = flt(frm.doc.total_adv)  || 0;
        let gross_adv = flt(frm.doc.paid_amount) || 0;

        if (net_adv && !gross_adv) {
            // User entered net — derive gross
            gross_adv = net_adv * (1 + tax_rate / 100);
            gross_adv = Math.round(gross_adv * 100) / 100;
            frm.set_value("paid_amount", gross_adv);
        } else if (gross_adv && !net_adv) {
            // User entered gross — derive net and set total_adv
            net_adv = tax_rate ? gross_adv / (1 + tax_rate / 100) : gross_adv;
            net_adv = Math.round(net_adv * 100) / 100;
            frm.set_value("total_adv", net_adv);
        } else if (!net_adv && !gross_adv) {
            return;
        }"""

NEW_BLOCK = """     paid_amount(frm){
        // Recalculate when paid_amount changes (gross incl. VAT)
        frm.events.recalc_advance_totals(frm, "gross");
    },
    total_adv(frm){
        // Recalculate when net advance amount changes
        frm.events.recalc_advance_totals(frm, "net");
    },

    recalc_advance_totals(frm, source){
        // Derive tax rate from the taxes table (first row)
        let tax_rate = 0;
        if (frm.doc.taxes && frm.doc.taxes.length > 0) {
            tax_rate = flt(frm.doc.taxes[0].rate) || 0;
        } else if (flt(frm.doc.paid_amount) || flt(frm.doc.total_adv)) {
            frappe.show_alert({
                message: __("No tax row — VAT will be 0. Create from the Sales Order (Create > Advance Sales Invoice)."),
                indicator: "orange",
            });
        }

        // paid_amount is gross (incl. VAT); total_adv is net (excl. VAT).
        // The field the user just edited (source) is the truth — the other is
        // ALWAYS re-derived, never trusted. Fixes stale-net dumping into VAT.
        let net_adv   = flt(frm.doc.total_adv)  || 0;
        let gross_adv = flt(frm.doc.paid_amount) || 0;

        if (source === "net" && net_adv) {
            // User edited net — derive gross
            gross_adv = Math.round(net_adv * (1 + tax_rate / 100) * 100) / 100;
            frm.doc.paid_amount = gross_adv;
            frm.refresh_field("paid_amount");
        } else if (gross_adv) {
            // User edited gross — ALWAYS re-derive net
            net_adv = tax_rate ? gross_adv / (1 + tax_rate / 100) : gross_adv;
            net_adv = Math.round(net_adv * 100) / 100;
            frm.doc.total_adv = net_adv;
            frm.refresh_field("total_adv");
        } else {
            return;
        }"""


@frappe.whitelist()
def apply_fix():
    # 1) Server Script: recompute net/VAT from paid_amount on every save
    if frappe.db.exists("Server Script", SERVER_SCRIPT_NAME):
        print(f"Server Script '{SERVER_SCRIPT_NAME}' already exists — skipping")
    else:
        frappe.get_doc(
            {
                "doctype": "Server Script",
                "name": SERVER_SCRIPT_NAME,
                "script_type": "DocType Event",
                "reference_doctype": "Advance Sales Invoice",
                "doctype_event": "Before Save",
                "disabled": 0,
                "script": SERVER_SCRIPT,
            }
        ).insert(ignore_permissions=True)
        print(f"Created Server Script '{SERVER_SCRIPT_NAME}'")

    # 2) Client Script: pass which field was edited; always re-derive the other
    cs = frappe.get_doc("Client Script", "Advance Sales Invoice")
    if NEW_BLOCK in cs.script:
        print("Client Script already patched — skipping")
    elif OLD_BLOCK in cs.script:
        cs.script = cs.script.replace(OLD_BLOCK, NEW_BLOCK)
        cs.save(ignore_permissions=True)
        print("Patched Client Script 'Advance Sales Invoice'")
    else:
        frappe.throw("OLD_BLOCK not found in Client Script — script changed?")

    frappe.db.commit()
    frappe.clear_cache()
    print("Done. Cache cleared.")


@frappe.whitelist()
def dry_run(name="ACC-PAY-2026-00450"):
    """Simulate the Server Script on a doc in memory — no save."""
    doc = frappe.get_doc("Advance Sales Invoice", name)
    before = {
        "total": doc.total,
        "tax": doc.total_taxes_and_charges,
        "grand": doc.grand_total,
    }
    gross = frappe.utils.flt(doc.paid_amount)
    rate = frappe.utils.flt(doc.taxes[0].rate) if doc.taxes else 0
    net = round(gross / (1 + rate / 100), 2)
    tax = round(gross - net, 2)
    print(f"{name}: BEFORE {before}")
    print(f"paid_amount={gross} rate={rate} -> AFTER net={net} tax={tax} grand={gross}")
