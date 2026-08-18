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
            title="Bank Payment Scheduler - Integration Connection Error",
            message=frappe.get_traceback(),
        )
        return None

    if response.status_code != 200:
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

    if not data.get("success"):
        frappe.log_error(
            title="Bank Payment Scheduler - Integration Request Failed",
            message=frappe.as_json(data),
        )
        return None

    return data


def update_purchase_invoice_payment(invoice_name, payment_amount):

    invoice = frappe.get_doc(
        "Purchase Invoice",
        invoice_name,
    )

    current_amount_paid = flt(
        invoice.custom_amount_paid
    )

    new_amount_paid = current_amount_paid + flt(payment_amount)

    if new_amount_paid > flt(invoice.grand_total):
        new_amount_paid = flt(invoice.grand_total)

    invoice.db_set(
        "custom_amount_paid",
        new_amount_paid,
    )

    if new_amount_paid >= flt(invoice.grand_total):
        invoice.db_set(
            "custom_bank_payment_status",
            "Completed",
        )
    else:
        invoice.db_set(
            "custom_bank_payment_status",
            "Processing",
        )

    return {
        "amount_paid": new_amount_paid,
        "grand_total": flt(invoice.grand_total),
        "outstanding_amount": flt(invoice.outstanding_amount),
        "payment_status": (
            "Completed"
            if new_amount_paid >= flt(invoice.grand_total)
            else "Processing"
        ),
    }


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

    if log.otp_status != "Verified":
        return

    if log.status != "Processing":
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
            message=frappe.as_json(response),
        )
        return

    payment_status = str(payment_status).strip().upper()

    if response.get("bank_request_id"):
        log.bank_request_id = response.get("bank_request_id")

    if response.get("bank_transaction_id"):
        log.bank_transaction_id = response.get("bank_transaction_id")

    if response.get("bank_response_code"):
        log.bank_response_code = response.get("bank_response_code")

    if response.get("bank_response_message"):
        log.bank_response_message = response.get(
            "bank_response_message"
        )

    if payment_status == "PENDING":
        log.status = "Pending"

        log.save(ignore_permissions=True)

        return

    if payment_status == "PROCESSING":
        log.status = "Processing"

        log.save(ignore_permissions=True)

        return

    if payment_status == "FAILED":
        log.status = "Failed"

        log.save(ignore_permissions=True)

        return

    if payment_status == "REJECTED":
        log.status = "Rejected"

        log.save(ignore_permissions=True)

        return

    if payment_status == "ERROR":
        log.status = "Error"

        log.save(ignore_permissions=True)

        return

    if payment_status == "NOT_FOUND":
        log.status = "Error"

        log.bank_response_message = (
            response.get("bank_response_message")
            or "Payment was not found in the Mock Bank."
        )

        log.save(ignore_permissions=True)

        return

    if payment_status == "COMPLETED":

        log.status = "Completed"

        if response.get("processed_at"):
            log.processed_at = response.get("processed_at")

        log.save(ignore_permissions=True)

        if (
            log.erp_doctype == "Purchase Invoice"
            and log.erp_document
        ):
            payment_result = update_purchase_invoice_payment(
                log.erp_document,
                log.transaction_amount,
            )

            frappe.logger().info(
                (
                    f"Bank payment completed: "
                    f"Transaction={log.name}, "
                    f"Invoice={log.erp_document}, "
                    f"Amount={log.transaction_amount}, "
                    f"Total Paid={payment_result['amount_paid']}, "
                    f"Grand Total={payment_result['grand_total']}, "
                    f"Status={payment_result['payment_status']}"
                )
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
        filters={
            "otp_status": "Verified",
            "status": "Processing",
        },
        fields=[
            "name",
            "transaction_id",
            "payment_request_id",
            "erp_site",
            "erp_doctype",
            "erp_document",
            "transaction_amount",
            "currency",
            "source_account",
            "beneficiary_account",
            "status",
            "otp_status",
        ],
        order_by="transaction_date asc",
    )

    if not logs:
        return

    frappe.logger().info(
        f"Bank Payment Scheduler: {len(logs)} transaction(s) found."
    )

    for log_data in logs:

        try:
            log = frappe.get_doc(
                "Bank Transaction Log",
                log_data.name,
            )

            process_transaction_log(log)

        except Exception:
            frappe.log_error(
                title="Bank Payment Scheduler - Transaction Processing Error",
                message=(
                    f"Transaction Log: {log_data.name}\n"
                    f"Payment Request: "
                    f"{log_data.payment_request_id}\n\n"
                    f"{frappe.get_traceback()}"
                ),
            )

            continue