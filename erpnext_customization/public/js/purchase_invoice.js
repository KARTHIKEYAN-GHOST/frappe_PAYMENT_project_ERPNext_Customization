frappe.ui.form.on("Purchase Invoice", {
    refresh(frm) {
        if (frm.is_new()) {
            return;
        }

        if (frm.doc.docstatus !== 1) {
            return;
        }

        if ((frm.doc.outstanding_amount || 0) <= 0) {
            return;
        }

        frm.add_custom_button(
            "Pay via Bank",
            () => {
                load_payment_accounts(frm);
            }
        );
    }
});

function load_payment_accounts(frm) {
    frappe.call({
        method: "erpnext_customization.erp_next_customization.api.payment.get_payment_accounts",
        args: {
            invoice: frm.doc.name
        },
        freeze: true,
        freeze_message: "Loading payment accounts...",
        callback(response) {
            const data = response.message;

            if (!data) {
                frappe.msgprint({
                    title: "Payment Error",
                    message: "Unable to load payment accounts.",
                    indicator: "red"
                });
                return;
            }

            show_payment_dialog(
                frm,
                data
            );
        }
    });
}

function show_payment_dialog(
    frm,
    account_data
) {
    const outstanding = flt(account_data.outstanding_amount);
    const bank_accounts = account_data.bank_accounts || [];
    const beneficiary_accounts = account_data.beneficiary_accounts || [];

    if (!bank_accounts.length) {
        frappe.msgprint({
            title: "No Company Bank Account",
            message: "No active company Bank Accounts are available.",
            indicator: "red"
        });
        return;
    }

    if (!beneficiary_accounts.length) {
        frappe.msgprint({
            title: "No Seller Bank Account",
            message: "No active seller Bank Accounts are available for this supplier.",
            indicator: "red"
        });
        return;
    }

    const bank_options = bank_accounts.map(account => {
        let label = account.account_name || account.name;

        if (account.bank) {
            label += ` - ${account.bank}`;
        }

        if (account.bank_account_no) {
            label += ` (${account.bank_account_no})`;
        }

        return {
            label: label,
            value: account.name
        };
    });

    const beneficiary_options = beneficiary_accounts.map(account => {
        let label = account.account_name || account.name;

        if (account.bank) {
            label += ` - ${account.bank}`;
        }

        if (account.bank_account_no) {
            label += ` (${account.bank_account_no})`;
        }

        return {
            label: label,
            value: account.name
        };
    });

    const dialog = new frappe.ui.Dialog({
        title: "Bank Payment",
        fields: [
            {
                fieldname: "company",
                fieldtype: "Data",
                label: "Company",
                default: account_data.company,
                read_only: 1
            },
            {
                fieldname: "supplier",
                fieldtype: "Data",
                label: "Supplier",
                default: account_data.supplier,
                read_only: 1
            },
            {
                fieldname: "outstanding_amount",
                fieldtype: "Currency",
                label: "Outstanding Amount",
                default: outstanding,
                read_only: 1
            },
            {
                fieldname: "payment_amount",
                fieldtype: "Currency",
                label: "Payment Amount",
                reqd: 1
            },
            {
                fieldname: "source_account",
                fieldtype: "Select",
                label: "Company Bank Account",
                options: bank_options,
                reqd: 1
            },
            {
                fieldname: "beneficiary_account",
                fieldtype: "Select",
                label: "Seller Bank Account",
                options: beneficiary_options,
                reqd: 1
            }
        ],
        primary_action_label: "Continue",
        primary_action(values) {
            const amount = flt(values.payment_amount);
            const source_account = values.source_account;
            const beneficiary_account = values.beneficiary_account;

            if (amount <= 0) {
                frappe.msgprint({
                    title: "Invalid Amount",
                    message: "Payment amount must be greater than zero.",
                    indicator: "red"
                });
                return;
            }

            if (amount > outstanding) {
                frappe.msgprint({
                    title: "Invalid Amount",
                    message: `Payment amount cannot exceed the outstanding amount of ${format_currency(outstanding, frm.doc.currency)}.`,
                    indicator: "red"
                });
                return;
            }

            if (!source_account) {
                frappe.msgprint({
                    title: "Bank Account Required",
                    message: "Please select a company bank account.",
                    indicator: "red"
                });
                return;
            }

            if (!beneficiary_account) {
                frappe.msgprint({
                    title: "Seller Account Required",
                    message: "Please select a seller bank account.",
                    indicator: "red"
                });
                return;
            }

            dialog.hide();

            start_bank_payment(
                frm,
                amount,
                source_account,
                beneficiary_account
            );
        }
    });

    dialog.show();
}

function start_bank_payment(
    frm,
    amount,
    source_account,
    beneficiary_account
) {
    frappe.call({
        method: "erpnext_customization.erp_next_customization.api.payment.start_bank_payment",
        args: {
            invoice: frm.doc.name,
            amount: amount,
            source_account: source_account,
            beneficiary_account: beneficiary_account
        },
        freeze: true,
        freeze_message: "Starting bank payment...",
        callback(response) {
            const data = response.message;

            if (!data || !data.success) {
                frappe.msgprint({
                    title: "Payment Error",
                    message: "Unable to start bank payment.",
                    indicator: "red"
                });
                return;
            }

            show_otp_dialog(
                frm,
                data,
                source_account,
                beneficiary_account
            );
        }
    });
}

function show_otp_dialog(
    frm,
    payment_data,
    source_account,
    beneficiary_account
) {
    const dialog = new frappe.ui.Dialog({
        title: "Verify Bank Payment",
        fields: [
            {
                fieldname: "request_id",
                fieldtype: "Data",
                label: "Payment Request ID",
                default: payment_data.request_id,
                read_only: 1
            },
            {
                fieldname: "source_account",
                fieldtype: "Data",
                label: "Company Bank Account",
                default: source_account,
                read_only: 1
            },
            {
                fieldname: "beneficiary_account",
                fieldtype: "Data",
                label: "Seller Bank Account",
                default: beneficiary_account,
                read_only: 1
            },
            {
                fieldname: "otp",
                fieldtype: "Data",
                label: "OTP",
                reqd: 1,
                length: 6
            }
        ],
        primary_action_label: "Verify OTP",
        primary_action(values) {
            const otp = String(values.otp || "").trim();

            if (!/^\d{6}$/.test(otp)) {
                frappe.msgprint({
                    title: "Invalid OTP",
                    message: "OTP must contain exactly 6 digits.",
                    indicator: "red"
                });
                return;
            }

            verify_bank_payment_otp(
                frm,
                dialog,
                payment_data,
                otp,
                source_account,
                beneficiary_account
            );
        }
    });

    dialog.show();
}

function verify_bank_payment_otp(
    frm,
    dialog,
    payment_data,
    otp,
    source_account,
    beneficiary_account
) {
    frappe.call({
        method: "erpnext_customization.erp_next_customization.api.payment.validate_bank_payment_otp",
        args: {
            invoice: frm.doc.name,
            payment_request: payment_data.request_id,
            otp: otp,
            transaction_log: payment_data.transaction_log,
            source_account: source_account,
            beneficiary_account: beneficiary_account
        },
        freeze: true,
        freeze_message: "Validating OTP and submitting payment...",
        callback(response) {
            const data = response.message;

            if (!data || !data.success) {
                return;
            }

            dialog.hide();

            frappe.msgprint({
                title: "OTP Verified",
                message: "OTP has been successfully verified. Payment details have been sent to the Integration site for processing.",
                indicator: "green"
            });

            frm.reload_doc();
        }
    });
}