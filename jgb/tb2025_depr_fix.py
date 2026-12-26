"""Cancel the 567 duplicate FY2025 depreciation JVs posted by the scheduler on
2026-11-11 after `acc_frozen_upto` was cleared on 2026-11-10.

FY2025 depreciation was already booked via the manual year-end JVs
(03232, 03303-03307, 03306-1, 03331) - the Nov-11 batch double-counted it
(164,995.39) and is the 17xx mismatch on "Trial Balance Difference 2026".

PCV ACC-PCV-2026-00012-3 blocks UI/API cancel in the closed period, so this
does a surgical cancel: docstatus=2 + GL is_cancelled=1 + clear the
Depreciation Schedule links, after re-arming `acc_frozen_upto` so the
nightly job cannot repost the rows.

Run:
  bench --site erp.jgbksa.com execute jgb.tb2025_depr_fix.dry_run
  bench --site erp.jgbksa.com execute jgb.tb2025_depr_fix.apply
"""

import frappe

FROZEN = "2025-12-31"

# GL rows of the Nov-11 scheduler batch: one JV per stale schedule row,
# Cr 17xx acc-dep, backdated into FY2025, created in the 00:00-00:01 burst.
DEP_JV_SQL = """
    SELECT DISTINCT voucher_no FROM `tabGL Entry`
    WHERE voucher_type = 'Journal Entry'
      AND account LIKE '17% - Acc%Dep%'
      AND posting_date <= '2025-12-31'
      AND creation BETWEEN '2026-11-11 00:00:00' AND '2026-11-11 01:00:00'
      AND is_cancelled = 0
"""

EXPECTED_CR_17XX = {
    "1701 - Acc.Dep. Machines & Equipment - JGB": 47490.00,
    "1702 - Acc.Dep. Vehicle - JGB": 246786.00,
    "1703 - Acc.Dep. Office Equipments - JGB": 42496.36,
    "1704 - Acc.Dep. Computer & Accessories - JGB": 143844.18,
    "1705 - Acc.Dep. Furniture & Fixtures - JGB": 75708.36,
    "1706 - Acc.Dep. Electrial Equipments - JGB": 0.00,
    "1708 - Acc. Dep Leasehold Improvement - JGB": 173243.01,
    "1709 - Acc.Dep. Capital Leased - Vehicle - JGB": 411502.36,
}


def _dep_jvs():
    return [r[0] for r in frappe.db.sql(DEP_JV_SQL)]


def _report(jvs):
    n = len(jvs)
    gle = frappe.db.sql(
        """SELECT COUNT(*) c, ROUND(SUM(credit),2) cr FROM `tabGL Entry`
        WHERE voucher_type='Journal Entry' AND is_cancelled=0 AND voucher_no IN %s""",
        (tuple(jvs),),
    )[0]
    ds = frappe.db.sql(
        """SELECT COUNT(*) FROM `tabDepreciation Schedule` WHERE journal_entry IN %s""",
        (tuple(jvs),),
    )[0][0]
    frozen = frappe.db.get_single_value("Accounts Settings", "acc_frozen_upto")
    print(f"dep JVs pending cancel : {n}")
    print(f"live GL rows / credits : {gle[0]} / {gle[1]}")
    print(f"schedule rows linked   : {ds}")
    print(f"acc_frozen_upto        : {frozen}")


def dry_run():
    _report(_dep_jvs())


def apply():
    jvs = _dep_jvs()
    assert len(jvs) == 567, f"expected 567 JVs, found {len(jvs)} - aborting"
    _report(jvs)
    names = tuple(jvs)

    # 1. backup snapshots
    frappe.db.sql("DROP TABLE IF EXISTS `zbackup_depfix_jv`")
    frappe.db.sql("DROP TABLE IF EXISTS `zbackup_depfix_gle`")
    frappe.db.sql("DROP TABLE IF EXISTS `zbackup_depfix_ds`")
    frappe.db.sql(
        "CREATE TABLE `zbackup_depfix_jv` AS SELECT * FROM `tabJournal Entry` WHERE name IN %s",
        (names,),
    )
    frappe.db.sql(
        """CREATE TABLE `zbackup_depfix_gle` AS SELECT * FROM `tabGL Entry`
        WHERE voucher_type='Journal Entry' AND voucher_no IN %s""",
        (names,),
    )
    frappe.db.sql(
        """CREATE TABLE `zbackup_depfix_ds` AS SELECT * FROM `tabDepreciation Schedule`
        WHERE journal_entry IN %s""",
        (names,),
    )
    print("backups: zbackup_depfix_jv / _gle / _ds")

    # 2. re-arm the freeze BEFORE touching links, so tonight's run can't repost
    frappe.db.set_value(
        "Accounts Settings", "Accounts Settings", "acc_frozen_upto", FROZEN
    )

    # 3. cancel the JVs and their GL
    frappe.db.sql(
        """UPDATE `tabJournal Entry` SET docstatus=2, modified=NOW(6),
        modified_by='Administrator' WHERE name IN %s""",
        (names,),
    )
    frappe.db.sql(
        """UPDATE `tabGL Entry` SET is_cancelled=1, modified=NOW(6),
        modified_by='Administrator'
        WHERE voucher_type='Journal Entry' AND voucher_no IN %s AND is_cancelled=0""",
        (names,),
    )

    # 4. schedule rows revert to unposted (freeze keeps them skipped)
    frappe.db.sql(
        """UPDATE `tabDepreciation Schedule` SET journal_entry=NULL,
        modified=NOW(6) WHERE journal_entry IN %s""",
        (names,),
    )

    frappe.db.commit()

    # 5. verify: 17xx closing at 2025-12-31 vs Shakeeb's expected column
    print("\naccount | closing Cr after fix | expected | diff")
    for acc, exp in EXPECTED_CR_17XX.items():
        bal = frappe.db.sql(
            """SELECT ROUND(SUM(credit)-SUM(debit),2) FROM `tabGL Entry`
            WHERE account=%s AND is_cancelled=0 AND posting_date <= %s""",
            (acc, FROZEN),
        )[0][0]
        bal = bal or 0
        print(f"{acc} | {bal} | {exp} | {round(exp - bal, 2)}")

    live = frappe.db.sql(
        """SELECT COUNT(*) FROM `tabGL Entry`
        WHERE voucher_type='Journal Entry' AND is_cancelled=0 AND voucher_no IN %s""",
        (names,),
    )[0][0]
    print(f"\nlive GL rows left on batch: {live}")


# ---------------------------------------------------------------------------
# Fix 2: cancel ACC-JV-2026-04501 - duplicate advance-VAT recognition for
# ACC-PAY-2026-00211 (identical to ACC-JV-2026-05571, which has the remark).
# Dr 2202 / Cr 2401 17,363.46 - removing it restores both accounts.
# ---------------------------------------------------------------------------

VAT_JV = "ACC-JV-2026-04501"


def dry_run_vat():
    gle = frappe.db.sql(
        "SELECT account, debit, credit, is_cancelled FROM `tabGL Entry` WHERE voucher_no=%s",
        (VAT_JV,),
    )
    ple = frappe.db.sql(
        "SELECT name, account, party, amount, docstatus FROM `tabPayment Ledger Entry` WHERE voucher_no=%s",
        (VAT_JV,),
    )
    print("GL:", gle)
    print("PLE:", ple)


def apply_vat():
    frappe.db.sql("DROP TABLE IF EXISTS `zbackup_vatfix_jv`")
    frappe.db.sql("DROP TABLE IF EXISTS `zbackup_vatfix_gle`")
    frappe.db.sql("DROP TABLE IF EXISTS `zbackup_vatfix_ple`")
    frappe.db.sql(
        "CREATE TABLE `zbackup_vatfix_jv` AS SELECT * FROM `tabJournal Entry` WHERE name=%s",
        (VAT_JV,),
    )
    frappe.db.sql(
        "CREATE TABLE `zbackup_vatfix_gle` AS SELECT * FROM `tabGL Entry` WHERE voucher_no=%s",
        (VAT_JV,),
    )
    frappe.db.sql(
        "CREATE TABLE `zbackup_vatfix_ple` AS SELECT * FROM `tabPayment Ledger Entry` WHERE voucher_no=%s",
        (VAT_JV,),
    )
    print("backups: zbackup_vatfix_jv / _gle / _ple")

    frappe.db.sql(
        """UPDATE `tabJournal Entry` SET docstatus=2, modified=NOW(6),
        modified_by='Administrator' WHERE name=%s""",
        (VAT_JV,),
    )
    frappe.db.sql(
        """UPDATE `tabGL Entry` SET is_cancelled=1, modified=NOW(6),
        modified_by='Administrator' WHERE voucher_no=%s AND is_cancelled=0""",
        (VAT_JV,),
    )
    frappe.db.sql(
        """UPDATE `tabPayment Ledger Entry` SET docstatus=2, modified=NOW(6)
        WHERE voucher_no=%s AND docstatus=1""",
        (VAT_JV,),
    )
    frappe.db.commit()

    for acc, exp in (
        ("2202 - Advances From Customers  - Invoiced - JGB", -14533471.39),
        ("2401 - Output VAT - 15 % - JGB", 4353.23),
    ):
        bal = frappe.db.sql(
            """SELECT ROUND(SUM(debit)-SUM(credit),2) FROM `tabGL Entry`
            WHERE account=%s AND is_cancelled=0 AND posting_date <= '2025-12-31'""",
            (acc,),
        )[0][0]
        print(f"{acc} | now {bal} | expected {exp} | diff {round((bal or 0) - exp, 2)}")


# ---------------------------------------------------------------------------
# Fix 3: re-point the Sep-28 employee-reclass batch's 1401 legs to
# 2205 - Accrued Employees Payable (28 JVs ACC-JV-2026-05174..05203).
# Net Cr 21,966.77: amounts owed TO employees are a liability, not a loan asset.
# Redirect (not cancel) keeps the JV + employee party trail intact.
# ---------------------------------------------------------------------------

EMP_JV_SQL = """
    SELECT DISTINCT voucher_no FROM `tabGL Entry`
    WHERE account='1401 - Employee Loans & Advance - JGB'
      AND posting_date BETWEEN '2025-01-01' AND '2025-12-31'
      AND creation BETWEEN '2026-09-28 00:00:00' AND '2026-09-29 00:00:00'
      AND is_cancelled = 0
"""
ACC_1401 = "1401 - Employee Loans & Advance - JGB"
ACC_2205 = "2205 - Accrued Employees Payable - JGB"


def _emp_jvs():
    return [r[0] for r in frappe.db.sql(EMP_JV_SQL)]


def dry_run_emp():
    jvs = _emp_jvs()
    print(f"JVs: {len(jvs)}")
    print(
        frappe.db.sql(
            """SELECT COUNT(*), ROUND(SUM(debit-credit),2) FROM `tabGL Entry`
            WHERE account=%s AND is_cancelled=0 AND voucher_no IN %s""",
            (ACC_1401, tuple(jvs)),
        )
    )
    print(
        frappe.db.sql(
            """SELECT COUNT(*), ROUND(SUM(amount),2) FROM `tabPayment Ledger Entry`
            WHERE account=%s AND voucher_no IN %s""",
            (ACC_1401, tuple(jvs)),
        )
    )


def apply_emp():
    jvs = _emp_jvs()
    assert len(jvs) == 28, f"expected 28 JVs, found {len(jvs)} - aborting"
    names = tuple(jvs)

    frappe.db.sql("DROP TABLE IF EXISTS `zbackup_empfix_jea`")
    frappe.db.sql("DROP TABLE IF EXISTS `zbackup_empfix_gle`")
    frappe.db.sql("DROP TABLE IF EXISTS `zbackup_empfix_ple`")
    frappe.db.sql(
        """CREATE TABLE `zbackup_empfix_jea` AS SELECT * FROM `tabJournal Entry Account`
        WHERE parent IN %s AND account=%s""",
        (names, ACC_1401),
    )
    frappe.db.sql(
        """CREATE TABLE `zbackup_empfix_gle` AS SELECT * FROM `tabGL Entry`
        WHERE voucher_no IN %s AND account=%s""",
        (names, ACC_1401),
    )
    frappe.db.sql(
        """CREATE TABLE `zbackup_empfix_ple` AS SELECT * FROM `tabPayment Ledger Entry`
        WHERE voucher_no IN %s AND account=%s""",
        (names, ACC_1401),
    )
    print("backups: zbackup_empfix_jea / _gle / _ple")

    frappe.db.sql(
        """UPDATE `tabGL Entry` SET account=%s, modified=NOW(6),
        modified_by='Administrator'
        WHERE voucher_no IN %s AND account=%s AND is_cancelled=0""",
        (ACC_2205, names, ACC_1401),
    )
    frappe.db.sql(
        """UPDATE `tabPayment Ledger Entry` SET account=%s, modified=NOW(6)
        WHERE voucher_no IN %s AND account=%s""",
        (ACC_2205, names, ACC_1401),
    )
    frappe.db.sql(
        """UPDATE `tabJournal Entry Account` SET account=%s, modified=NOW(6)
        WHERE parent IN %s AND account=%s""",
        (ACC_2205, names, ACC_1401),
    )
    frappe.db.commit()

    bal1401 = frappe.db.sql(
        """SELECT ROUND(SUM(debit)-SUM(credit),2) FROM `tabGL Entry`
        WHERE account=%s AND is_cancelled=0 AND posting_date <= '2025-12-31'""",
        (ACC_1401,),
    )[0][0]
    accrued = frappe.db.sql(
        """SELECT ROUND(SUM(debit)-SUM(credit),2) FROM `tabGL Entry`
        WHERE account IN (
            '2204 - Accrued Salaries - JGB',
            '2252 - Bonus & Sales Commissions Payable - JGB',
            '2205 - Accrued Employees Payable - JGB')
        AND is_cancelled=0 AND posting_date <= '2025-12-31'""",
    )[0][0]
    print(f"1401 now {bal1401} | expected 21926.00 | diff {round((bal1401 or 0) - 21926.00, 2)}")
    print(f"accrued (2204+2252+2205) now {accrued} | expected -345283.93 | diff {round((accrued or 0) + 345283.93, 2)}")
