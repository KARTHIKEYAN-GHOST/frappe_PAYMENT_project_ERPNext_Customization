import requests
import frappe
from frappe.utils import flt, get_datetime, now_datetime

INTEGRATION_SITE = "http://integration.site:8000"

def get_integration_headers():
    credentials = frappe.get_single("Integration Site API")
    api_key = credentials.api_key
    api_secret = credentials.api_secret

    if not api_key or not api_secret:
        raise RuntimeError(
            "Integration Site API credentials are not configured."
        )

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
    if (
        log.erp_doctype != "Purchase Invoice"
        or not log.erp_document
        or not log.transaction_id):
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
            **values,
        }
    )

    child.insert(ignore_permissions=True)

def update_purchase_invoice_status( invoice_name, status, amount_paid=None):
    if not invoice_name:
        return

    invoice = frappe.get_doc(
        "Purchase Invoice",
        invoice_name,
    )

    if amount_paid is not None:
        invoice.db_set(
            "custom_amount_paid",
            flt(amount_paid),
            update_modified=True,
        )

    invoice.db_set(
        "custom_bank_payment_status",
        status,
        update_modified=True,
    )

def update_purchase_invoice_payment(invoice_name, payment_amount):
    invoice = frappe.get_doc(
        "Purchase Invoice",
        invoice_name,
    )
    current_amount_paid = flt(invoice.custom_amount_paid or 0)
    payment_amount = flt(payment_amount or 0)
    grand_total = flt(invoice.grand_total or 0)

    new_amount_paid = min(current_amount_paid + payment_amount, grand_total)

    payment_status = (
        "Completed"
        if new_amount_paid >= grand_total
        else "Partially Paid"
    )

    invoice.db_set(
        "custom_amount_paid",
        new_amount_paid,
        update_modified=True,
    )

    invoice.db_set(
        "custom_bank_payment_status",
        payment_status,
        update_modified=True,
    )

    return {
        "amount_paid": new_amount_paid,
        "grand_total": grand_total,
        "outstanding_amount": flt(
            invoice.outstanding_amount
        ),
        "payment_status": payment_status,
    }

def update_transaction_bank_details(log, response):
    if response.get("bank_request_id"):
        log.bank_request_id = (
            response.get("bank_request_id")
        )

    if response.get("bank_transaction_id"):
        log.bank_transaction_id = (
            response.get("bank_transaction_id")
        )

    if response.get("bank_response_code"):
        log.bank_response_code = (
            response.get("bank_response_code")
        )

    if response.get("bank_response_message"):
        log.bank_response_message = (
            response.get("bank_response_message")
        )

def map_otp_status(value):
    return {
        "PENDING": "Pending",
        "VERIFIED": "Verified",
        "FAILED": "Failed",
        "EXPIRED": "Expired",
    }.get(
        str(value or "").strip().upper()
    )

def map_payment_status(value):
    return {
        "INITIATED": "Initiated",
        "PROCESSING": "Processing",
        "PENDING": "Pending",
        "COMPLETED": "Completed",
        "FAILED": "Failed",
        "REJECTED": "Rejected",
        "ERROR": "Error",
        "EXPIRED": "Expired",
    }.get(
        str(value or "").strip().upper()
    )

def check_otp_expiry(log, response):
    otp_status = str(response.get("otp_status") or "").strip().upper()

    if otp_status == "EXPIRED":
        log.otp_status = "Expired"
        log.status = "Expired"

        log.save(
            ignore_permissions=True
        )

        update_purchase_invoice_status(
            log.erp_document,
            "Expired",
        )

        update_purchase_invoice_transaction(
            log
        )

        return True

    if otp_status != "PENDING":
        return False

    otp_expires_at = response.get(
        "otp_expires_at"
    )

    if not otp_expires_at:
        frappe.log_error(
            title="Bank Payment Scheduler - Missing OTP Expiry",
            message=(
                f"Transaction Log: {log.name}\n"
                f"Payment Request: "
                f"{log.payment_request_id}"
            ),
        )
        return False

    try:
        expiry_time = get_datetime(
            otp_expires_at
        )
    except Exception:
        frappe.log_error(
            title="Bank Payment Scheduler - Invalid OTP Expiry",
            message=(
                f"Transaction Log: {log.name}\n"
                f"Payment Request: "
                f"{log.payment_request_id}\n"
                f"otp_expires_at: "
                f"{otp_expires_at}\n\n"
                f"{frappe.get_traceback()}"
            ),
        )
        return False

    if now_datetime() >= expiry_time:
        log.otp_status = "Expired"
        log.status = "Expired"

        log.save(
            ignore_permissions=True
        )

        update_purchase_invoice_status(
            log.erp_document,
            "Expired",
        )

        update_purchase_invoice_transaction(
            log
        )

        return True

    return False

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

    if check_otp_expiry(
        log,
        response,
    ):
        return

    payment_status = str(
        response.get("payment_status") or ""
    ).strip().upper()

    if not payment_status:
        frappe.log_error(
            title="Bank Payment Scheduler - Missing Payment Status",
            message=(
                f"Transaction Log: {log.name}\n"
                f"Response: "
                f"{frappe.as_json(response)}"
            ),
        )
        return

    locked = frappe.db.sql(
        """
        SELECT name
        FROM `tabBank Transaction Log`
        WHERE name = %s
        FOR UPDATE
        """,
        log.name,
    )

    if not locked:
        return

    log.reload()

    previous_status = str(
        log.status or ""
    ).strip().upper()

    update_transaction_bank_details(
        log,
        response,
    )

    integration_otp_status = map_otp_status(
        response.get("otp_status")
    )

    if integration_otp_status:
        log.otp_status = (
            integration_otp_status
        )

    mapped_status = map_payment_status(
        payment_status
    )

    if payment_status == "NOT_FOUND":
        mapped_status = "Error"

    if not mapped_status:
        frappe.log_error(
            title="Bank Payment Scheduler - Unknown Payment Status",
            message=(
                f"Transaction Log: {log.name}\n"
                f"Payment Request: "
                f"{log.payment_request_id}\n"
                f"Payment Status: "
                f"{payment_status}\n"
                f"Response: "
                f"{frappe.as_json(response)}"
            ),
        )
        frappe.db.rollback()
        return

    log.status = mapped_status

    if payment_status == "NOT_FOUND":
        log.status = "Error"

        log.bank_response_message = (
            response.get(
                "bank_response_message"
            )
            or "Payment was not found in the Integration record."
        )

        log.save(
            ignore_permissions=True
        )

        update_purchase_invoice_status(
            log.erp_document,
            "Failed",
        )

        update_purchase_invoice_transaction(
            log
        )

        return

    if payment_status == "COMPLETED":
        if previous_status == "COMPLETED":
            frappe.db.rollback()
            return

        log.save(
            ignore_permissions=True
        )

        update_purchase_invoice_transaction(
            log
        )

        if (
            log.erp_doctype == "Purchase Invoice"
            and log.erp_document
        ):
            update_purchase_invoice_payment(
                log.erp_document,
                log.transaction_amount,
            )

        return

    log.save(ignore_permissions=True)

    if (
        log.erp_doctype == "Purchase Invoice"
        and log.erp_document
    ):
        if payment_status == "EXPIRED":
            update_purchase_invoice_status(
                log.erp_document,
                "Expired",
            )

        elif payment_status == "FAILED":
            update_purchase_invoice_status(
                log.erp_document,
                "Failed",
            )

        elif payment_status == "REJECTED":
            update_purchase_invoice_status(
                log.erp_document,
                "Rejected",
            )

        elif payment_status == "ERROR":
            update_purchase_invoice_status(
                log.erp_document,
                "Failed",
            )

        elif payment_status in (
            "INITIATED",
            "PENDING",
        ) and log.otp_status == "Pending":
            update_purchase_invoice_status(
                log.erp_document,
                "OTP Pending",
            )

        elif payment_status in (
            "INITIATED",
            "PENDING",
        ) and log.otp_status == "Verified":
            update_purchase_invoice_status(
                log.erp_document,
                "Processing",
            )

        elif payment_status == "PROCESSING":
            update_purchase_invoice_status(
                log.erp_document,
                "Processing",
            )

    update_purchase_invoice_transaction(
        log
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
        frappe.logger().info(
            "Bank Payment Scheduler: "
            "No transactions found."
        )
        return

    processed = 0
    failed = 0

    for log_data in logs:
        try:
            process_transaction_log(
                frappe.get_doc(
                    "Bank Transaction Log",
                    log_data.name,
                )
            )

            processed += 1

        except Exception:
            failed += 1
            frappe.db.rollback()
            frappe.log_error(
                title="Bank Payment Scheduler - Transaction Processing Error",
                message=(
                    f"Transaction Log: "
                    f"{log_data.name}\n"
                    f"Payment Request: "
                    f"{log_data.payment_request_id}\n\n"
                    f"{frappe.get_traceback()}"
                ),
            )

    frappe.logger().info(
        "Bank Payment Scheduler finished: "
        f"Processed={processed}, "
        f"Errors={failed}"
    )