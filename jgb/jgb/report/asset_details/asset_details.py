import frappe
from frappe import _


def execute(filters=None):
	filters = filters or {}
	return get_columns(), get_data(filters)


def get_columns():
	return [
		{"label": _("S.No"), "fieldname": "sno", "fieldtype": "Int", "width": 70},
		{
			"label": _("Asset"),
			"fieldname": "name",
			"fieldtype": "Link",
			"options": "Asset",
			"width": 150,
		},
		{"label": _("Asset Name"), "fieldname": "asset_name", "fieldtype": "Data", "width": 230},
		{
			"label": _("Item Code"),
			"fieldname": "item_code",
			"fieldtype": "Link",
			"options": "Item",
			"width": 150,
		},
		{"label": _("Item Name"), "fieldname": "item_name", "fieldtype": "Data", "width": 230},
		{
			"label": _("Asset Category"),
			"fieldname": "asset_category",
			"fieldtype": "Link",
			"options": "Asset Category",
			"width": 160,
		},
		{
			"label": _("Location"),
			"fieldname": "location",
			"fieldtype": "Link",
			"options": "Location",
			"width": 140,
		},
		{
			"label": _("Custodian"),
			"fieldname": "custodian",
			"fieldtype": "Link",
			"options": "Employee",
			"width": 150,
		},
		{
			"label": _("Purchase Invoice"),
			"fieldname": "purchase_invoice",
			"fieldtype": "Link",
			"options": "Purchase Invoice",
			"width": 150,
		},
		{
			"label": _("Net Purchase Amount"),
			"fieldname": "gross_purchase_amount",
			"fieldtype": "Currency",
			"width": 150,
		},
		{
			"label": _("Purchase Date"),
			"fieldname": "purchase_date",
			"fieldtype": "Date",
			"width": 110,
		},
		{
			"label": _("Depreciation Amount"),
			"fieldname": "depreciation_amount",
			"fieldtype": "Currency",
			"width": 150,
		},
		{
			"label": _("Depreciation Last Date"),
			"fieldname": "depreciation_last_date",
			"fieldtype": "Date",
			"width": 140,
		},
	]


def get_data(filters):
	conditions = ""
	values = {}

	if filters.get("asset_name"):
		conditions += " AND name = %(asset_name)s"
		values["asset_name"] = filters["asset_name"]

	if filters.get("item_code"):
		conditions += " AND item_code = %(item_code)s"
		values["item_code"] = filters["item_code"]

	if filters.get("item_name"):
		conditions += " AND item_name LIKE %(item_name)s"
		values["item_name"] = f"%{filters['item_name']}%"

	if filters.get("custodian"):
		conditions += " AND custodian = %(custodian)s"
		values["custodian"] = filters["custodian"]

	data = frappe.db.sql(
		f"""
		SELECT
			name, asset_name, item_code, item_name,
			asset_category, location, custodian,
			purchase_invoice, gross_purchase_amount, purchase_date
		FROM `tabAsset`
		WHERE 1 = 1 {conditions}
		ORDER BY name
		""",
		values,
		as_dict=1,
	)

	depreciation = get_last_depreciation([d.name for d in data])

	for idx, row in enumerate(data, start=1):
		row["sno"] = idx
		dep = depreciation.get(row["name"], {})
		row["depreciation_amount"] = dep.get("depreciation_amount")
		row["depreciation_last_date"] = dep.get("schedule_date")

	return data


def get_last_depreciation(asset_names):
	if not asset_names:
		return {}

	# Latest posted schedule row (journal_entry set) per asset;
	# rows ordered asc so the dict keeps the most recent one.
	rows = frappe.db.sql(
		"""
		SELECT ads.asset, ds.schedule_date, ds.depreciation_amount
		FROM `tabDepreciation Schedule` ds
		JOIN `tabAsset Depreciation Schedule` ads
			ON ads.name = ds.parent AND ads.docstatus = 1
		WHERE ads.asset IN %(assets)s AND IFNULL(ds.journal_entry, '') != ''
		ORDER BY ds.schedule_date
		""",
		{"assets": asset_names},
		as_dict=1,
	)

	return {r.asset: r for r in rows}
