"""
Payment AI Agent
Handles Payment Entry creation and reconciliation from Sales Invoices.

Covers Workflow Step 8:
  Step 8: Payment Entry from Sales Invoice

Key Intelligence:
  - Creates Payment Entry from submitted Sales Invoice
  - Handles multi-currency (USD sales with MXN company)
  - Applies Banxico FIX T-1 exchange rate at payment date
  - Calculates exchange gain/loss (ganancia/pérdida cambiaria)
  - Reconciles Payment Entry with Sales Invoice
  - Tracks outstanding amounts
  - CFDI compliance awareness

Exchange Gain/Loss Flow (per Luis P AMB):
  Invoice: USD 10,000 × TC_invoice 17.26 = MXN 172,600 (CxC)
  Payment: USD 10,000 × TC_payment 17.60 = MXN 176,000 (received)
  Difference: MXN 3,400 → Utilidad cambiaria (Exchange Gain)
  If TC_payment < TC_invoice → Pérdida cambiaria (Exchange Loss)

Author: raven_ai_agent
"""
import frappe
from raven_ai_agent.api import chat_guard
import re
from typing import Dict, List, Optional
from frappe.utils import nowdate, getdate, flt
from raven_ai_agent.utils.doc_resolver import resolve_document_name_safe


def _read_doc(doctype: str, name: str):
    """TASKS-501 G5: chat_guard.read_doc with this module's loader: the
    author's read right first; refused and missing answer the one sentence."""
    chat_guard.require(doctype, "read", name)
    try:
        return frappe.get_doc(doctype, name)
    except frappe.DoesNotExistError:
        raise chat_guard.ChatRefused(chat_guard.sentence(doctype, "read"))


def _read_or_none(doctype: str, name: str):
    """TASKS-501 G5: a linked document only when the author may read it."""
    try:
        return _read_doc(doctype, name)
    except chat_guard.ChatRefused:
        return None


class PaymentAgent:
    """AI Agent for payment operations: Payment Entries and reconciliation"""

    PAYMENT_STATUS_MAP = {
        "Draft": "Submit the Payment Entry",
        "Submitted": "Payment recorded — verify bank reconciliation",
        "Cancelled": "Payment was cancelled — no action needed"
    }

    def __init__(self, user: str = None):
        self.user = user or frappe.session.user
        self.site_name = frappe.local.site

    NOT_READABLE = "not readable by you / sin permiso de lectura"  # TASKS-501 G5

    def make_link(self, doctype: str, name: str) -> str:
        """Generate clickable markdown link for ERPNext documents"""
        slug = doctype.lower().replace(" ", "-")
        return f"[{name}](https://{self.site_name}/app/{slug}/{name})"

    def _trace_to_quotation(self, payment_entry) -> Optional[object]:
        """Trace from Payment Entry -> Sales Invoice -> Sales Order -> Quotation.
        
        Returns the Quotation doc if found, None otherwise.
        """
        try:
            # Get the first Sales Invoice reference
            for ref in payment_entry.references:
                if ref.reference_doctype == "Sales Invoice":
                    si_name = ref.reference_name
                    # TASKS-501 G5: each linked document only when readable
                    si = _read_or_none("Sales Invoice", si_name)
                    if si is None:
                        continue

                    # Trace SI -> SO -> QTN
                    for item in si.items or []:
                        so_name = getattr(item, 'sales_order', None)
                        if so_name:
                            so = _read_or_none("Sales Order", so_name)
                            if so is None:
                                continue
                            # Trace SO -> QTN
                            for so_item in so.items or []:
                                qtn_name = getattr(so_item, 'prevdoc_docname', None)
                                if qtn_name:
                                    qtn = _read_or_none("Quotation", qtn_name)
                                    if qtn is not None:
                                        return qtn
        except Exception:
            pass
        return None

    def _ensure_customer_address_and_contact(self, pe: object) -> Dict:
        """Pre-flight check: Ensure Customer has primary address and contact.
        
        If Customer is missing customer_primary_address or customer_primary_contact,
        trace back through the payment chain (PE -> SI -> SO -> QTN) to find them.
        
        Returns:
            Dict with 'success' (bool), 'fixed' (list of what was fixed), 'error' (if any)
        """
        try:
            # Get customer from payment entry
            customer_name = pe.party
            if not customer_name:
                return {"success": True, "fixed": [], "error": None}  # Nothing to fix
            
            # TASKS-501 G5: the customer is read as the author (refused or
            # missing: the one sentence); a linked SI / SO / Address is used
            # only when readable
            customer_doc = _read_doc("Customer", customer_name)
            
            fixed = []
            errors = []
            
            # Check if customer_primary_address is set
            if not getattr(customer_doc, 'customer_primary_address', None):
                # Trace to find address from PE -> SI -> SO -> QTN chain
                qtn = self._trace_to_quotation(pe)
                if qtn and getattr(qtn, 'customer_address', None):
                    customer_doc.customer_primary_address = qtn.customer_address
                    fixed.append(f"customer_primary_address -> {qtn.customer_address}")
                else:
                    # Try getting from Sales Order directly
                    for ref in pe.references:
                        if ref.reference_doctype == "Sales Invoice":
                            si = _read_or_none("Sales Invoice", ref.reference_name)
                            if si is None:
                                continue
                            # Check SO for address
                            for item in si.items or []:
                                so_name = getattr(item, 'sales_order', None)
                                if so_name:
                                    so = _read_or_none("Sales Order", so_name)
                                    if so is None:
                                        continue
                                    if getattr(so, 'customer_address', None):
                                        customer_doc.customer_primary_address = so.customer_address
                                        fixed.append(f"customer_primary_address (from SO) -> {so.customer_address}")
                                        break
                                    elif getattr(so, 'shipping_address_name', None):
                                        customer_doc.customer_primary_address = so.shipping_address_name
                                        fixed.append(f"customer_primary_address (from SO shipping) -> {so.shipping_address_name}")
                                        break
                            
                            # Fallback to SI fields
                            if not getattr(customer_doc, 'customer_primary_address', None):
                                if getattr(si, 'customer_address', None):
                                    customer_doc.customer_primary_address = si.customer_address
                                    fixed.append(f"customer_primary_address -> {si.customer_address}")
                                elif getattr(si, 'shipping_address_name', None):
                                    customer_doc.customer_primary_address = si.shipping_address_name
                                    fixed.append(f"customer_primary_address (from shipping) -> {si.shipping_address_name}")
                            
                            if not getattr(customer_doc, 'customer_primary_address', None):
                                errors.append("Customer Primary Address not found in linked Quotation")
            
            # Check if customer_primary_contact is set
            if not getattr(customer_doc, 'customer_primary_contact', None):
                # Trace to find contact from PE -> SI -> SO -> QTN chain
                qtn = self._trace_to_quotation(pe)
                if qtn and getattr(qtn, 'contact_person', None):
                    customer_doc.customer_primary_contact = qtn.contact_person
                    fixed.append(f"customer_primary_contact -> {qtn.contact_person}")
                else:
                    # Try getting from Sales Order directly
                    for ref in pe.references:
                        if ref.reference_doctype == "Sales Invoice":
                            si = _read_or_none("Sales Invoice", ref.reference_name)
                            if si is None:
                                continue
                            # Check SO for contact
                            for item in si.items or []:
                                so_name = getattr(item, 'sales_order', None)
                                if so_name:
                                    so = _read_or_none("Sales Order", so_name)
                                    if so is None:
                                        continue
                                    if getattr(so, 'contact_person', None):
                                        customer_doc.customer_primary_contact = so.contact_person
                                        fixed.append(f"customer_primary_contact (from SO) -> {so.contact_person}")
                                        break
                            
                            # Fallback to SI contact
                            if not getattr(customer_doc, 'customer_primary_contact', None):
                                if getattr(si, 'contact_person', None):
                                    customer_doc.customer_primary_contact = si.contact_person
                                    fixed.append(f"customer_primary_contact -> {si.contact_person}")
            
            # Save if we made changes - use db.set_value to bypass full document validation
            # (Customer may have broken CRM link fields that cause LinkValidationError)
            if fixed:
                # TASKS-501 A4: the author's write right on the Customer first;
                # the raw-SQL fallback is gone (it wrote with no check).
                chat_guard.guard("Customer", "write", customer_name)
                # Update customer_primary_address if set
                if getattr(customer_doc, 'customer_primary_address', None):
                    frappe.db.set_value("Customer", customer_name,
                        "customer_primary_address",
                        customer_doc.customer_primary_address,
                        update_modified=False)
                # Update customer_primary_contact if set
                if getattr(customer_doc, 'customer_primary_contact', None):
                    frappe.db.set_value("Customer", customer_name,
                        "customer_primary_contact",
                        customer_doc.customer_primary_contact,
                        update_modified=False)
                frappe.db.commit()
            
            if errors and not fixed:
                # Construct helpful error message
                customer_link = self.make_link("Customer", customer_name)
                error_msg = (
                    f"Cannot submit payment: Customer {customer_link} has no Primary Address. "
                    f"Address not found in the linked Quotation/Sales Order/Sales Invoice chain either. "
                    f"Please set the address manually at: {customer_link}"
                )
                return {"success": False, "fixed": fixed, "error": error_msg}
            
            # --- Fix postal code for export customers (CP = 00000) ---
            # For foreign/export customers, SAT requires postal code "00000"
            if getattr(customer_doc, 'customer_primary_address', None):
                addr = _read_or_none("Address", customer_doc.customer_primary_address)
                # Check if this is a foreign address (not Mexico)
                country = getattr(addr, 'country', '') if addr is not None else ''
                if country and country != 'Mexico':
                    # Export customer - postal code must be 00000
                    if getattr(addr, 'pincode', None) and addr.pincode != '00000':
                        addr.pincode = '00000'
                        chat_guard.guard("Address", "write", addr)
                        addr.save()
                        frappe.db.commit()
                        fixed.append(f"export customer address pincode -> 00000 ({country})")
            
            # --- Also set party_address and contact_person on the payment entry ---
            pe_changed = False
            if not getattr(pe, 'party_address', None):
                if getattr(customer_doc, 'customer_primary_address', None):
                    pe.party_address = customer_doc.customer_primary_address
                    fixed.append(f"pe.party_address -> {customer_doc.customer_primary_address}")
                    pe_changed = True

            if not getattr(pe, 'contact_person', None):
                if getattr(customer_doc, 'customer_primary_contact', None):
                    pe.contact_person = customer_doc.customer_primary_contact
                    fixed.append(f"pe.contact_person -> {customer_doc.customer_primary_contact}")
                    pe_changed = True
            
            # Save PE if party_address or contact_person changed
            if pe_changed:
                chat_guard.guard("Payment Entry", "write", pe)
                pe.save()
                frappe.db.commit()
            
            # --- Multi-currency fix for Mexican companies ---
            # If customer has USD accounting but all accounts are MXN,
            # Frappe will complain. Set the currency fields to company currency.
            company_currency = frappe.db.get_value("Company", pe.company, "default_currency") or "MXN"
            
            if not getattr(pe, 'paid_from_account_currency', None):
                pe.paid_from_account_currency = company_currency
                fixed.append(f"paid_from_account_currency -> {company_currency}")
            
            if not getattr(pe, 'paid_to_account_currency', None):
                pe.paid_to_account_currency = company_currency
                fixed.append(f"paid_to_account_currency -> {company_currency}")
            
            # Save if we made currency changes
            if 'paid_from_account_currency' in str(fixed) or 'paid_to_account_currency' in str(fixed):
                chat_guard.guard("Payment Entry", "write", pe)
                pe.save()
                frappe.db.commit()
            
            return {"success": True, "fixed": fixed, "error": None}
            
        except chat_guard.ChatRefused as refused:
            return {"success": False, "fixed": [], "error": str(refused)}  # TASKS-501 A4
        except frappe.DoesNotExistError:
            return {"success": True, "fixed": [], "error": None}  # Customer doesn't exist, let ERPNext handle it
        except Exception as e:
            return {"success": True, "fixed": [], "error": None}  # Don't block on errors, let ERPNext handle

    # ========== PAYMENT ENTRY OPERATIONS (Step 8) ==========

    def create_payment_entry(self, si_name: str, amount: float = None,
                             mode_of_payment: str = None,
                             payment_date: str = None,
                             payment_form: str = None) -> Dict:
        """Create a Payment Entry from a Sales Invoice.
        
        Applies Banxico FIX T-1 exchange rate for the payment date.
        If the payment rate differs from invoice rate, calculates
        exchange gain/loss and adds it to the Payment Entry deductions.
        
        Args:
            si_name: Sales Invoice name
            amount: Payment amount in invoice currency. If None, uses full outstanding.
            mode_of_payment: Mode of payment (e.g. 'Wire Transfer', 'Cash')
            payment_date: Payment posting date (YYYY-MM-DD). If None, uses today.
            payment_form: SAT payment form code (01=Efectivo, 02=Cheque, 03=Transferencia, 04=Tarjeta, 28=Otros)
        
        Returns:
            Dict with Payment Entry details including exchange gain/loss info
        """
        try:
            si = _read_doc("Sales Invoice", si_name)  # TASKS-501 A4, G5: read right first

            # Intelligent: if SI is Draft, auto-submit it first
            if si.docstatus == 0:
                chat_guard.guard("Sales Invoice", "submit", si)
                try:
                    si.submit()
                    frappe.db.commit()
                    si.reload()
                except Exception as submit_err:
                    return {
                        "success": False,
                        "error": f"Sales Invoice '{si_name}' is Draft. Auto-submit failed: {str(submit_err)}"
                    }
            elif si.docstatus == 2:
                return {"success": False, "error": f"Sales Invoice '{si_name}' is cancelled."}

            if flt(si.outstanding_amount) <= 0:
                return {
                    "success": True,
                    "message": f"✅ Sales Invoice {self.make_link('Sales Invoice', si_name)} is already fully paid."
                }

            # Check if Payment Entry already exists for this invoice
            # Query the references child table for this invoice
            existing_pe = frappe.db.sql("""
                SELECT parent FROM `tabPayment Entry Reference`
                WHERE reference_name = %s AND parenttype = 'Payment Entry'
                AND parent IN (SELECT name FROM `tabPayment Entry` WHERE docstatus IN (0, 1))
                LIMIT 1
            """, (si_name,))
            
            if existing_pe and existing_pe[0]:
                existing_pe_name = existing_pe[0][0]
                return {
                    "success": False,
                    "error": f"A Payment Entry already exists for {si_name}: {self.make_link('Payment Entry', existing_pe_name)}\n\n"
                              f"Use: `@ai payment submit {existing_pe_name}` to submit it, or check outstanding with `@ai payment status {existing_pe_name}`"
                }

            payment_amount = flt(amount) if amount else flt(si.outstanding_amount)

            if payment_amount > flt(si.outstanding_amount):
                return {
                    "success": False,
                    "error": (
                        f"Payment amount ({payment_amount}) exceeds outstanding "
                        f"({si.outstanding_amount}) on {si_name}."
                    )
                }

            # Use ERPNext's built-in Payment Entry creation
            # Try make_payment_entry first (more robust), fallback to get_payment_entry
            try:
                from erpnext.accounts.doctype.payment_entry.payment_entry import make_payment_entry
                pe = make_payment_entry(si_name)
                if pe:
                    # make_payment_entry returns the PE doc, configure it
                    if payment_amount and payment_amount != si.outstanding_amount:
                        # Adjust amount if partial payment
                        for ref in pe.references:
                            ref.allocated_amount = payment_amount
                            ref.outstanding_amount = si.outstanding_amount - payment_amount
                        pe.paid_amount = payment_amount
                        pe.total_allocated = payment_amount
            except Exception as make_err:
                # Fallback to get_payment_entry
                from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
                pe = get_payment_entry("Sales Invoice", si_name, party_amount=payment_amount)

            # Set mode_of_payment - default to Wire Transfer if not provided
            if mode_of_payment:
                pe.mode_of_payment = mode_of_payment
            elif not pe.mode_of_payment:
                # Try to get from customer defaults, otherwise use Wire Transfer
                default_mop = frappe.db.get_value("Customer", si.customer, "default_mode_of_payment")
                pe.mode_of_payment = default_mop or "Wire Transfer"

            pe.reference_no = f"PAY-{si_name}"
            pe.reference_date = payment_date or nowdate()
            if payment_date:
                pe.posting_date = payment_date

            # Ensure required fields are set - comprehensive fix
            # For Receive Payment (from customer), we need:
            # - paid_from: Bank/Cash account (where money goes INTO)
            # - paid_to: Receivable account ( customer's debt to us)
            
            # Get the customer's receivable account
            if not pe.paid_from:
                # This should be set by get_payment_entry but ensure it
                party_account = frappe.db.get_value("Party Account", 
                    {"parent": si.customer, "parenttype": "Customer", "company": si.company},
                    "account")
                if party_account:
                    pe.paid_from = party_account
                else:
                    # Fallback to company default receivable
                    pe.paid_from = frappe.db.get_value("Company", si.company, "default_receivable_account")
            
            #paid_to should be our bank/cash account
            if not pe.paid_to:
                # Get default cash or bank account from company
                cash_account = frappe.db.get_value("Company", si.company, "default_cash_account")
                bank_account = frappe.db.get_value("Company", si.company, "default_bank_account")
                pe.paid_to = cash_account or bank_account or "Cash - AMB-W"
            
            # Ensure we have a valid mode of payment with proper account
            if not pe.mode_of_payment:
                pe.mode_of_payment = "Wire Transfer"
            
            # If mode_of_payment is set, ensure we have the payment account from MOP
            if pe.mode_of_payment:
                mop_account = frappe.db.get_value("Mode of Payment Account", 
                    {"parent": pe.mode_of_payment, "company": si.company},
                    "default_account")
                if mop_account and not pe.paid_to:
                    pe.paid_to = mop_account
            
            # CRITICAL: Set payment_form - SAT Mexico requirement (custom field)
            # Valid codes: 01=Efectivo, 02=Cheque, 03=Transferencia, 04=Tarjeta, 28=Otros
            # Use parameter if provided, otherwise infer from mode_of_payment
            if payment_form:
                pe.payment_form = payment_form
            elif not getattr(pe, 'payment_form', None):
                mop_lower = (pe.mode_of_payment or "").lower()
                if "transfer" in mop_lower:
                    pe.payment_form = "03"  # Transferencia
                elif "cash" in mop_lower or "efectivo" in mop_lower:
                    pe.payment_form = "01"  # Efectivo
                elif "cheque" in mop_lower:
                    pe.payment_form = "02"  # Cheque
                elif "tarjeta" in mop_lower or "card" in mop_lower:
                    pe.payment_form = "04"  # Tarjeta
                else:
                    pe.payment_form = "01"  # Default to Efectivo

            # --- Banxico FIX T-1 Exchange Rate for Payment Date ---
            fx_info = None
            exchange_gl_info = None
            company_currency = frappe.db.get_value('Company', si.company, 'default_currency') or 'MXN'
            
            if si.currency != company_currency:
                posting = str(pe.posting_date or nowdate())
                try:
                    from raven_ai_agent.api.banxico_fx import (
                        get_fix_for_payment, calculate_exchange_gain_loss
                    )
                    payment_rate, rate_date = get_fix_for_payment(posting)
                    if payment_rate:
                        # Set the payment exchange rate
                        pe.source_exchange_rate = payment_rate
                        pe.target_exchange_rate = 1  # MXN -> MXN
                        
                        fx_info = {
                            'payment_rate': payment_rate,
                            'rate_date': rate_date,
                            'invoice_rate': si.conversion_rate
                        }
                        
                        # Calculate exchange gain/loss
                        # For receive payment: paid_amount is in USD
                        usd_amount = flt(payment_amount) if si.party_account_currency == 'MXN' else flt(pe.paid_amount)
                        if si.party_account_currency == 'MXN':
                            # outstanding is in MXN, payment is in USD
                            # Need the USD amount being paid
                            usd_amount = flt(pe.paid_amount) if hasattr(pe, 'paid_amount') else payment_amount
                        
                        exchange_gl_info = calculate_exchange_gain_loss(
                            invoice_rate=si.conversion_rate,
                            payment_rate=payment_rate,
                            usd_amount=usd_amount
                        )
                        
                        # ERPNext handles exchange gain/loss automatically via
                        # "Set Exchange Gain/Loss" when source_exchange_rate differs
                        # from the invoice conversion_rate. The difference posts to
                        # the company's exchange_gain_loss_account.
                        
                except Exception:
                    pass  # Banxico not available, let ERPNext use its default rate

            chat_guard.guard("Payment Entry", "create")
            pe.insert()
            frappe.db.commit()

            # Get company currency for the payment (outstanding_amount is in company currency)
            company_currency = frappe.db.get_value("Company", si.company, "default_currency") or "MXN"
            
            # Build response message
            fx_msg = ""
            if fx_info:
                fx_msg = (
                    f"\n\n  💱 **Tipo de Cambio**\n"
                    f"  Invoice TC: {fx_info['invoice_rate']} (at invoice date)\n"
                    f"  Payment TC: {fx_info['payment_rate']} (FIX {fx_info['rate_date']})\n"
                )
                if exchange_gl_info and exchange_gl_info['difference_mxn'] > 0.01:
                    gl_type = '🟢 Ganancia' if exchange_gl_info['is_gain'] else '🔴 Pérdida'
                    fx_msg += (
                        f"  {gl_type} cambiaria: MXN {exchange_gl_info['difference_mxn']:,.2f}\n"
                        f"  ({exchange_gl_info['type_es']})"
                    )

            return {
                "success": True,
                "pe_name": pe.name,
                "link": self.make_link("Payment Entry", pe.name),
                "fx_info": fx_info,
                "exchange_gain_loss": exchange_gl_info,
                "message": (
                    f"✅ Payment Entry created: {self.make_link('Payment Entry', pe.name)}\n\n"
                    f"  Sales Invoice: {self.make_link('Sales Invoice', si_name)}\n"
                    f"  Customer: {si.customer}\n"
                    f"  Amount: {payment_amount} {company_currency}\n"
                    f"  Outstanding After: {flt(si.outstanding_amount) - payment_amount} {company_currency}\n"
                    f"  Status: Draft"
                    f"{fx_msg}\n\n"
                    f"💡 Review and submit: `@ai payment submit {pe.name}`"
                )
            }

        except chat_guard.ChatRefused as refused:  # TASKS-501 A4
            return {"success": False, "error": str(refused)}
        except frappe.DoesNotExistError:
            return {"success": False, "error": f"Sales Invoice '{si_name}' not found."}
        except Exception as e:
            import traceback
            error_detail = str(e)
            # Try to get more details from the validation error
            if hasattr(frappe, 'local') and hasattr(frappe.local, 'form_dict'):
                error_detail += f" | Form: {frappe.local.form_dict.get('form_name', 'unknown')}"
            return {
                "success": False, 
                "error": f"Error creating Payment Entry: {error_detail}",
                "traceback": traceback.format_exc()
            }

    def submit_payment_entry(self, pe_name: str) -> Dict:
        """Submit a Payment Entry.
        
        Args:
            pe_name: Payment Entry name
        
        Returns:
            Dict with submission status
        """
        try:
            pe = _read_doc("Payment Entry", pe_name)  # TASKS-501 A4, G5: read right first

            if pe.docstatus == 1:
                return {
                    "success": True,
                    "message": f"✅ Payment Entry {self.make_link('Payment Entry', pe_name)} is already submitted."
                }
            if pe.docstatus == 2:
                return {"success": False, "error": f"Payment Entry {pe_name} is cancelled."}

            # Pre-flight check: Ensure Customer has primary address and contact
            # This prevents "Please, update Customer Primary Address" errors
            preflight = self._ensure_customer_address_and_contact(pe)
            if not preflight["success"]:
                # Return helpful error with manual action link
                return {"success": False, "error": preflight["error"]}
            
            # If we fixed something, reload the PE to get updated references
            if preflight["fixed"]:
                frappe.db.commit()
                pe.reload()

            chat_guard.guard("Payment Entry", "submit", pe)
            pe.submit()
            frappe.db.commit()

            # Build success message with any fixes applied
            fix_msg = ""
            if preflight["fixed"]:
                fix_msg = f"\n\n🔧 **Auto-fixed:** {', '.join(preflight['fixed'])}"

            return {
                "success": True,
                "pe_name": pe.name,
                "link": self.make_link("Payment Entry", pe.name),
                "message": (
                    f"✅ Payment Entry submitted: {self.make_link('Payment Entry', pe.name)}\n\n"
                    f"  Party: {pe.party_name}\n"
                    f"  Amount: {pe.paid_amount} {pe.paid_from_account_currency}\n"
                    f"  Mode: {pe.mode_of_payment or 'Not set'}\n"
                    f"  Reference: {pe.reference_no or 'N/A'}"
                    f"{fix_msg}"
                )
            }

        except chat_guard.ChatRefused as refused:
            return {"success": False, "error": str(refused)}
        except Exception as e:
            error_msg = str(e)
            error_lower = error_msg.lower()
            
            # Check for Customer tax_system validation errors (Mexican CFDI requirement)
            if "tax_system" in error_lower and "must be" in error_lower:
                # Extract the required tax system value
                import re
                match = re.search(r'must be \[(\d+)\]', error_msg)
                required_tax_system = match.group(1) if match else "616"
                
                # Get the customer name from the PE
                customer_name = ""
                try:
                    pe = _read_doc("Payment Entry", pe_name)  # TASKS-501 G5
                    customer_name = pe.party or ""
                except:
                    pass
                
                # Auto-fix: Try to update the customer's tax_system using db.set_value
                # to bypass full document validation on broken CRM link fields
                if customer_name:
                    try:
                        old_tax_system = frappe.db.get_value("Customer", customer_name, "tax_system") or "not set"
                        chat_guard.guard("Customer", "write", customer_name)  # TASKS-501 A4
                        frappe.db.set_value("Customer", customer_name, "tax_system", required_tax_system, update_modified=False)
                        frappe.db.commit()
                        
                        # Retry the payment entry submission
                        pe.reload()
                        chat_guard.guard("Payment Entry", "submit", pe)
                        pe.submit()
                        frappe.db.commit()
                        
                        return {
                            "success": True,
                            "pe_name": pe.name,
                            "link": self.make_link("Payment Entry", pe.name),
                            "message": (
                                f"✅ Payment Entry submitted: {self.make_link('Payment Entry', pe.name)}\n\n"
                                f"  Party: {pe.party_name}\n"
                                f"  Amount: {pe.paid_amount} {pe.paid_from_account_currency}\n\n"
                                f"🔧 **Auto-fixed:** Updated Customer **{customer_name}** tax_system from **{old_tax_system}** to **{required_tax_system}** for CFDI compliance."
                            )
                        }
                    except Exception as auto_fix_error:
                        # If auto-fix fails, fall back to manual instructions
                        frappe.db.rollback()
                        return {
                            "success": False,
                            "error": (
                                f"❌ Cannot submit Payment Entry: Customer tax_system validation failed.\n\n"
                                f"The Customer **{customer_name}** must have tax_system set to **{required_tax_system}** "
                                f"for Mexican CFDI compliance.\n\n"
                                f"🔧 **Solution:** \n"
                                f"1. Go to the Customer form: [{customer_name}](https://{frappe.local.site}/app/customer/{customer_name})\n"
                                f"2. Update the **Tax Regime** (tax_system) field to the correct SAT code\n"
                                f"3. Common valid codes: 601 (General), 605 (S.A. de C.V.), 606 (S. de R.L.), 616 (R.F.B.)\n\n"
                                f"This is a CFDI/Mexican tax compliance requirement.\n\n"
                                f"Auto-fix attempted but failed: {str(auto_fix_error)}"
                            )
                        }
                
                # No customer name found - return manual instructions
                return {
                    "success": False,
                    "error": (
                        f"❌ Cannot submit Payment Entry: Customer tax_system validation failed.\n\n"
                        f"The Customer **{customer_name}** must have tax_system set to **{required_tax_system}** "
                        f"for Mexican CFDI compliance.\n\n"
                        f"🔧 **Solution:** \n"
                        f"1. Go to the Customer form: [{customer_name}](https://{frappe.local.site}/app/customer/{customer_name})\n"
                        f"2. Update the **Tax Regime** (tax_system) field to the correct SAT code\n"
                        f"3. Common valid codes: 601 (General), 605 (S.A. de C.V.), 606 (S. de R.L.), 616 (R.F.B.)\n\n"
                        f"This is a CFDI/Mexican tax compliance requirement."
                    )
                }
            
            # Check for missing UUID/CFDI on referenced Sales Invoice
            # BUG-88: Catch both old FacturAPI error and new pre-validation error
            if "has no cfdi uuid" in error_lower or ("uuid" in error_lower and "must be" in error_lower and "string" in error_lower):
                # Get the referenced Sales Invoice
                invoice_name = ""
                try:
                    pe = _read_doc("Payment Entry", pe_name)  # TASKS-501 G5
                    if pe.references:
                        for ref in pe.references:
                            if ref.reference_doctype == "Sales Invoice":
                                invoice_name = ref.reference_name
                                break
                except:
                    pass
                
                if invoice_name:
                    # Check if invoice has CFDI/UUID - use db.get_value to avoid caching issues
                    uuid = frappe.db.get_value("Sales Invoice", invoice_name, "uuid")
                    if not uuid:
                        return {
                            "success": False,
                            "error": (
                                f"❌ Cannot submit Payment Entry: Referenced Sales Invoice has no CFDI (UUID).\n\n"
                                f"The Sales Invoice **{invoice_name}** must be e-invoiced (CFDI generated) before "
                                f"a Payment Entry can be submitted for it.\n\n"
                                f"🔧 **Solution (in correct order):**\n\n"
                                f"1. **Cancel** this Payment Entry first:\n"
                                f"   `@ai payment cancel {pe_name}`\n\n"
                                f"2. **E-invoice** the Sales Invoice:\n"
                                f"   `@ai einvoice {invoice_name}`\n\n"
                                f"3. **Create new** Payment Entry:\n"
                                f"   `@ai create payment for {invoice_name}`\n\n"
                                f"4. **Submit** the new Payment Entry:\n"
                                f"   `@ai payment submit [new_pe_name]`\n\n"
                                f"This is required because Mexican CFDI payments (Complemento de Pago) must reference "
                                f"the original CFDI UUID from the e-invoice."
                            )
                        }
            
            # Check for duplicate payment submission error
            if "payment entry already exists" in error_lower:
                # Get the referenced Sales Invoice
                invoice_name = ""
                try:
                    pe = _read_doc("Payment Entry", pe_name)  # TASKS-501 G5
                    if pe.references:
                        for ref in pe.references:
                            if ref.reference_doctype == "Sales Invoice":
                                invoice_name = ref.reference_name
                                break
                except:
                    pass
                
                return {
                    "success": False,
                    "error": (
                        f"❌ Duplicate Payment Entry detected.\n\n"
                        f"A Payment Entry already exists for this Sales Invoice.\n\n"
                        f"🔧 **Solution:** \n"
                        f"1. Check if the existing Payment Entry needs to be submitted\n"
                        f"2. Or cancel this Payment Entry if it was created in error\n\n"
                        f"Use `@ai list payments for {invoice_name}` to see all payments."
                    )
                }
            
            return {"success": False, "error": f"Error submitting Payment Entry: {error_msg}"}

    def cancel_payment_entry(self, pe_name: str) -> Dict:
        """Cancel a Payment Entry.
        
        Args:
            pe_name: Payment Entry name
        
        Returns:
            Dict with cancellation status
        """
        try:
            pe = _read_doc("Payment Entry", pe_name)  # TASKS-501 A4, G5: read right first

            if pe.docstatus == 2:
                return {
                    "success": True,
                    "message": f"✅ Payment Entry {self.make_link('Payment Entry', pe_name)} is already cancelled."
                }
            if pe.docstatus == 0:
                # Draft - delete the document directly since cancel() doesn't work on drafts
                chat_guard.guard("Payment Entry", "delete", pe)
                frappe.delete_doc("Payment Entry", pe_name)
                frappe.db.commit()
                return {
                    "success": True,
                    "pe_name": pe_name,
                    "message": (
                        f"✅ Payment Entry deleted: ACC-PAY-2026-00014\n\n"
                        f"Now you can create a new Payment Entry for the e-invoiced Sales Invoice."
                    )
                }
            if pe.docstatus == 1:
                # Submitted - cancel normally
                chat_guard.guard("Payment Entry", "cancel", pe)
                pe.cancel()
                frappe.db.commit()
                return {
                    "success": True,
                    "pe_name": pe.name,
                    "link": self.make_link("Payment Entry", pe.name),
                    "message": (
                        f"✅ Payment Entry cancelled: {self.make_link('Payment Entry', pe.name)}\n\n"
                        f"  Party: {pe.party_name}\n"
                        f"  Amount: {pe.paid_amount} {pe.paid_from_account_currency}\n\n"
                        f"Now you can create a new Payment Entry for the e-invoiced Sales Invoice."
                    )
                }

        except chat_guard.ChatRefused as refused:  # TASKS-501 A4
            return {"success": False, "error": str(refused)}
        except frappe.DoesNotExistError:
            return {"success": False, "error": f"Payment Entry '{pe_name}' not found."}
        except Exception as e:
            return {"success": False, "error": f"Error cancelling Payment Entry: {str(e)}"}

    def reconcile_payment(self, pe_name: str) -> Dict:
        """Check reconciliation status of a Payment Entry against its Sales Invoice(s).
        
        Args:
            pe_name: Payment Entry name
        
        Returns:
            Dict with reconciliation details
        """
        try:
            pe = _read_doc("Payment Entry", pe_name)  # TASKS-501 A4, G5: read right first

            if pe.docstatus != 1:
                return {"success": False, "error": f"Payment Entry '{pe_name}' must be submitted first."}

            references = []
            for ref in pe.references:
                if ref.reference_doctype == "Sales Invoice":
                    # TASKS-501 G5: the invoice's figures only when readable
                    si = _read_or_none("Sales Invoice", ref.reference_name)
                    if si is None:
                        references.append({
                            "invoice": ref.reference_name,
                            "invoice_link": self.make_link("Sales Invoice", ref.reference_name),
                            "allocated_amount": ref.allocated_amount,
                            "outstanding": self.NOT_READABLE,
                            "fully_paid": False,
                            "readable": False,
                        })
                        continue
                    references.append({
                        "invoice": ref.reference_name,
                        "invoice_link": self.make_link("Sales Invoice", ref.reference_name),
                        "allocated_amount": ref.allocated_amount,
                        "outstanding": si.outstanding_amount,
                        "fully_paid": flt(si.outstanding_amount) <= 0
                    })

            all_reconciled = all(r["fully_paid"] for r in references) if references else False

            msg = f"🔄 **Reconciliation for {self.make_link('Payment Entry', pe_name)}**\n\n"
            msg += f"  Paid Amount: {pe.paid_amount} {pe.paid_from_account_currency}\n"
            msg += f"  Party: {pe.party_name}\n\n"

            if references:
                msg += "| Invoice | Allocated | Outstanding | Status |\n"
                msg += "|---------|-----------|-------------|--------|\n"
                for ref in references:
                    status = ("✅ Paid" if ref["fully_paid"] else
                              "—" if ref.get("readable") is False else f"⏳ {ref['outstanding']} remaining")
                    msg += (
                        f"| {ref['invoice_link']} | {ref['allocated_amount']} | "
                        f"{ref['outstanding']} | {status} |\n"
                    )
            else:
                msg += "⚠️ No invoice references found on this Payment Entry.\n"

            msg += f"\n{'✅ Fully reconciled' if all_reconciled else '⏳ Partially reconciled or unreconciled'}"

            return {
                "success": True,
                "reconciled": all_reconciled,
                "references": references,
                "message": msg
            }

        except chat_guard.ChatRefused as refused:  # TASKS-501 A4
            return {"success": False, "error": str(refused)}
        except frappe.DoesNotExistError:
            return {"success": False, "error": f"Payment Entry '{pe_name}' not found."}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ========== STATUS & TRACKING ==========

    def get_outstanding_invoices(self, customer: str = None, limit: int = 20) -> Dict:
        """Get list of outstanding (unpaid) Sales Invoices.
        
        Args:
            customer: Filter by customer name. If None, shows all.
            limit: Max results to return.
        
        Returns:
            Dict with outstanding invoices
        """
        try:
            filters = {
                "docstatus": 1,
                "outstanding_amount": [">", 0]
            }
            if customer:
                filters["customer"] = customer

            invoices = frappe.get_all("Sales Invoice",
                filters=filters,
                fields=["name", "customer", "grand_total", "outstanding_amount",
                         "currency", "posting_date", "due_date"],
                order_by="due_date asc",
                limit=limit)
            # TASKS-501 G5: only the invoices the author may read
            invoices = [inv for inv in invoices if chat_guard.may("Sales Invoice", "read", inv.name)]

            if not invoices:
                msg = "✅ No outstanding invoices found."
                if customer:
                    msg += f" (Customer: {customer})"
                return {"success": True, "count": 0, "message": msg}

            total_outstanding = sum(flt(inv.outstanding_amount) for inv in invoices)

            msg = f"💰 **Outstanding Invoices** ({len(invoices)} found)\n\n"
            msg += "| Invoice | Customer | Total | Outstanding | Currency | Due Date |\n"
            msg += "|---------|----------|-------|-------------|----------|----------|\n"
            for inv in invoices:
                msg += (
                    f"| {self.make_link('Sales Invoice', inv.name)} | "
                    f"{inv.customer} | {inv.grand_total} | "
                    f"{inv.outstanding_amount} | {inv.currency} | {inv.due_date} |\n"
                )
            msg += f"\n**Total Outstanding: {total_outstanding}**"

            return {
                "success": True,
                "count": len(invoices),
                "total_outstanding": total_outstanding,
                "invoices": invoices,
                "message": msg
            }

        except Exception as e:
            return {"success": False, "error": str(e)}

    def get_payment_status(self, pe_name: str) -> Dict:
        """Get detailed status of a Payment Entry."""
        try:
            pe = _read_doc("Payment Entry", pe_name)  # TASKS-501 A4, G5: read right first

            status_text = "Draft" if pe.docstatus == 0 else ("Submitted" if pe.docstatus == 1 else "Cancelled")

            msg = (
                f"💳 **Payment Entry {self.make_link('Payment Entry', pe.name)}**\n\n"
                f"  Party: {pe.party_name}\n"
                f"  Paid Amount: {pe.paid_amount} {pe.paid_from_account_currency}\n"
                f"  Mode: {pe.mode_of_payment or 'Not set'}\n"
                f"  Reference: {pe.reference_no or 'N/A'}\n"
                f"  Date: {pe.reference_date or pe.posting_date}\n"
                f"  Status: **{status_text}**\n\n"
                f"  ➡️ Next: {self.PAYMENT_STATUS_MAP.get(status_text, 'Review manually')}"
            )

            return {
                "success": True,
                "pe_name": pe.name,
                "link": self.make_link("Payment Entry", pe.name),
                "status": status_text,
                "message": msg
            }

        except chat_guard.ChatRefused as refused:  # TASKS-501 A4
            return {"success": False, "error": str(refused)}
        except frappe.DoesNotExistError:
            return {"success": False, "error": f"Payment Entry '{pe_name}' not found."}
        except Exception as e:
            return {"success": False, "error": str(e)}

    # ========== MAIN COMMAND HANDLER ==========

    # TASKS-501 A4: the commands that write, as whole commands.
    _SI = r"(?P<si>ACC-SINV-\d+-\d+|SINV-\d+|SI-[\w-]+|SAL-INV-[\d-]+)"
    _PE = r"(?P<pe>ACC-PAY-\d+-\d+|PE-[\w-]+|PAY-[\w-]+)"
    WRITE_GRAMMAR = (
        ("create", r"(?:create(?: payment)?(?: for| from)?|pay|pagar|pago(?: de)?) " + _SI
         + r"(?: (?:amount|monto) (?P<amount>\d+(?:\.\d+)?))?(?: (?:mode|modo) (?P<mode>\S+))?(?: (?:form|forma) (?P<form>\d+))?"),
        ("submit", r"submit " + _PE),
        ("cancel", r"cancel " + _PE),
    )

    @chat_guard.refusing
    def process_command(self, message: str) -> str:
        """Process incoming Raven command and return formatted response.
        
        Commands (TASKS-501 A4: create/submit/cancel are whole commands; each
        asks the author's rights, answers its plan, and acts on ``confirm`` /
        ``confirmar`` or the ``!`` prefix):
            @ai payment create [SI-NAME] [amount N] [mode M] [form NN]
            @ai payment submit [PE-NAME]
            @ai payment cancel [PE-NAME]
            @ai payment reconcile [PE-NAME]
            @ai payment outstanding [CUSTOMER]
            @ai payment status [PE-NAME]
            @ai payment help
        """
        confirmed, message = chat_guard.split_confirm(message)
        message_lower = message.lower().strip()

        written = self._write_command(confirmed, message)
        if written is not None:
            return written

        pe_pattern = r'(ACC-PAY-\d+-\d+|PE-[\w-]+|PAY-[\w-]+)'
        pe_match = re.search(pe_pattern, message, re.IGNORECASE)
        pe_name = pe_match.group(1) if pe_match else None

        # ---- HELP ----
        if "help" in message_lower or "capabilities" in message_lower:
            return self._help_text()

        # ---- RECONCILE (read) ----
        if re.search(r"\breconcile\b", message_lower) and pe_name:
            result = self.reconcile_payment(pe_name)
            return result.get("message", result.get("error", "Unknown error"))

        # ---- OUTSTANDING INVOICES ----
        if "outstanding" in message_lower or "unpaid" in message_lower or "pendiente" in message_lower:
            # Extract customer name if present
            customer_match = re.search(r'(?:customer|cliente|for)\s+(.+)', message, re.IGNORECASE)
            customer = customer_match.group(1).strip() if customer_match else None
            result = self.get_outstanding_invoices(customer=customer)
            return result.get("message", result.get("error", "Unknown error"))

        # ---- PAYMENT STATUS ----
        if ("status" in message_lower or "estado" in message_lower) and pe_name:
            result = self.get_payment_status(pe_name)
            return result.get("message", result.get("error", "Unknown error"))

        # ---- FALLBACK ----
        return self._help_text()

    def _write_command(self, confirmed: bool, message: str):
        """TASKS-501 A4: one write command of the grammar, or None."""
        cmd, m = None, None
        for cmd_id, pattern in self.WRITE_GRAMMAR:
            m = chat_guard.fullmatch(pattern, message)
            if m:
                cmd = cmd_id
                break
        if cmd is None:
            return None

        def text(result):
            return result.get("message", result.get("error", "Unknown error"))

        if cmd == "create":
            si = m.group("si").upper()
            amount = float(m.group("amount")) if m.group("amount") else None
            mode, form = m.group("mode"), m.group("form")
            chat_guard.require("Sales Invoice", "read", si)
            draft = frappe.db.get_value("Sales Invoice", si, "docstatus") == 0
            rights = [("Payment Entry", "create", None)] + ([("Sales Invoice", "submit", si)] if draft else [])
            canonical = f"create {si}" + (f" amount {amount:g}" if amount else "") + (
                f" mode {mode}" if mode else "") + (f" form {form}" if form else "")
            plan = (f"Plan: create a draft Payment Entry for Sales Invoice {si}"
                    + (f", amount {amount:g}" if amount else ", the outstanding amount") + ". / "
                    f"Plan: crear un pago (borrador) para la factura {si}"
                    + (f", monto {amount:g}" if amount else ", por el saldo pendiente") + ".")
            if draft:
                plan += (f"\nThe Sales Invoice {si} is a draft: it is submitted first. / La factura {si} "
                         f"es un borrador: primero se valida.\n{chat_guard.STAMPING_NOTE}")
            return chat_guard.run(
                confirmed, cmd, {"si": si, "amount": amount, "mode": mode, "form": form}, canonical, plan,
                rights, lambda: text(self.create_payment_entry(si, amount=amount, mode_of_payment=mode, payment_form=form)))

        pe = m.group("pe").upper()
        if cmd == "submit":
            return chat_guard.run(
                confirmed, cmd, {"pe": pe}, f"submit {pe}",
                f"Plan: submit Payment Entry {pe} (it may first correct the customer's primary "
                f"address, contact or tax system, with your write right on them). / Plan: validar el "
                f"pago {pe} (antes puede corregir la dirección, el contacto o el régimen fiscal del "
                f"cliente, con su permiso de escritura).\n{chat_guard.STAMPING_NOTE}",
                [("Payment Entry", "read", pe), ("Payment Entry", "submit", pe)],
                lambda: text(self.submit_payment_entry(pe)))
        draft = frappe.db.get_value("Payment Entry", pe, "docstatus") == 0 if chat_guard.may("Payment Entry", "read", pe) else False
        return chat_guard.run(
            confirmed, cmd, {"pe": pe}, f"cancel {pe}",
            (f"Plan: delete the draft Payment Entry {pe}. / Plan: eliminar el pago (borrador) {pe}."
             if draft else
             f"Plan: cancel Payment Entry {pe}. / Plan: cancelar el pago {pe}."),
            [("Payment Entry", "read", pe), ("Payment Entry", "delete" if draft else "cancel", pe)],
            lambda: text(self.cancel_payment_entry(pe)))

    def _help_text(self) -> str:
        return (
            "💳 **Payment Agent — Commands**\n\n"
            "**Payment Creation**\n"
            "`@ai payment create [SI-NAME]` — Create Payment Entry from Sales Invoice\n"
            "`@ai payment create [SI-NAME] amount [AMOUNT]` — Partial payment\n\n"
            "**Payment Actions**\n"
            "`@ai payment submit [PE-NAME]` — Submit Payment Entry\n"
            "`@ai payment cancel [PE-NAME]` — Cancel Payment Entry\n"
            "`@ai payment reconcile [PE-NAME]` — Check reconciliation status\n\n"
            "**Status & Tracking**\n"
            "`@ai payment outstanding` — List all unpaid invoices\n"
            "`@ai payment outstanding customer [NAME]` — Unpaid invoices for customer\n"
            "`@ai payment status [PE-NAME]` — Payment Entry details\n\n"
            "**Example (Full Cycle)**\n"
            "```\n"
            "@ai payment create ACC-SINV-2026-00001\n"
            "@ai payment submit ACC-PAY-2026-00001\n"
            "@ai payment reconcile ACC-PAY-2026-00001\n"
            "```"
        )
