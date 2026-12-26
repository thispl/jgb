# Asset: "Custodian Name" read-only field fetched from custodian.employee_name

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
	create_custom_fields(
		{
			"Asset": [
				{
					"fieldname": "custom_custodian_name",
					"fieldtype": "Data",
					"label": "Custodian Name",
					"insert_after": "custodian",
					"fetch_from": "custodian.employee_name",
					"read_only": 1,
				},
			],
		}
	)

	# fetch_from only fills on save; backfill existing rows
	frappe.db.sql(
		"""
		UPDATE `tabAsset` a
		JOIN `tabEmployee` e ON e.name = a.custodian
		SET a.custom_custodian_name = e.employee_name
		WHERE IFNULL(a.custodian, '') != ''
		"""
	)
