import requests
import frappe
from frappe.utils import flt

INTEGRATION_SITE = "http://integration.site:8000"

def get_integration_headers():
    credentials = frappe.get_single("Integration Site API")
    api_key = credentials.api_key
    api_secret = credentials.api_secret

    if not api_key or not api_secret:
        raise RuntimeError("Integration Site API credentials are not configured.")

    return {
        "Authorization": f"token {api_key}:{api_secret}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

def call_integration_api(method, payload):
    url = f"{INTEGRATION_SITE}/api/method/{method}"
    try:
        headers = get_integration_headers()
        response = requests.post(
            url,
            json=payload,
            headers=headers,
            timeout=30,
        )
    except requests.RequestException:
        frappe.log_error(
            title="Bank Payment Scheduler - Integration Connection Error",
            message=frappe.get_traceback(),
        )
        return None
    except Exception:
        frappe.log_error(
            title="Bank Payment Scheduler - Integration Configuration Error",
            message=frappe.get_traceback(),
        )
        return None

    if not 200 <= response.status_code < 300:
        frappe.log_error(
            title="Bank Payment Scheduler - Integration API Error",
            message=(
                f"HTTP Status: {response.status_code}\n"
                f"Response: {response.text}"
            ),
        )
        return None

    try:
        result = response.json()
    except ValueError:
        frappe.log_error(
            title="Bank Payment Scheduler - Invalid Integration Response",
            message=response.text,
        )
        return None

    data = result.get("message")
    if not data:
        frappe.log_error(
            title="Bank Payment Scheduler - Empty Integration Response",
            message=frappe.as_json(result),
        )
        return None

    if not isinstance(data, dict):
        frappe.log_error(
            title="Bank Payment Scheduler - Invalid Integration Data",
            message=frappe.as_json(data),
        )
        return None

    if not data.get("success"):
        frappe.log_error(
            title="Bank Payment Scheduler - Integration Request Failed",
            message=frappe.as_json(data),
        )
        return None

    return data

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

def update_purchase_invoice_transaction(log):
    if not log.erp_document:
        return

    if log.erp_doctype != "Purchase Invoice":
        return

    if not log.transaction_id:
        return

    child_name = get_transaction_child_name(
        log.erp_document,
        log.transaction_id,
    )

    values = {
        "transaction_id": log.transaction_id,
        "transaction_date": log.transaction_date,
        "transaction_status": log.status,
        "otp_status": log.otp_status,
        "transaction_amount": flt(log.transaction_amount or 0),
        "beneficiary_account": log.beneficiary_account,
    }

    if child_name:
        frappe.db.set_value(
            "Purchase Invoice Child Table",
            child_name,
            values,
            update_modified=True,
        )
        frappe.logger().info(
            "Purchase Invoice transaction child row updated: "
            f"Invoice={log.erp_document}, "
            f"Transaction={log.transaction_id}, "
            f"Child={child_name}"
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
            log.erp_document,
            "Purchase Invoice",
            "custom_transaction_details",
        ),
    )[0][0] or 0

    child = frappe.get_doc(
        {
            "doctype": "Purchase Invoice Child Table",
            "parent": log.erp_document,
            "parenttype": "Purchase Invoice",
            "parentfield": "custom_transaction_details",
            "idx": last_idx + 1,
            "transaction_id": log.transaction_id,
            "transaction_date": log.transaction_date,
            "transaction_status": log.status,
            "otp_status": log.otp_status,
            "transaction_amount": flt(log.transaction_amount or 0),
            "beneficiary_account": log.beneficiary_account,
        }
    )

    child.insert(ignore_permissions=True)
    frappe.logger().info(
        "Purchase Invoice transaction child row created: "
        f"Invoice={log.erp_document}, "
        f"Transaction={log.transaction_id}, "
        f"Child={child.name}"
    )

def update_purchase_invoice_payment(invoice_name, payment_amount):
    invoice = frappe.get_doc(
        "Purchase Invoice",
        invoice_name,
    )
    current_amount_paid = flt(invoice.custom_amount_paid or 0)
    payment_amount = flt(payment_amount or 0)
    grand_total = flt(invoice.grand_total or 0)

    new_amount_paid = current_amount_paid + payment_amount
    if new_amount_paid > grand_total:
        new_amount_paid = grand_total

    invoice.db_set("custom_amount_paid", new_amount_paid)

    if new_amount_paid >= grand_total:
        payment_status = "Completed"
    else:
        payment_status = "Partially Paid"

    invoice.db_set("custom_bank_payment_status", payment_status)

    return {
        "amount_paid": new_amount_paid,
        "grand_total": grand_total,
        "outstanding_amount": flt(invoice.outstanding_amount),
        "payment_status": payment_status,
    }

def update_transaction_bank_details(log, response):
    changed = False

    if response.get("bank_request_id"):
        log.bank_request_id = response.get("bank_request_id")
        changed = True

    if response.get("bank_transaction_id"):
        log.bank_transaction_id = response.get("bank_transaction_id")
        changed = True

    if response.get("bank_response_code"):
        log.bank_response_code = response.get("bank_response_code")
        changed = True

    if response.get("bank_response_message"):
        log.bank_response_message = response.get("bank_response_message")
        changed = True

    return changed

def process_transaction_log(log):
    if not log.payment_request_id:
        frappe.log_error(
            title="Bank Payment Scheduler - Missing Payment Request",
            message=(
                f"Transaction Log: {log.name}\n"
                "payment_request_id is empty."
            ),
        )
        return

    response = call_integration_api(
        "integration.integration.api.payment.get_payment_status",
        {
            "payment_request": log.payment_request_id,
        },
    )

    if not response:
        return

    payment_status = response.get("payment_status")
    if not payment_status:
        frappe.log_error(
            title="Bank Payment Scheduler - Missing Payment Status",
            message=(
                f"Transaction Log: {log.name}\n"
                f"Response: {frappe.as_json(response)}"
            ),
        )
        return

    payment_status = str(payment_status).strip().upper()
    previous_status = str(log.status or "").strip().upper()

    update_transaction_bank_details(
        log,
        response,
    )

    if payment_status == "PENDING":
        log.status = "Pending"
        log.save(ignore_permissions=True)
        update_purchase_invoice_transaction(log)
        return

    if payment_status == "PROCESSING":
        log.status = "Processing"
        log.save(ignore_permissions=True)
        update_purchase_invoice_transaction(log)
        return

    if payment_status == "FAILED":
        log.status = "Failed"
        log.save(ignore_permissions=True)
        update_purchase_invoice_transaction(log)
        return

    if payment_status == "REJECTED":
        log.status = "Rejected"
        log.save(ignore_permissions=True)
        update_purchase_invoice_transaction(log)
        return

    if payment_status == "ERROR":
        log.status = "Error"
        log.save(ignore_permissions=True)
        update_purchase_invoice_transaction(log)
        return

    if payment_status == "NOT_FOUND":
        log.status = "Error"
        log.bank_response_message = (
            response.get("bank_response_message")
            or "Payment was not found in the Mock Bank."
        )
        log.save(ignore_permissions=True)
        update_purchase_invoice_transaction(log)
        return

    if payment_status == "COMPLETED":
        is_first_completion = previous_status != "COMPLETED"
        log.status = "Completed"
        log.save(ignore_permissions=True)
        update_purchase_invoice_transaction(log)

        if (
            is_first_completion
            and log.erp_doctype == "Purchase Invoice"
            and log.erp_document
        ):
            try:
                payment_result = update_purchase_invoice_payment(
                    log.erp_document,
                    log.transaction_amount,
                )
                frappe.logger().info(
                    "Bank payment completed: "
                    f"Transaction={log.name}, "
                    f"Invoice={log.erp_document}, "
                    f"Amount={log.transaction_amount}, "
                    f"Total Paid={payment_result['amount_paid']}, "
                    f"Grand Total={payment_result['grand_total']}, "
                    f"Status={payment_result['payment_status']}"
                )
            except Exception:
                frappe.log_error(
                    title=(
                        "Bank Payment Scheduler - "
                        "Purchase Invoice Update Failed"
                    ),
                    message=(
                        f"Transaction Log: {log.name}\n"
                        f"Purchase Invoice: {log.erp_document}\n"
                        f"Transaction Amount: "
                        f"{log.transaction_amount}\n\n"
                        f"{frappe.get_traceback()}"
                    ),
                )
        elif not is_first_completion and previous_status == "COMPLETED":
            frappe.logger().info(
                "Bank payment already completed; "
                "ERP payment amount update skipped: "
                f"Transaction={log.name}, "
                f"Payment Request={log.payment_request_id}"
            )
        return

    frappe.log_error(
        title="Bank Payment Scheduler - Unknown Payment Status",
        message=(
            f"Transaction Log: {log.name}\n"
            f"Payment Request: {log.payment_request_id}\n"
            f"Payment Status: {payment_status}\n"
            f"Response: {frappe.as_json(response)}"
        ),
    )

def update_payment_status():
    logs = frappe.get_all(
        "Bank Transaction Log",
        fields=[
            "name",
            "transaction_id",
            "payment_request_id",
            "erp_site",
            "erp_doctype",
            "erp_document",
            "transaction_date",
            "transaction_amount",
            "currency",
            "source_account",
            "beneficiary_account",
            "status",
            "otp_status",
            "otp_verified_at",
            "bank_request_id",
            "bank_transaction_id",
            "bank_response_code",
            "bank_response_message",
        ],
        order_by="transaction_date asc",
    )

    if not logs:
        frappe.logger().info("Bank Payment Scheduler: No transactions found.")
        return

    frappe.logger().info(f"Bank Payment Scheduler: {len(logs)} transaction(s) found.")

    successful = 0
    failed = 0

    for log_data in logs:
        try:
            log = frappe.get_doc(
                "Bank Transaction Log",
                log_data.name,
            )
            process_transaction_log(log)
            successful += 1
        except Exception:
            failed += 1
            frappe.log_error(
                title="Bank Payment Scheduler - Transaction Processing Error",
                message=(
                    f"Transaction Log: {log_data.name}\n"
                    f"Payment Request: {log_data.payment_request_id}\n\n"
                    f"{frappe.get_traceback()}"
                ),
            )
            continue

    frappe.logger().info(f"Bank Payment Scheduler finished: Processed={successful}, Errors={failed}")