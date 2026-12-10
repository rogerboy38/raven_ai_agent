"""
Vector Search Utilities for AI Memory
Uses OpenAI embeddings with cosine similarity
"""
import frappe
from raven_ai_agent.api import agent_role
import json
import numpy as np
from typing import List, Dict, Optional
from openai import OpenAI
from raven_ai_agent.api import retry  # TASKS-490 review 4


# TASKS-473 F.5 (8): what the whitelisted APIs below answer, in English and
# Spanish, when embeddings have no provider: OpenAI is neither the default nor
# the fallback provider in AI Agent Settings, or it has no key.
VECTOR_NOT_CONFIGURED_REPLY = (
    "Vector search needs OpenAI as the default or fallback provider in AI "
    "Agent Settings, with its key. / "
    "La búsqueda vectorial necesita OpenAI como proveedor predeterminado o de "
    "respaldo en AI Agent Settings, con su clave."
)


class VectorStoreUnavailable(ValueError):
    """No provider for embeddings as AI Agent Settings stand (a ValueError,
    as before, for the callers that catch one)."""


class EmbeddingFailed(Exception):
    """An embedding request failed and its one Error Log row is written.

    TASKS-473b point 2. Carries the ref and the status only: the SDK's own
    message can echo the request, so it is not kept (raised ``from None``).
    """

    def __init__(self, ref: str, status: str):
        self.ref = ref
        self.status = status
        super().__init__(f"embedding request failed (ref {ref}, {status})")


class VectorStore:
    """Vector store for semantic memory search"""
    
    EMBEDDING_MODEL = "text-embedding-3-small"
    EMBEDDING_DIMENSIONS = 1536
    
    def __init__(self, api_key: str = None, ref: str = None):
        # TASKS-473b point 2: the request's ref, when the caller has one, for
        # the row an embedding failure writes; else each failure gets its own.
        self.ref = ref
        # TASKS-472 E.4: embeddings go to OpenAI only when OpenAI is the
        # default or fallback provider as set, with the key decrypted from AI
        # Agent Settings. The old read (`settings.openai_api_key`) handed the
        # SDK the masked stars and sent every query to OpenAI regardless.
        if api_key is None:
            from raven_ai_agent.api import ai_settings
            settings = ai_settings.load_settings()
            if "openai" in ai_settings.providers_in_use(settings):
                api_key = settings.get("openai_api_key")
        if not api_key:
            raise VectorStoreUnavailable("Vector search needs OpenAI as the default or fallback provider, with its key")
        # TASKS-475e ruling 5: explicit base URL, nothing from OPENAI_* env.
        from raven_ai_agent.providers.openai_client import OPENAI_BASE_URL, build_client
        self.client = build_client(OpenAI, api_key, OPENAI_BASE_URL)
    
    def _embed(self, input, pick):
        """One embedding request; a failure writes ONE Error Log row.

        TASKS-473b point 2. The row is written here, at the call site, after
        the SDK has done its own retries: one failed request is one row
        (E.5 style: provider, model, status, ref, exception class; no key,
        no text), however many attempts the SDK made. A response that cannot
        be read is a failure too ("parse error").
        """
        try:
            from raven_ai_agent.api import retry
            from raven_ai_agent.providers.openai_client import CLIENT_READ_TIMEOUT

            # TASKS-490 A5: connection failures and timeouts retried by the
            # one helper; still one row per failed request.
            response = retry.call(
                lambda attempt: self.client.embeddings.create(
                    model=self.EMBEDDING_MODEL,
                    input=input,
                    timeout=attempt.httpx_timeout(CLIENT_READ_TIMEOUT),
                ),
                self.settings if isinstance(getattr(self, "settings", None), dict) else None,
            )
            return pick(response)
        except Exception as exc:
            from raven_ai_agent.api import ai_settings, llm_call
            ref = self.ref or ai_settings.new_ref()
            status = llm_call.log_provider_error(
                "openai", self.EMBEDDING_MODEL, exc, ref
            )
            raise EmbeddingFailed(ref, status) from None

    def get_embedding(self, text: str) -> List[float]:
        """Generate embedding for text"""
        return self._embed(text, lambda r: r.data[0].embedding)
    
    def get_embeddings_batch(self, texts: List[str]) -> List[List[float]]:
        """Generate embeddings for multiple texts"""
        return self._embed(texts, lambda r: [item.embedding for item in r.data])
    
    @staticmethod
    def cosine_similarity(a: List[float], b: List[float]) -> float:
        """Calculate cosine similarity between two vectors"""
        a = np.array(a)
        b = np.array(b)
        return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))
    
    def store_memory_with_embedding(
        self,
        user: str,
        content: str,
        importance: str = "Normal",
        memory_type: str = "Fact",
        source: str = None
    ) -> str:
        """Store memory with its embedding"""
        embedding = self.get_embedding(content)
        
        doc = frappe.get_doc({
            "doctype": "AI Memory",
            "user": user,
            "content": content,
            "importance": importance,
            "memory_type": memory_type,
            "source": source or "Conversation",
            "embedding": json.dumps(embedding)
        })
        doc.insert(ignore_permissions=True)
        frappe.db.commit()
        return doc.name
    
    def search_similar(
        self,
        user: str,
        query: str,
        limit: int = 5,
        similarity_threshold: float = 0.7,
        importance_filter: List[str] = None
    ) -> List[Dict]:
        """Search for similar memories using vector similarity"""
        
        # Get query embedding
        query_embedding = self.get_embedding(query)
        
        # Build filters
        filters = {"user": user}
        if importance_filter:
            filters["importance"] = ["in", importance_filter]
        
        # Get all memories with embeddings for this user
        memories = frappe.get_list(
            "AI Memory",
            filters=filters,
            fields=["name", "content", "importance", "memory_type", "source", "embedding", "creation"]
        )
        
        # Calculate similarities
        results = []
        for memory in memories:
            if not memory.embedding:
                continue
            
            try:
                stored_embedding = json.loads(memory.embedding)
                similarity = self.cosine_similarity(query_embedding, stored_embedding)
                
                if similarity >= similarity_threshold:
                    results.append({
                        "name": memory.name,
                        "content": memory.content,
                        "importance": memory.importance,
                        "memory_type": memory.memory_type,
                        "source": memory.source,
                        "similarity": round(similarity, 4),
                        "creation": memory.creation
                    })
            except (json.JSONDecodeError, TypeError):
                continue
        
        # Sort by similarity and return top results
        results.sort(key=lambda x: x["similarity"], reverse=True)
        return results[:limit]
    
    def update_missing_embeddings(self, user: str = None, batch_size: int = 50):
        """Backfill embeddings for memories that don't have them"""
        filters = {"embedding": ["is", "not set"]}
        if user:
            filters["user"] = user
        
        memories = frappe.get_list(
            "AI Memory",
            filters=filters,
            fields=["name", "content"],
            limit=batch_size
        )
        
        if not memories:
            return 0
        
        # Get embeddings in batch
        contents = [m.content for m in memories]
        embeddings = self.get_embeddings_batch(contents)
        
        # Update each memory
        for memory, embedding in zip(memories, embeddings):
            frappe.db.set_value(
                "AI Memory",
                memory.name,
                "embedding",
                json.dumps(embedding)
            )
        
        frappe.db.commit()
        return len(memories)
    
    def find_duplicates(self, user: str, threshold: float = 0.95) -> List[Dict]:
        """Find potential duplicate memories"""
        memories = frappe.get_list(
            "AI Memory",
            filters={"user": user, "embedding": ["is", "set"]},
            fields=["name", "content", "embedding"]
        )
        
        duplicates = []
        checked = set()
        
        for i, mem1 in enumerate(memories):
            if mem1.name in checked:
                continue
            
            emb1 = json.loads(mem1.embedding)
            
            for mem2 in memories[i+1:]:
                if mem2.name in checked:
                    continue
                
                emb2 = json.loads(mem2.embedding)
                similarity = self.cosine_similarity(emb1, emb2)
                
                if similarity >= threshold:
                    duplicates.append({
                        "memory_1": mem1.name,
                        "memory_2": mem2.name,
                        "content_1": mem1.content,
                        "content_2": mem2.content,
                        "similarity": round(similarity, 4)
                    })
                    checked.add(mem2.name)
        
        return duplicates


# Frappe API wrappers
#
# TASKS-472 (second read, finding 3): each whitelisted wrapper honours AI Agent
# Settings.enabled before it builds a VectorStore. Switched off, it returns the
# same value as the agent's other whitelisted APIs (ai_settings.
# api_switched_off: success False, error "AI_AGENT_DISABLED", the bilingual
# sentence) and no embedding is requested; a switch that cannot be read gives
# one Error Log row and the bilingual "could not be read" answer.


def _switched_off():
    from raven_ai_agent.api import ai_settings

    return ai_settings.api_switched_off()


def _embedding_failed_answer(exc: "EmbeddingFailed") -> Dict:
    """TASKS-473b point 2: what the APIs return after an embedding failure.

    Its row is already written; the caller gets the bilingual provider
    answer with that row's ref, and no exception (which Frappe would log a
    second time, with the request in the traceback).
    """
    from raven_ai_agent.api import llm_call

    failed = llm_call.ProviderCallFailed(exc.ref, [exc.status])
    return {
        "success": False,
        "error": "PROVIDER_ERROR",
        "error_ref": exc.ref,
        "response": llm_call.provider_failed_reply(failed),
    }


def _store_or_answer():
    """(VectorStore, None), or (None, the answer) when it cannot be built.

    TASKS-473 F.5 (8): switched on, the APIs answer instead of raising. No
    provider for embeddings gives the bilingual VECTOR_NOT_CONFIGURED_REPLY;
    AI Agent Settings that cannot be read give one Error Log row and the
    bilingual "could not be read" answer (E.4).
    """
    from raven_ai_agent.api import ai_settings

    try:
        return VectorStore(), None
    except ai_settings.AISettingsUnavailable as exc:
        return None, ai_settings.unreadable_api_response(exc)
    except VectorStoreUnavailable:
        return None, {
            "success": False,
            "error": "VECTOR_PROVIDER_NOT_CONFIGURED",
            "response": VECTOR_NOT_CONFIGURED_REPLY,
        }


@frappe.whitelist()
@retry.one_episode  # TASKS-490 review 4
def vector_search(user: str, query: str, limit: int = 5) -> List[Dict]:
    """API endpoint for vector search"""
    agent_role.require_agent_role()
    off = _switched_off()
    if off is not None:
        return off
    store, answer = _store_or_answer()
    if answer is not None:
        return answer
    try:
        # TASKS-493 A6: the session user unless System Manager
        return store.search_similar(agent_role.own_user(user), query, limit=int(limit))
    except EmbeddingFailed as exc:
        return _embedding_failed_answer(exc)


@frappe.whitelist()
@retry.one_episode  # TASKS-490 review 4
def store_with_embedding(
    user: str,
    content: str,
    importance: str = "Normal",
    memory_type: str = "Fact",
    source: str = None
) -> str:
    """API endpoint to store memory with embedding"""
    agent_role.require_agent_role()
    off = _switched_off()
    if off is not None:
        return off
    store, answer = _store_or_answer()
    if answer is not None:
        return answer
    try:
        # TASKS-493 A6: never filed under another user's name
        return store.store_memory_with_embedding(
            agent_role.own_user(user), content, importance, memory_type, source
        )
    except EmbeddingFailed as exc:
        return _embedding_failed_answer(exc)


@frappe.whitelist()
@retry.one_episode  # TASKS-490 review 4
def backfill_embeddings(user: str = None) -> Dict:
    """API endpoint to backfill missing embeddings"""
    agent_role.require_agent_role()
    off = _switched_off()
    if off is not None:
        return off
    store, answer = _store_or_answer()
    if answer is not None:
        return answer
    try:
        count = store.update_missing_embeddings(agent_role.own_user(user))  # TASKS-493 A6
    except EmbeddingFailed as exc:
        return _embedding_failed_answer(exc)
    return {"updated": count}


@frappe.whitelist()
def find_duplicate_memories(user: str) -> List[Dict]:
    """API endpoint to find duplicate memories"""
    agent_role.require_agent_role()
    off = _switched_off()
    if off is not None:
        return off
    store, answer = _store_or_answer()
    if answer is not None:
        return answer
    return store.find_duplicates(agent_role.own_user(user))  # TASKS-493 A6
