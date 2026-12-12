"""
BOM Commands + Label Fixer + Cancel/Revert
"""
import frappe
import json
import re
import requests
from typing import Optional, Dict, List


from raven_ai_agent.api import chat_guard

class BOMMixin:
    """Mixin for _handle_bom_commands"""

    def _handle_bom_commands(self, query: str, query_lower: str, is_confirm: bool = False) -> Optional[Dict]:
        """Dispatched from execute_workflow_command. is_confirm=True when user uses ! prefix or has privileged role."""
        # ==================== BOM COMMANDS ====================
        
        # Show BOM or BOM Creator details
        # Match BOM-xxx or any name pattern for BOM Creator (e.g., TEST-BOM-FIX)
        bom_match = re.search(r'show\s+(?:bom|bom\s+creator)\s+([^\s]+)', query, re.IGNORECASE)
        if not bom_match:
            bom_match = re.search(r'(BOM-[^\s]+)', query, re.IGNORECASE)
        
        if bom_match and ("show" in query_lower or "details" in query_lower or "items" in query_lower or "view" in query_lower):
            try:
                from raven_ai_agent.api.bom_fixer import get_bom_details
                
                bom_name = bom_match.group(1)
                
                # First try regular BOM (TASKS-511 F2: get_bom_details asks
                # read on the named BOM first; missing and refused alike)
                result = get_bom_details(bom_name)
                
                # If not a readable BOM, try BOM Creator, read asked first
                if not result["success"] and chat_guard.may("BOM Creator", "read", bom_name):
                    if frappe.db.exists("BOM Creator", bom_name):
                        from raven_ai_agent.agents.bom_creator_agent import BOMCreatorAgent
                        bc_agent = BOMCreatorAgent()
                        bc_result = bc_agent.get_bom_creator(bom_name)
                        
                        if bc_result["success"]:
                            site_name = frappe.local.site
                            bc = frappe.get_doc("BOM Creator", bom_name)
                            
                            bc_link = f"https://{site_name}/app/bom-creator/{bom_name}"
                            item_link = f"https://{site_name}/app/item/{bc.item_code}"
                            
                            status_icon = {"Draft": "📝", "Submitted": "✅", "In Progress": "⏳", "Completed": "✅"}.get(bc.status, "❓")
                            
                            msg = f"🏗️ **BOM Creator: [{bom_name}]({bc_link})**\n\n"
                            msg += f"  Product: **[{bc.item_code}]({item_link})**\n"
                            msg += f"  Status: {status_icon} {bc.status}\n"
                            msg += f"  Raw Material Cost: ${bc.raw_material_cost or 0:,.2f}\n\n"
                            
                            msg += f"**Items ({len(bc.items)}):** [📋 View All]({bc_link}#items)\n\n"
                            msg += "| # | Item Code | Description | Qty | UOM |\n"
                            msg += "|---|-----------|-------------|-----|-----|\n"
                            display_limit = 25
                            for idx, item in enumerate(bc.items[:display_limit], 1):
                                item_url = f"https://{site_name}/app/item/{item.item_code}"
                                desc = (item.item_name or item.item_code)[:30]
                                msg += f"| {idx} | [{item.item_code}]({item_url}) | {desc} | {item.qty or 1} | {item.uom or '-'} |\n"
                            
                            if len(bc.items) > display_limit:
                                remaining = len(bc.items) - display_limit
                                msg += f"\n[📦 View {remaining} more items...]({bc_link}#items)\n"
                            
                            return {
                                "success": True, 
                                "message": msg,
                                "link_doctype": "BOM Creator",
                                "link_document": bom_name
                            }
                        else:
                            return {"success": False, "error": bc_result["error"]}
                
                if not result["success"]:
                    return {"success": False, "error": result["message"]}
                
                # Format output with clickable links
                site_name = frappe.local.site
                status_icon = {"Draft": "📝", "Submitted": "✅", "Cancelled": "❌"}.get(result["status_text"], "❓")
                
                bom_link = f"https://{site_name}/app/bom/{bom_name}"
                item_link = f"https://{site_name}/app/item/{result['item']}"
                
                msg = f"📋 **BOM: [{bom_name}]({bom_link})**\n\n"
                msg += f"  Product: **[{result['item']}]({item_link})**\n"
                msg += f"  Status: {status_icon} {result['status_text']} (docstatus={result['docstatus']})\n"
                msg += f"  Active: {'Yes' if result['is_active'] else 'No'} | Default: {'Yes' if result['is_default'] else 'No'}\n"
                msg += f"  Quantity: {result['quantity']} | Total Cost: ${result['total_cost']:,.2f}\n\n"
                
                msg += f"**Items ({len(result['items'])}):**\n\n"
                for item in result["items"]:
                    is_label = item["item_code"].startswith("LBL")
                    icon = "🏷️" if is_label else "📦"
                    item_url = f"https://{site_name}/app/item/{item['item_code']}"
                    msg += f"{item['idx']}. {icon} **[{item['item_code']}]({item_url})**\n"
                    msg += f"   {item['item_name']}\n"
                    msg += f"   Qty: {item['qty']} {item['uom']} | Rate: ${item['rate']:,.2f} | Amount: ${item['amount']:,.2f}\n\n"
                
                if result["operations"]:
                    msg += f"---\n\n**Operations ({len(result['operations'])}):**\n\n"
                    for op in result["operations"]:
                        op_link = f"https://{site_name}/app/operation/{op['operation']}"
                        ws_link = f"https://{site_name}/app/workstation/{op['workstation']}"
                        msg += f"{op['idx']}. ⚙️ **[{op['operation']}]({op_link})**\n"
                        msg += f"   Workstation: [{op['workstation']}]({ws_link}) | Time: {op['time_in_mins']} mins\n\n"
                
                return {"success": True, "message": msg}
                
            except Exception as e:
                return {"success": False, "error": f"BOM Details Error: {str(e)}"}
        
        # ==================== BOM LABEL FIXER ====================
        
        # Check BOM labels for item
        if chat_guard.word(query_lower, "check bom", "fix bom", "bom label"):
            try:
                from raven_ai_agent.api.bom_fixer import check_and_fix_item, fix_multiple_items, force_fix_submitted_bom
                
                # Extract item code(s)
                item_match = re.search(r'(?:for|item|items?)\s+([^\s,]+(?:\s*,\s*[^\s,]+)*)', query, re.IGNORECASE)
                bom_match = re.search(r'(BOM-[^\s]+)', query, re.IGNORECASE)
                
                # Force fix specific BOM: a raw SQL write, not by chat (TASKS-501 A4;
                # the REST api_force_fix_bom stays System Manager only).
                if chat_guard.word(query_lower, "force") and bom_match:
                    return {"success": False, "error": chat_guard.NOT_BY_CHAT}
                
                # Check/fix single item
                elif item_match:
                    items_str = item_match.group(1)
                    items = [i.strip() for i in items_str.split(",")]
                    
                    # TASKS-501 A4: "fix bom" writes only when confirmed; the
                    # author's BOM rights are asked again at each write.
                    auto_fix = chat_guard.word(query_lower, "fix bom") and is_confirm
                    if chat_guard.word(query_lower, "fix bom"):
                        chat_guard.require("BOM", "write")
                        chat_guard.require("BOM", "submit")
                        chat_guard.require("BOM", "cancel")
                        chat_guard.require("BOM", "create")
                    
                    if len(items) == 1:
                        result = check_and_fix_item(items[0], auto_fix=auto_fix)
                        
                        msg = f"🏭 **BOM LABEL CHECK FOR {items[0]}**\n\n"
                        msg += f"  Label Item: `{result['label_code']}` {'✅ Exists' if result['label_exists'] else '❌ Missing'}\n"
                        msg += f"  BOMs Found: {len(result['boms_found'])}\n\n"
                        
                        if result['boms_fixed']:
                            msg += "**Fixed:**\n"
                            for fix in result['boms_fixed']:
                                msg += f"  ✅ {fix['bom']}: {fix['action']}\n"
                        
                        if result['boms_skipped']:
                            msg += "\n**Skipped/Pending:**\n"
                            for skip in result['boms_skipped']:
                                msg += f"  ⏭️ {skip['bom']}: {skip['reason']}\n"
                        
                        if result['errors']:
                            msg += "\n**Errors:**\n"
                            for err in result['errors']:
                                msg += f"  ❌ {err}\n"
                        
                        if not auto_fix and any(s.get('action_needed') for s in result.get('boms_skipped', [])):
                            msg += "\n💡 Use `@ai fix bom for " + items[0] + "` to auto-fix"
                        
                        if chat_guard.word(query_lower, "fix bom") and not auto_fix:
                            return {"requires_confirmation": True, "preview": msg}
                        return {"success": True, "message": msg}
                    else:
                        # Multiple items
                        result = fix_multiple_items(items, auto_fix=auto_fix)
                        
                        msg = f"🏭 **BOM LABEL BULK CHECK** ({result['mode']})\n\n"
                        msg += f"  Items: {result['total_items']}\n"
                        msg += f"  BOMs Fixed: {result['boms_fixed']}\n"
                        msg += f"  BOMs Skipped: {result['boms_skipped']}\n"
                        msg += f"  Errors: {result['errors']}\n"
                        
                        if not auto_fix:
                            msg += "\n💡 Use `@ai fix bom for items ...` to auto-fix"
                        
                        if chat_guard.word(query_lower, "fix bom") and not auto_fix:
                            return {"requires_confirmation": True, "preview": msg}
                        return {"success": True, "message": msg}
                
                else:
                    return {
                        "success": True,
                        "message": """🏭 **BOM LABEL FIXER**

**Commands:**
• `@ai check bom for 0302` - Check single item
• `@ai fix bom for 0302` - Auto-fix single item
• `@ai check bom for items 0302, 0417, 0433` - Check multiple
• `@ai fix bom for items 0302, 0417, 0433` - Fix multiple

**How it works:**
1. Checks if label item (LBLxxxx) exists
2. Finds all BOMs for the item
3. Draft BOMs: Adds label directly
4. Submitted BOMs: Cancel → Amend → Add Label → Submit
5. Cancelled BOMs: Suggests creating new version"""
                    }
                    
            except chat_guard.ChatRefused as refused:
                return {"success": False, "error": str(refused)}
            except Exception as e:
                return {"success": False, "error": f"BOM Fixer Error: {str(e)}"}
        
        # ==================== END BOM LABEL FIXER ====================
        
        # ==================== BOM CANCEL / REVERT TO DRAFT ====================
        
        # Cancel BOM or Revert cancelled BOM to Draft
        bom_match = re.search(r'(BOM-[^\s]+)', query, re.IGNORECASE)
        if bom_match and chat_guard.word(query_lower, "revert", "to draft", "undraft"):
            # TASKS-501 A4: the revert wrote docstatus by raw SQL; not by chat.
            return {"success": False, "error": chat_guard.NOT_BY_CHAT}
        if bom_match and chat_guard.word(query_lower, "cancel"):
            try:
                bom_name = bom_match.group(1)
                chat_guard.require("BOM", "read", bom_name)  # TASKS-501 A4
                bom = frappe.get_doc("BOM", bom_name)
                
                # Case 1: Cancel submitted BOM
                if bom.docstatus == 1:
                    chat_guard.require("BOM", "cancel", bom_name)
                    if not is_confirm:
                        return {
                            "requires_confirmation": True,
                            "preview": f"⚠️ **CANCEL BOM {bom_name}?**\n\n  Item: {bom.item}\n  Status: Submitted\n\nThis will cancel the BOM. Say 'confirm' or use `!` prefix."
                        }
                    
                    chat_guard.guard("BOM", "cancel", bom)
                    bom.cancel()
                    frappe.db.commit()
                    return {
                        "success": True,
                        "message": f"✅ BOM **{bom_name}** has been cancelled."
                    }
                
                # Case 3: Already in the target state
                if bom.docstatus == 0:
                    return {"success": True, "message": f"BOM **{bom_name}** is already in Draft status."}
                
                if bom.docstatus == 2:
                    return {"success": True, "message": f"BOM **{bom_name}** is already Cancelled."}
                
                
            except chat_guard.ChatRefused as refused:
                return {"success": False, "error": str(refused)}
            except Exception as e:
                return {"success": False, "error": f"BOM operation failed: {str(e)}"}
        
        # ==================== END BOM CANCEL / REVERT ====================

        return None
