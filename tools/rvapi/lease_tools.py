"""MCP tool definitions for tools/rvapi/leases.py (lease household, tenants, invites, receipts, deposits, lease setup)."""
from . import leases

ID = {"type": ["integer", "string"]}
MONEY = {"type": ["number", "string"], "description": "Dollars, e.g. 1500 or 125.50"}
DATE = {"type": "string", "description": "YYYY-MM-DD"}
KEY = {"type": "string", "description": "Required. Any stable id for this one write (e.g. 'ck44240-lease226' or the "
                                        "source document id). A retry with the same key never makes a second record."}
CONFIRM = {"type": "boolean", "description": "Must be true to remove/delete."}
RECURRING = {"type": "object", "required": ["charge_account_id", "amount", "start_date"],
             "properties": {"charge_account_id": ID, "amount": MONEY, "description": {"type": "string"},
                            "day_due": {"type": "integer", "description": "1-31, default 1"},
                            "frequency_months": {"type": "integer", "description": "1 monthly (default), 12 yearly"},
                            "start_date": DATE, "end_date": DATE,
                            "prorate_move_in": {"type": "boolean", "description": "create_lease only"}}}

TOOLS = [
    {"name": "rentvine_lease_household",
     "description": "List, add, update or remove a lease's pets, vehicles, occupants (non-tenant household members) "
                    "or emergency contacts. Fields use Rentvine's names: vehicles {yearBuilt, make, model, color, "
                    "plateNumber, plateState}; emergency_contacts {name, relationship, phone, phone2, email, "
                    "fullAddress}; occupants {name, dateOfBirth}; pets {type, name, age, weight, color, gender, "
                    "hasShots, isTrained, isNeutered, isDeclawed, isEmotionalSupportAnimal, isServiceAnimal}. "
                    "add refuses a record that's already on the lease (same plate, same name ...). update sends only "
                    "the fields given. remove needs confirm=true. List first to get record ids.",
     "inputSchema": {"type": "object", "required": ["lease_id", "kind"],
                     "properties": {"lease_id": ID,
                                    "kind": {"type": "string", "enum": ["pets", "vehicles", "occupants",
                                                                        "emergency_contacts"]},
                                    "action": {"type": "string", "enum": ["list", "add", "update", "remove"]},
                                    "record_id": {**ID, "description": "For update/remove: the record's _id from list"},
                                    "fields": {"type": "object"},
                                    "allow_duplicate": {"type": "boolean"}, "confirm": CONFIRM}}},
    {"name": "rentvine_update_tenant_profile",
     "description": "Update a tenant contact's name, birth date, or ID document (type, number, issuing state, "
                    "expiration). Never writes a Social Security number: staff enter SSNs.",
     "inputSchema": {"type": "object", "required": ["contact_id"],
                     "properties": {"contact_id": ID, "name": {"type": "string"}, "birth_date": DATE,
                                    "id_type": {"type": ["string", "integer"],
                                                "description": "drivers_license, passport, state_id, military_id"},
                                    "id_number": {"type": "string"}, "id_issuing_location": {"type": "string",
                                                                                          "description": "e.g. NC"},
                                    "id_country": {"type": "string", "description": "e.g. US"},
                                    "id_expiration_date": DATE}}},
    {"name": "rentvine_lease_tenants",
     "description": "Tenants on a lease (lease_tenant_id, contact id, name, primary, move-in), or add/remove one. "
                    "add takes contact_id of an existing active tenant contact, or name + emails + phones to make "
                    "a new contact, plus move_in_date and idempotency_key. remove needs confirm=true.",
     "inputSchema": {"type": "object", "required": ["lease_id"],
                     "properties": {"lease_id": ID, "action": {"type": "string", "enum": ["list", "add", "remove"]},
                                    "contact_id": ID, "name": {"type": "string"},
                                    "emails": {"type": "array", "items": {"type": "string"}},
                                    "phones": {"type": "array", "items": {"type": "string"}},
                                    "move_in_date": DATE, "lease_tenant_id": ID, "idempotency_key": KEY,
                                    "confirm": CONFIRM}}},
    {"name": "rentvine_send_portal_invite",
     "description": "Send a Rentvine portal invitation to a tenant or owner contact. D&S invites confirmed emails "
                    "only: needs email_confirmed=true, and the email must already be on the contact.",
     "inputSchema": {"type": "object", "required": ["contact_id", "email", "email_confirmed"],
                     "properties": {"contact_id": ID, "email": {"type": "string"},
                                    "email_confirmed": {"type": "boolean"}}}},
    {"name": "rentvine_create_lease_charge",
     "description": "Post a one-time charge to a lease ledger (security deposit, admin fee, renewal fee ...). "
                    "Tenant notification is off unless notify_tenant=true. charge_account_id from the Rentvine "
                    "connector's list_charge_accounts (e.g. 2 = 2100 Security Deposit). Returns the charge's "
                    "transaction_id, which rentvine_record_lease_payment applies a receipt to.",
     "inputSchema": {"type": "object", "required": ["idempotency_key", "lease_id", "charge_account_id", "amount",
                                                    "date_posted", "description"],
                     "properties": {"idempotency_key": KEY, "lease_id": ID, "charge_account_id": ID, "amount": MONEY,
                                    "date_posted": DATE, "description": {"type": "string"},
                                    "notify_tenant": {"type": "boolean"}}}},
    {"name": "rentvine_update_lease_charge",
     "description": "Edit a lease charge: amount, description, date_posted or charge_account_id (only the fields "
                    "given change). Refuses a voided charge, or an amount below what's already been paid on it. "
                    "Returns the charge before and after.",
     "inputSchema": {"type": "object", "required": ["transaction_id"],
                     "properties": {"transaction_id": {**ID, "description": "The charge's transaction id"},
                                    "lease_id": {**ID, "description": "Optional check: the lease it must be on"},
                                    "amount": MONEY, "description": {"type": "string"}, "date_posted": DATE,
                                    "charge_account_id": ID}}},
    {"name": "rentvine_void_lease_charge",
     "description": "Void a lease charge posted in error (Rentvine keeps it in history as voided). Needs "
                    "confirm=true. Refuses a charge with any receipt applied: reallocate the receipt first.",
     "inputSchema": {"type": "object", "required": ["transaction_id", "confirm"],
                     "properties": {"transaction_id": {**ID, "description": "The charge's transaction id"},
                                    "lease_id": {**ID, "description": "Optional check: the lease it must be on"},
                                    "confirm": CONFIRM}}},
    {"name": "rentvine_record_lease_payment",
     "description": "Record a receipt (money received) on a lease, applied to specific charges (apply_to) or "
                    "oldest-first (apply_automatically). bank_account_id is the account the money went into: "
                    "security deposits go to the escrow/deposit account (1002 Client Deposits = 64), rent to the "
                    "rent account. Receipt email is off unless email_receipt=true. Any amount beyond apply_to is "
                    "held as a prepayment. The receipt then sits in Undeposited until rentvine_create_bank_deposit.",
     "inputSchema": {"type": "object", "required": ["idempotency_key", "lease_id", "amount", "date_posted",
                                                    "bank_account_id"],
                     "properties": {"idempotency_key": KEY, "lease_id": ID, "amount": MONEY, "date_posted": DATE,
                                    "bank_account_id": ID,
                                    "reference": {"type": "string", "description": "Check number, money order no."},
                                    "description": {"type": "string"},
                                    "lease_tenant_id": {**ID, "description": "Paying tenant; default the primary"},
                                    "apply_to": {"type": "array", "items": {
                                        "type": "object", "required": ["charge_transaction_id", "amount"],
                                        "properties": {"charge_transaction_id": ID, "amount": MONEY}}},
                                    "apply_automatically": {"type": "boolean"},
                                    "email_receipt": {"type": "boolean"}}}},
    {"name": "rentvine_list_undeposited",
     "description": "Receipts recorded into a bank account that aren't in a bank deposit yet (Banking > Record "
                    "Deposit): transaction id, date, amount, reference, lease.",
     "inputSchema": {"type": "object", "required": ["bank_account_id"], "properties": {"bank_account_id": ID}}},
    {"name": "rentvine_create_bank_deposit",
     "description": "Record one bank deposit made of undeposited receipts, e.g. one check covering 13 security "
                    "deposits. Checks every transaction is undeposited in that bank account and that amount (if "
                    "given) equals their total. Attach the check scan by passing its Rentvine file id in "
                    "attachment_file_ids (upload it first with rentvine_start_upload).",
     "inputSchema": {"type": "object", "required": ["idempotency_key", "bank_account_id", "date_deposited",
                                                    "transaction_ids"],
                     "properties": {"idempotency_key": KEY, "bank_account_id": ID, "date_deposited": DATE,
                                    "transaction_ids": {"type": "array", "items": ID}, "amount": MONEY,
                                    "deposit_number": {"type": "string"}, "description": {"type": "string"},
                                    "attachment_file_ids": {"type": "array", "items": ID}}}},
    {"name": "rentvine_get_deposit",
     "description": "One bank deposit with its transactions.",
     "inputSchema": {"type": "object", "required": ["deposit_id"], "properties": {"deposit_id": ID}}},
    {"name": "rentvine_recurring_charges",
     "description": "List, create, update or delete a lease's recurring charges (rent, HAP portion, pet rent, "
                    "utility fees). create needs idempotency_key. To end a charge, prefer update with end_date; "
                    "delete needs confirm=true.",
     "inputSchema": {"type": "object", "required": ["lease_id"],
                     "properties": {"lease_id": ID, "action": {"type": "string",
                                                               "enum": ["list", "create", "update", "delete"]},
                                    "recurring_charge_id": ID, "idempotency_key": KEY,
                                    **RECURRING["properties"], "confirm": CONFIRM}}},
    {"name": "rentvine_create_lease",
     "description": "Create a lease on a unit with its tenants (existing tenant contact ids), co-signers, recurring "
                    "charges, one-time move-in charges, pets, vehicles, occupants and emergency contacts. Portal "
                    "invites are NOT sent unless send_portal_invitations=true. late_fee_setting_id from the "
                    "Rentvine connector's list_late_fee_settings. Use dry_run=true first to see exactly what would "
                    "be sent; D&S reviews entered leases before invites go out.",
     "inputSchema": {"type": "object", "required": ["idempotency_key", "unit_id", "tenant_contact_ids",
                                                    "move_in_date", "start_date", "late_fee_setting_id"],
                     "properties": {"idempotency_key": KEY, "unit_id": ID,
                                    "tenant_contact_ids": {"type": "array", "items": ID},
                                    "cosigner_contact_ids": {"type": "array", "items": ID},
                                    "move_in_date": DATE, "start_date": DATE,
                                    "end_date": {**DATE, "description": "YYYY-MM-DD; omit for month-to-month"},
                                    "late_fee_setting_id": ID, "returned_payment_fee": MONEY,
                                    "past_due_notices": {"type": "boolean"}, "assigned_to_user_id": ID,
                                    "application_id": ID, "code": {"type": "string"},
                                    "renters_insurance_company": {"type": "string"},
                                    "renters_insurance_policy_number": {"type": "string"},
                                    "renters_insurance_expiration_date": DATE,
                                    "recurring_charges": {"type": "array", "items": RECURRING},
                                    "move_in_charges": {"type": "array", "items": {
                                        "type": "object", "required": ["charge_account_id", "amount"],
                                        "properties": {"charge_account_id": ID, "amount": MONEY,
                                                       "description": {"type": "string"}, "date_posted": DATE}}},
                                    "pets": {"type": "array", "items": {"type": "object"}},
                                    "vehicles": {"type": "array", "items": {"type": "object"}},
                                    "occupants": {"type": "array", "items": {"type": "object"}},
                                    "emergency_contacts": {"type": "array", "items": {"type": "object"}},
                                    "send_portal_invitations": {"type": "boolean"},
                                    "deactivate_listing": {"type": "boolean"}, "dry_run": {"type": "boolean"}}}},
    {"name": "rentvine_update_lease",
     "description": "Change a lease's dates and settings: start/end (renewals), move-in/move-out, notice date, "
                    "expected move-out, deposit refund due date, increase eligibility, late fee setting, returned "
                    "payment fee, past-due notices, statements, assigned user, code. Sends only what's given.",
     "inputSchema": {"type": "object", "required": ["lease_id"],
                     "properties": {"lease_id": ID, "start_date": DATE, "end_date": DATE, "move_in_date": DATE,
                                    "move_out_date": DATE, "notice_date": DATE, "expected_move_out_date": DATE,
                                    "deposit_refund_due_date": DATE, "increase_eligibility_date": DATE,
                                    "late_fee_setting_id": ID, "returned_payment_fee": MONEY,
                                    "past_due_notices": {"type": "boolean"}, "send_statements": {"type": "boolean"},
                                    "assigned_to_user_id": ID, "code": {"type": "string"}}}},
    {"name": "rentvine_update_lease_status",
     "description": "Set a lease's status (see list_lease_statuses) with notice / move-out / closed dates.",
     "inputSchema": {"type": "object", "required": ["lease_id", "lease_status_id"],
                     "properties": {"lease_id": ID, "lease_status_id": ID, "notice_date": DATE,
                                    "expected_move_out_date": DATE, "move_out_date": DATE,
                                    "deposit_refund_due_date": DATE, "closed_date": DATE,
                                    "closed_description": {"type": "string"}}}},
    {"name": "rentvine_rename_file",
     "description": "Rename a Rentvine file (fix a filename to the D&S naming rules). file_id from "
                    "list_attachments / search_files.",
     "inputSchema": {"type": "object", "required": ["file_id", "title"],
                     "properties": {"file_id": ID, "title": {"type": "string"}}}},
    {"name": "rentvine_save_custom_fields",
     "description": "Save custom field values on a property, unit, lease or contact (e.g. filter sizes, water "
                    "shutoff location from an inspection). values = {customFieldID: value}, all in one category. "
                    "Read the ids with rentvine_api_get /custom-fields/values/<objectTypeID>/<objectID>.",
     "inputSchema": {"type": "object", "required": ["object_type", "object_id", "custom_field_category_id", "values"],
                     "properties": {"object_type": {"type": ["integer", "string"],
                                                    "description": "6 property, 7 unit, 4 lease, 3 contact"},
                                    "object_id": ID, "custom_field_category_id": ID, "values": {"type": "object"}}}},
    {"name": "rentvine_api_get",
     "description": "Read any Rentvine manager API path (GET only), e.g. /leases/226/vehicles, "
                    "/leases/226/emergency-contacts, /tenants/770, /accounting/deposits/115, /leases/statuses. "
                    "SSNs, ID numbers and bank account numbers come back masked.",
     "inputSchema": {"type": "object", "required": ["path"],
                     "properties": {"path": {"type": "string"}, "params": {"type": "object"}}}},
]

NAMES = {t["name"] for t in TOOLS}


def call(name, a):
    if name == "rentvine_lease_household":
        return leases.household(a)
    if name == "rentvine_update_tenant_profile":
        return leases.update_tenant(a)
    if name == "rentvine_lease_tenants":
        action = str(a.get("action") or "list").lower()
        if action == "list":
            return {"lease_id": int(a["lease_id"]), "tenants": leases.lease_tenants(a.get("lease_id"))}
        if action == "add":
            return leases.add_lease_tenant(a)
        if action == "remove":
            return leases.remove_lease_tenant(a)
        raise ValueError("action must be list, add or remove")
    if name == "rentvine_send_portal_invite":
        return leases.portal_invite(a)
    if name == "rentvine_create_lease_charge":
        return leases.create_lease_charge(a)
    if name == "rentvine_update_lease_charge":
        return leases.update_lease_charge(a)
    if name == "rentvine_void_lease_charge":
        return leases.void_lease_charge(a)
    if name == "rentvine_record_lease_payment":
        return leases.record_lease_payment(a)
    if name == "rentvine_list_undeposited":
        return leases.list_undeposited(a.get("bank_account_id"))
    if name == "rentvine_create_bank_deposit":
        return leases.create_deposit(a)
    if name == "rentvine_get_deposit":
        return leases.get_deposit(a.get("deposit_id"))
    if name == "rentvine_recurring_charges":
        return leases.recurring_charges(a)
    if name == "rentvine_create_lease":
        return leases.create_lease(a)
    if name == "rentvine_update_lease":
        return leases.update_lease(a)
    if name == "rentvine_update_lease_status":
        return leases.update_lease_status(a)
    if name == "rentvine_rename_file":
        return leases.rename_file(a)
    if name == "rentvine_save_custom_fields":
        return leases.save_custom_fields(a)
    if name == "rentvine_api_get":
        return leases.api_get(a.get("path"), a.get("params"))
    raise ValueError("Unknown tool: %s" % name)
