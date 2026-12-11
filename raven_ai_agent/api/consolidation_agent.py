"""
Consolidation Agent - Google Always-On Memory Inspired
Run periodically to find connections between memories and generate insights

Phase 2 of Memory Enhancement Project
"""
import frappe
from raven_ai_agent.api.app_log import app_logger  # TASKS-490 A1
from raven_ai_agent.api import agent_role
import json
from typing import Dict, List
from datetime import datetime, timedelta
from raven_ai_agent.api import retry  # TASKS-490 review 4


class ConsolidationAgent:
    """
    Consolidation Agent - Reviews memories, finds connections, generates insights
    
    Runs on timer (default: every 30 minutes)
    - Reviews unconsolidated memories
    - Finds connections between memories
    - Generates cross-cutting insights
    - Compresses redundant information
    """

    def __init__(self, user: str = None, model: str = None):
        self.user = user
        # TASKS-475 G.1: kept for callers; the request names the model of the
        # provider as set (llm_call.call_llm), not this one.
        self.model = model
        # No SDK client and no settings read here: AI Agent Settings is read
        # in run_consolidation, after its switch.
        self.client = None
        self.settings = None
        self.error_ref = None

    def _load(self):
        """TASKS-475 G.1: ``enabled`` first, then AI Agent Settings strictly.

        Returns None when the run may go on, else the value the run returns.
        Off: nothing else is read, no memory is touched, no provider called.
        Unreadable: one Error Log row (E.4) and its ref. The old
        ``api_key``/``base_url`` fields, the environment and site config are
        never read; the providers as set are used through call_llm.
        """
        from raven_ai_agent.api import ai_settings

        if not ai_settings.job_may_run():
            return {"status": "disabled", "processed": 0}
        try:
            self.settings = ai_settings.load_settings()
        except ai_settings.AISettingsUnavailable as exc:
            self.error_ref = ai_settings.report_settings_failure(exc)
            return {
                "status": "settings_unreadable",
                "processed": 0,
                "error_ref": self.error_ref,
            }
        return None

    def run_consolidation(self, user: str = None, limit: int = 50):
        """
        Main consolidation job - call this on timer
        
        Args:
            user: Specific user to consolidate (None = all users). When set,
                it is the scope of the run: only that user's notes are read
                and touched (TASKS-475b ruling 1).
            limit: Max memories to process per run
        """
        self.user = user

        stop = self._load()  # TASKS-475 G.1: the switch before anything else
        if stop is not None:
            return stop

        # Get unconsolidated memories
        filters = {"consolidated": 0}
        if user:
            filters["user"] = user

        memories = frappe.get_list(
            "AI Memory",
            filters=filters,
            fields=["name", "user", "content", "importance", "importance_score", 
                    "entities", "topics", "memory_type", "source", "creation"],
            order_by="importance_score desc, creation desc",
            limit=limit
        )

        if not memories:
            return {"status": "no_memories", "processed": 0}

        # TASKS-475b ruling 1: a scoped run never widens. A row of another
        # user, however it came back, is dropped before anything reads it.
        if user:
            memories = [m for m in memories if m.get("user") == user]
            if not memories:
                return {"status": "no_memories", "processed": 0}

        # Group by user
        by_user = {}
        for mem in memories:
            u = mem.get("user")
            if u not in by_user:
                by_user[u] = []
            by_user[u].append(mem)

        total_insights = 0
        done = mem_done = 0

        # Process each user
        for user_id, user_memories in by_user.items():
            if not retry.has_room():
                # TASKS-493 A8: the web call's budget is spent: stop here,
                # with one row for the users not reached (none of their
                # notes is read or sent).
                return _budget_spent(done, len(by_user) - done, mem_done, total_insights)
            done += 1
            mem_done += len(user_memories)
            self.user = user_id
            try:
                insights = self._consolidate_user_memories(user_memories)
                total_insights += insights
            except Exception as e:
                app_logger().error(f"ConsolidationAgent: Error for {user_id}: {type(e).__name__}")

        return {
            "status": "completed",
            "users_processed": len(by_user),
            "memories_processed": len(memories),
            "insights_generated": total_insights
        }

    def _consolidate_user_memories(self, memories: List[Dict]) -> int:
        """Consolidate memories for a single user"""
        
        # Step 1: Find connections
        connections = self._find_connections(memories)

        # Step 2: Generate insights
        insights = self._generate_insights(memories, connections)

        # Step 3: Mark memories as consolidated
        for mem in memories:
            try:
                doc = frappe.get_doc("AI Memory", mem["name"])
                doc.consolidated = 1
                doc.consolidation_refs = json.dumps(connections.get(mem["name"], []))
                doc.save(ignore_permissions=True)
            except Exception:
                pass

        frappe.db.commit()
        return len(insights)

    def _find_connections(self, memories: List[Dict]) -> Dict[str, List[str]]:
        """
        Find connections between memories based on:
        - Shared entities
        - Shared topics
        - Temporal proximity
        - Semantic similarity
        """
        connections = {mem["name"]: [] for mem in memories}

        # Build entity/topic index
        entity_index = {}
        topic_index = {}

        for mem in memories:
            # Index entities
            if mem.get("entities"):
                for entity in mem["entities"].split(","):
                    entity = entity.strip().lower()
                    if entity:
                        if entity not in entity_index:
                            entity_index[entity] = []
                        entity_index[entity].append(mem["name"])

            # Index topics
            if mem.get("topics"):
                for topic in mem["topics"].split(","):
                    topic = topic.strip().lower()
                    if topic:
                        if topic not in topic_index:
                            topic_index[topic] = []
                        topic_index[topic].append(mem["name"])

        # Build connections
        for mem in memories:
            name = mem["name"]

            # Check entity matches
            if mem.get("entities"):
                for entity in mem["entities"].split(","):
                    entity = entity.strip().lower()
                    if entity and entity in entity_index:
                        for linked in entity_index[entity]:
                            if linked != name and linked not in connections[name]:
                                connections[name].append(linked)

            # Check topic matches
            if mem.get("topics"):
                for topic in mem["topics"].split(","):
                    topic = topic.strip().lower()
                    if topic and topic in topic_index:
                        for linked in topic_index[topic]:
                            if linked != name and linked not in connections[name]:
                                connections[name].append(linked)

        return connections

    def _generate_insights(self, memories: List[Dict], connections: Dict[str, List[str]]) -> List[str]:
        """Use LLM to generate cross-cutting insights from connected memories"""
        if not self.settings or len(memories) < 3:
            return []

        # Prepare memory summary for LLM
        memory_summaries = []
        for mem in memories[:20]:  # Limit for token budget
            summary = f"- [{mem.get('importance_score', 0.5):.1f}] {mem.get('content', '')[:200]}"
            if mem.get("entities"):
                summary += f" (entities: {mem.get('entities')})"
            memory_summaries.append(summary)

        prompt = f"""You are a memory consolidation system. Analyze these memories and find patterns, insights, and connections.

Memories:
{chr(10).join(memory_summaries)}

Respond with JSON only:
{{
    "insights": [
        {{
            "title": "<insight title>",
            "description": "<2-3 sentences explaining the insight>",
            "related_memories": [<indices of related memories>],
            "confidence": <float 0-1>
        }}
    ],
    "patterns": ["<pattern 1>", "<pattern 2>"],
    "recommendations": ["<actionable recommendation if any>"]
}}

Focus on:
1. Recurring themes or topics
2. Cause-effect relationships
3. User preferences or habits
4. Important decisions and their context
"""

        try:
            messages = [
                {"role": "system", "content": "You are a memory analysis assistant."},
                {"role": "user", "content": prompt}
            ]

            # TASKS-475 G.1: the providers as set, each failure logged (E.5).
            from raven_ai_agent.api import llm_call

            try:
                result_text, _used = llm_call.call_llm(
                    self.settings, messages, max_tokens=1000, temperature=0.3
                )
            except llm_call.ProviderCallFailed:
                return []

            # Parse JSON
            try:
                json_start = result_text.find('{')
                json_end = result_text.rfind('}') + 1
                if json_start >= 0 and json_end > json_start:
                    result = json.loads(result_text[json_start:json_end])

                    # Store insights as consolidated memories
                    for insight in result.get("insights", []):
                        self._store_insight(insight)

                    return result.get("insights", [])

            except (json.JSONDecodeError, ValueError):
                pass

        except Exception as e:
            app_logger().error(f"ConsolidationAgent: LLM error: {type(e).__name__}")

        return []

    def _store_insight(self, insight: dict):
        """Store generated insight as a memory"""
        content = f"💡 INSIGHT: {insight.get('title', 'Generated Insight')}\n\n{insight.get('description', '')}"

        doc = frappe.get_doc({
            "doctype": "AI Memory",
            "user": self.user,
            "content": content,
            "importance": "High" if insight.get("confidence", 0) > 0.7 else "Normal",
            "importance_score": insight.get("confidence", 0.5),
            "memory_type": "Summary",
            "source": "Consolidation Agent",
            "consolidated": 1
        })
        doc.insert(ignore_permissions=True)


BUDGET_SPENT_TITLE = "Consolidation stopped: budget spent"


def _budget_spent(done: int, left: int, memories: int, insights: int) -> dict:
    """TASKS-493 A8: one Error Log row (counts and the ref only) and the
    answer of a run stopped by its budget."""
    from raven_ai_agent.api import ai_settings, error_rows

    ref = ai_settings.new_ref()
    error_rows.log_error(
        title=f"{BUDGET_SPENT_TITLE} (ref {ref})",
        message=f"ref: {ref}\nusers processed: {int(done)}\nusers not reached: {int(left)}",  # TASKS-501 A6: counts
    )
    return {
        "status": "budget_spent",
        "ref": ref,
        "users_processed": done,
        "users_not_reached": left,
        "memories_processed": memories,
        "insights_generated": insights,
    }


def run_consolidation_job():
    """Entry point for scheduled job"""
    agent = ConsolidationAgent()
    return agent.run_consolidation()


# For manual trigger via API
@frappe.whitelist()
@retry.one_episode  # TASKS-490 review 4
def consolidate_all_users(user=None):
    """API endpoint to trigger consolidation.

    TASKS-475b ruling 1: the caller must hold AI Agent User or System
    Manager, checked first (403). A System Manager consolidates every user's
    notes, or only ``user``'s when named; anyone else only their own notes,
    and naming another user is refused (403). The run carries that scope.
    """
    scope = agent_role.consolidation_scope(user)
    # TASKS-475 G.1: the switch next; off answers that the agent is off
    # (unreadable: one Error Log row and the bilingual answer).
    from raven_ai_agent.api import ai_settings

    off = ai_settings.api_switched_off()
    if off is not None:
        return off
    return ConsolidationAgent(user=scope).run_consolidation(user=scope)
