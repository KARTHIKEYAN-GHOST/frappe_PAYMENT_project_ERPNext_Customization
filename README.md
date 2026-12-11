# ERPNext Customization for Bank Payment Integration

`erpnext_customization` is a Frappe application intended to extend ERPNext's Purchase Invoice payment workflow by communicating with a separate integration app that represents bank-side payment operations.

The codebase includes whitelisted payment methods, custom DocTypes for integration credentials and transaction logs, a Purchase Invoice child-table DocType, and scheduled transaction-status processing.

## Main components

- **Integration Site API** — stores the API key and API secret used to authenticate requests to the integration site.
- **Bank Transaction Log** — records transaction identifiers, dates, payment status, amounts, beneficiary/source account details, bank response data, OTP status, and the related ERPNext document.
- **Purchase Invoice Child Table** — stores transaction details associated with a Purchase Invoice, including transaction ID, status, OTP status, amount, and beneficiary account.
- **Payment API** — `erp_next_customization/api/payment.py` contains whitelisted methods to retrieve payment accounts, start a bank payment, and validate the OTP for a payment request.
- **Scheduler utilities** — `utils/scheduler.py` contains helpers to call the integration API, update transaction records and Purchase Invoice payment information, map response statuses, check OTP expiry, and process transaction logs.

## Technology

- Frappe Framework v16
- ERPNext
- Python
- Frappe DocTypes and whitelisted methods
- HTTP requests between the ERPNext site and the integration site
- Scheduled jobs configured through Frappe hooks

## Prerequisites

- A working Frappe v16 bench
- ERPNext installed on the target site
- The companion `frappe_PAYMENT_project_Integration` app available and configured
- API credentials and network connectivity between the two sites

## Install

```bash
cd /path/to/frappe-bench
bench get-app https://github.com/KARTHIKEYAN-GHOST/frappe_PAYMENT_project_ERPNext_Customization.git --branch version-16
bench --site your-site-name install-app erpnext_customization
bench --site your-site-name migrate
```

Install ERPNext and the integration app according to the deployment design. Replace the site name and branch with values matching your environment.

## Configuration

Create/configure the Integration Site API record with credentials for the integration site. Configure the corresponding bank/payment settings on the integration app. Keep API secrets out of source control and restrict access to credential-bearing DocTypes.

The payment flow depends on matching identifiers and status values between the two apps. Review the API methods and scheduler mapping functions before connecting to a real bank service.

## Development

```bash
cd /path/to/frappe-bench
bench start
```

The app repository includes pre-commit configuration and GitHub Actions workflows. From the app directory:

```bash
pre-commit install
```

## Important notes

- This repository contains application-side integration logic; it is not itself a bank API implementation.
- The companion integration app includes a mock-bank implementation. Do not interpret successful mock responses as proof of a real banking integration.
- Payment processing is security-sensitive. Review authentication, authorization, idempotency, request signing, amount validation, replay protection, OTP handling, audit logging, and failure/reversal behavior before production use.
- Confirm scheduler configuration and test the full cross-site flow in a non-production environment before processing real payments.
