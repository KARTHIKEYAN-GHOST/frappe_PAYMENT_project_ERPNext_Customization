import requests
import frappe
from frappe.utils import flt, now_datetime

INTEGRATION_SITE = "http://integration.site:8000"

def get_integration_headers():
    credentials = frappe.get_single("Integration Site API")
    api_key = credentials.api_key
    api_secret = credentials.api_secret
    if not api_key or not api_secret:
        frappe.throw("Integration API credentials are not configured.")
    return {
        "Authorization": f"token {api_key}:{api_secret}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

def call_integration_api(method, payload):
    url = f"{INTEGRATION_SITE}/api/method/{method}"
    try:
        response = requests.post(
            url,
            json=payload,
            headers=get_integration_headers(),
            timeout=30,
        )
    except requests.RequestException:
        frappe.log_error(
            title="Integration Connection Error",
            message=frappe.get_traceback(),
        )
        frappe.throw("Unable to connect to Integration site.")
    except Exception:
        frappe.log_error(
            title="Integration Configuration Error",
            message=frappe.get_traceback(),
        )
        frappe.throw("Unable to configure Integration site request.")

    if not 200 <= response.status_code < 300:
        frappe.log_error(
            title="Integration API Error",
            message=(
                f"HTTP Status: {response.status_code}\n"
                f"Response: {response.text}"
            ),
        )
        frappe.throw(f"Integration site returned HTTP {response.status_code}.")

    try:
        result = response.json()
    except ValueError:
        frappe.log_error(
            title="Invalid Integration Response",
            message=response.text,
        )
        frappe.throw("Integration site returned an invalid response.")

    data = result.get("message")

    if not data or not isinstance(data, dict):
        frappe.log_error(
            title="Invalid Integration API Response",
            message=frappe.as_json(result),
        )
        frappe.throw("Integration site returned an unexpected response.")

    if not data.get("success"):
        frappe.throw(data.get("message", "Integration request failed."))

    return data

def validate_source_account(source_account, purchase_invoice):
    account = frappe.db.get_value(
        "Bank Account",
        source_account,
        [
            "name",
            "account_name",
            "bank",
            "bank_account_no",
            "account",
            "company",
            "is_company_account",
            "disabled",
        ],
        as_dict=True,
    )

    if not account:
        frappe.throw("Selected company Bank Account does not exist.")

    if not account.is_company_account:
        frappe.throw("Selected source account is not a company Bank Account.")

    if account.company != purchase_invoice.company:
        frappe.throw("Selected company Bank Account does not belong to the Purchase Invoice company.")

    if account.disabled:
        frappe.throw("Selected company Bank Account is disabled.")

    if not account.bank_account_no:
        frappe.throw("Selected company Bank Account does not have a bank account number.")

    return account

def validate_beneficiary_account(beneficiary_account, purchase_invoice):
    account = frappe.db.get_value(
        "Bank Account",
        beneficiary_account,
        [
            "name",
            "account_name",
            "bank",
            "bank_account_no",
            "account",
            "party_type",
            "party",
            "is_company_account",
            "disabled",
        ],
        as_dict=True,
    )

    if not account:
        frappe.throw("Selected seller Bank Account does not exist.")

    if account.is_company_account:
        frappe.throw("Seller Bank Account cannot be a company Bank Account.")

    if account.party_type != "Supplier":
        frappe.throw("Selected beneficiary account must belong to a Supplier.")

    if account.party != purchase_invoice.supplier:
        frappe.throw("Selected seller Bank Account does not belong to the Purchase Invoice supplier.")

    if account.disabled:
        frappe.throw("Selected seller Bank Account is disabled.")

    if not account.bank_account_no:
        frappe.throw("Selected seller Bank Account does not have a bank account number.")

    return account

def get_transaction_child_name(invoice_name, transaction_id):
    if not invoice_name or not transaction_id:
        return None

    return frappe.db.get_value(
        "Purchase Invoice Child Table",
        {
            "parent": invoice_name,
            "parenttype": "Purchase Invoice",
            "parentfield": "custom_transaction_details",
            "transaction_id": transaction_id,
        },
        "name",
    )

def upsert_purchase_invoice_transaction(invoice_name, transaction_id, transaction_date, transaction_status, otp_status, transaction_amount, beneficiary_account):
    if not invoice_name or not transaction_id:
        return

    child_name = get_transaction_child_name(
        invoice_name,
        transaction_id,
    )

    values = {
        "transaction_id": transaction_id,
        "transaction_date": transaction_date,
        "transaction_status": transaction_status,
        "otp_status": otp_status,
        "transaction_amount": flt(transaction_amount or 0),
        "beneficiary_account": beneficiary_account,
    }

    if child_name:
        frappe.db.set_value(
            "Purchase Invoice Child Table",
            child_name,
            values,
            update_modified=True,
        )
        return

    last_idx = frappe.db.sql(
        """
        SELECT MAX(idx)
        FROM `tabPurchase Invoice Child Table`
        WHERE parent = %s
          AND parenttype = %s
          AND parentfield = %s
        """,
        (
            invoice_name,
            "Purchase Invoice",
            "custom_transaction_details",
        ),
    )[0][0] or 0

    child = frappe.get_doc(
        {
            "doctype": "Purchase Invoice Child Table",
            "parent": invoice_name,
            "parenttype": "Purchase Invoice",
            "parentfield": "custom_transaction_details",
            "idx": last_idx + 1,
            **values,
        }
    )

    child.insert(ignore_permissions=True)

@frappe.whitelist()
def get_payment_accounts(invoice):
    if not invoice:
        frappe.throw("Purchase Invoice is required.")

    purchase_invoice = frappe.get_doc(
        "Purchase Invoice",
        invoice,
    )

    if purchase_invoice.docstatus != 1:
        frappe.throw("Purchase Invoice must be submitted.")

    if not purchase_invoice.company:
        frappe.throw("Purchase Invoice does not have a company.")

    if not purchase_invoice.supplier:
        frappe.throw("Purchase Invoice does not have a supplier.")

    if purchase_invoice.custom_bank_payment_status in ("OTP Pending", "Processing", "Completed"):
        frappe.throw("A bank payment is already active for this Purchase Invoice.")

    company_bank_accounts = frappe.get_all(
        "Bank Account",
        filters={
            "is_company_account": 1,
            "company": purchase_invoice.company,
            "disabled": 0,
        },
        fields=[
            "name",
            "account_name",
            "bank",
            "bank_account_no",
            "account",
            "is_default",
            "company",
        ],
        order_by="is_default desc, account_name asc",
    )

    beneficiary_accounts = frappe.get_all(
        "Bank Account",
        filters={
            "is_company_account": 0,
            "party_type": "Supplier",
            "party": purchase_invoice.supplier,
            "disabled": 0,
        },
        fields=[
            "name",
            "account_name",
            "bank",
            "bank_account_no",
            "party_type",
            "party",
        ],
        order_by="account_name asc",
    )

    if not company_bank_accounts:
        frappe.throw("No active company Bank Accounts are configured for this company.")

    if not beneficiary_accounts:
        frappe.throw(f"No active Bank Accounts are configured for supplier {purchase_invoice.supplier}.")

    amount_paid = flt(purchase_invoice.custom_amount_paid or 0)
    outstanding_amount = flt(purchase_invoice.outstanding_amount or 0)

    return {
        "company": purchase_invoice.company,
        "supplier": purchase_invoice.supplier,
        "bank_accounts": company_bank_accounts,
        "beneficiary_accounts": beneficiary_accounts,
        "amount_paid": amount_paid,
        "outstanding_amount": outstanding_amount,
        "currency": purchase_invoice.currency,
    }

@frappe.whitelist()
def start_bank_payment(invoice, amount, source_account, beneficiary_account):
    if not invoice:
        frappe.throw("Purchase Invoice is required.")

    if not source_account:
        frappe.throw("Company bank account is required.")

    if not beneficiary_account:
        frappe.throw("Seller bank account is required.")

    if amount is None or amount == "":
        frappe.throw("Payment amount is required.")

    try:
        amount = flt(amount)
    except (TypeError, ValueError):
        frappe.throw("Payment amount must be a valid number.")

    if amount <= 0:
        frappe.throw("Payment amount must be greater than zero.")

    purchase_invoice = frappe.get_doc(
        "Purchase Invoice",
        invoice,
    )

    if purchase_invoice.docstatus != 1:
        frappe.throw("Bank payment can only be initiated for a submitted Purchase Invoice.")

    if purchase_invoice.custom_bank_payment_status in ("OTP Pending", "Processing", "Completed"):
        frappe.throw("A bank payment is already active for this Purchase Invoice.")

    outstanding_amount = flt(purchase_invoice.outstanding_amount or 0)

    amount_paid = flt(purchase_invoice.custom_amount_paid or 0)

    remaining_amount = max(outstanding_amount - amount_paid, 0)

    if remaining_amount <= 0:
        frappe.throw("The Purchase Invoice has already received the required payment amount.")

    if amount > remaining_amount:
        frappe.throw(f"Payment amount cannot exceed the remaining payment amount of {purchase_invoice.currency} {remaining_amount:.2f}.")

    source_account_doc = validate_source_account(
        source_account,
        purchase_invoice,
    )

    beneficiary_account_doc = validate_beneficiary_account(
        beneficiary_account,
        purchase_invoice,
    )

    request_id = frappe.generate_hash(length=10)

    payload = {
        "request_id": request_id,
        "erp_site": frappe.local.site,
        "erp_doctype": "Purchase Invoice",
        "erp_document_name": purchase_invoice.name,
        "amount": amount,
        "currency": purchase_invoice.currency,
        "source_account": source_account_doc.bank_account_no,
        "beneficiary_account": beneficiary_account_doc.bank_account_no,
        "mode_of_payment": "IMPS",
    }

    data = call_integration_api(
        "integration.integration.api.payment.create_payment_request",
        payload,
    )

    transaction_log = frappe.get_doc(
        {
            "doctype": "Bank Transaction Log",
            "transaction_id": request_id,
            "transaction_date": now_datetime(),
            "status": "Initiated",
            "payment_request_id": data.get("request_id"),
            "erp_site": frappe.local.site,
            "erp_doctype": "Purchase Invoice",
            "erp_document": purchase_invoice.name,
            "invoice_amount": purchase_invoice.grand_total,
            "transaction_amount": amount,
            "currency": purchase_invoice.currency,
            "source_account": source_account,
            "beneficiary_account": beneficiary_account,
            "mode_of_payment": "IMPS",
            "otp_status": "Pending",
        }
    )

    transaction_log.insert(ignore_permissions=True)

    upsert_purchase_invoice_transaction(
        invoice_name=purchase_invoice.name,
        transaction_id=request_id,
        transaction_date=transaction_log.transaction_date,
        transaction_status="Initiated",
        otp_status="Pending",
        transaction_amount=amount,
        beneficiary_account=beneficiary_account,
    )

    purchase_invoice.db_set("custom_bank_payment_status", "OTP Pending", update_modified=True)

    purchase_invoice.db_set("custom_integration_request_id", data.get("request_id"), update_modified=True)

    return {
        "success": True,
        "request_id": data.get("request_id"),
        "otp": data.get("otp"),
        "otp_expires_at": data.get("otp_expires_at"),
        "payment_status": data.get("payment_status"),
        "source_account": source_account,
        "source_account_number": source_account_doc.bank_account_no,
        "beneficiary_account": beneficiary_account,
        "beneficiary_account_number": beneficiary_account_doc.bank_account_no,
        "transaction_log": transaction_log.name,
    }

@frappe.whitelist()
def validate_bank_payment_otp(invoice, payment_request, otp, transaction_log, source_account, beneficiary_account):
    if not invoice:
        frappe.throw("Purchase Invoice is required.")

    if not payment_request:
        frappe.throw("Payment request is required.")

    if not otp:
        frappe.throw("OTP is required.")

    if not transaction_log:
        frappe.throw("Transaction log is required.")

    if not source_account:
        frappe.throw("Company bank account is required.")

    if not beneficiary_account:
        frappe.throw("Seller bank account is required.")

    purchase_invoice = frappe.get_doc(
        "Purchase Invoice",
        invoice,
    )

    if purchase_invoice.docstatus != 1:
        frappe.throw("Purchase Invoice must be submitted.")

    if purchase_invoice.custom_bank_payment_status == "Completed":
        frappe.throw("Bank payment has already been completed for this Purchase Invoice.")

    log = frappe.get_doc(
        "Bank Transaction Log",
        transaction_log,
    )

    if log.erp_document != purchase_invoice.name:
        frappe.throw("Transaction log does not belong to this Purchase Invoice.")

    if log.payment_request_id != payment_request:
        frappe.throw("Payment request does not match the transaction log.")

    if log.source_account != source_account:
        frappe.throw("Selected source account does not match the transaction log.")

    if log.beneficiary_account != beneficiary_account:
        frappe.throw("Selected seller Bank Account does not match the transaction log.")

    validate_source_account(source_account, purchase_invoice)

    validate_beneficiary_account(beneficiary_account, purchase_invoice)

    otp_data = call_integration_api(
        "integration.integration.api.payment.validate_otp",
        {
            "payment_request": payment_request,
            "otp": str(otp),
        },
    )

    if (
        str(otp_data.get("otp_status") or "").strip().upper() != "VERIFIED"):
        frappe.throw("OTP was not successfully verified.")

    log.otp_status = otp_data.get("otp_status")
    log.otp_verified_at = otp_data.get("otp_verified_at")
    log.status = "Initiated"
    log.save(ignore_permissions=True)

    upsert_purchase_invoice_transaction(
        invoice_name=purchase_invoice.name,
        transaction_id=log.transaction_id,
        transaction_date=log.transaction_date,
        transaction_status=log.status,
        otp_status=log.otp_status,
        transaction_amount=log.transaction_amount,
        beneficiary_account=log.beneficiary_account,
    )

    purchase_invoice.db_set("custom_bank_payment_status", "Processing", update_modified=True)

    frappe.logger().info(f"OTP verified. Payment execution deferred to Integration scheduler. Transaction={log.name}, Payment Request={payment_request}")

    return {
        "success": True,
        "request_id": otp_data.get("request_id"),
        "otp_status": otp_data.get("otp_status"),
        "payment_status": otp_data.get("payment_status"),
        "otp_verified_at": otp_data.get("otp_verified_at"),
        "transaction_log": log.name,
        "bank_payment_started": False,
        "message": ("OTP verified successfully. Payment request is queued for processing."),
    }