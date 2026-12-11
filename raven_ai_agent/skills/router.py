"""
Skill Router for Raven AI Agent
================================
Routes incoming messages to appropriate skills based on triggers and patterns.
"""

import frappe
from raven_ai_agent.api.app_log import app_logger  # TASKS-490 A1
from typing import Dict, List, Optional, Any

from raven_ai_agent.skills.framework import (  # TASKS-502 A7.1 / A7.5
    disabled_skill_codes,
    names_a_document,
    norm_skill_code,
    trigger_regex,
    word_search,
)


class SkillRouter:
    """
    Routes incoming queries to the appropriate skill handler.
    
    Skills register themselves with triggers (keywords) and patterns (regex).
    The router matches incoming queries and delegates to the best matching skill.
    """
    
    def __init__(self):
        self.skills: Dict[str, Any] = {}
        self._load_skills()
    
    def _load_skills(self):
        """R2: load every skill from the framework SkillRegistry — single
        source of truth. The old hardcoded import block silently diverged
        from the registry (coa_validator was reachable here but invisible
        to the V2 pipeline for months). Registry discovery + the
        AI Skill Registry doctype is_active flag now govern both routers."""
        try:
            from raven_ai_agent.skills.framework import get_registry

            registry = get_registry()
            for name, skill_class in registry.get_all().items():
                try:
                    skill = skill_class()
                    self.skills[getattr(skill, "name", name)] = skill
                except Exception as exc:  # noqa: BLE001
                    app_logger().warning(
                        f"[SkillRouter] could not instantiate {name}: {type(exc).__name__}"
                    )
        except Exception as exc:  # noqa: BLE001
            app_logger().error(f"[SkillRouter] registry load failed: {type(exc).__name__}")

    def route(self, query: str, context: Dict = None) -> Optional[Dict]:
        """
        Route a query to the best matching skill.
        
        Args:
            query: User's input query
            context: Session context
            
        Returns:
            Response dict from the handling skill, or None if no match
        """
        context = context or {}
        # TASKS-501 J1: whether a skill was called, and the class of what it
        # raised (route() answers None for both "no skill" and "raised")
        self.last_called = None
        self.last_error = None
        
        # Find matching skills
        matches = []
        off = disabled_skill_codes()  # TASKS-502 A7.5: the switch, here too
        
        for skill in self.skills.values():
            if norm_skill_code(getattr(skill, "name", "")) in off:
                continue
            score = _score(skill, query)
            if score > 0:
                matches.append((skill, score))
        
        if not matches:
            return None
        
        # Sort by score (and priority as tiebreaker)
        matches.sort(key=lambda x: (x[1], getattr(x[0], 'priority', 50)), reverse=True)
        
        # Execute best match
        best_skill = matches[0][0]
        app_logger().info(f"[SkillRouter] Calling skill: {best_skill.name}")
        self.last_called = getattr(best_skill, "name", "skill")
        try:
            result = best_skill.handle(query, context)
            if isinstance(result, dict):
                result.setdefault("skill", getattr(best_skill, "name", "skill"))
            app_logger().info(
                f"[SkillRouter] Skill result: {type(result).__name__}, "
                f"handled={bool(result.get('handled')) if isinstance(result, dict) else '-'}"
            )
            return result
        except Exception as e:
            app_logger().error(f"[SkillRouter] Error in skill {best_skill.name}: {type(e).__name__}")
            self.last_error = e
            return None
    
    def can_handle(self, query: str) -> bool:
        """Check if any skill that is switched on can handle this query."""
        off = disabled_skill_codes()
        return any(
            _score(skill, query) > 0
            for skill in self.skills.values()
            if norm_skill_code(getattr(skill, "name", "")) not in off
        )


def _score(skill, query: str) -> int:
    """The V1 score: +10 per trigger and +20 per pattern found.
    TASKS-502 A7.1: the V2 rules apply here too: whole words, and a
    sentence that names a document, an item, a lot or an order needs a
    pattern or two different trigger words of the skill."""
    patterns = sum(1 for p in (getattr(skill, "patterns", None) or []) if word_search(p, query))
    hits = (
        skill.trigger_hits(query)
        if hasattr(skill, "trigger_hits")
        else [t for t in (skill.triggers or []) if (rx := trigger_regex(t)) and rx.search(query or "")]
    )
    if not patterns and len(hits) < 2 and names_a_document(query):
        return 0
    return 10 * len(hits) + 20 * patterns
