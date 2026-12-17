import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional
from app.config import BASE_DIR, get_settings
from app.database import db_manager
from app.models import EnrichedEnquiry
from app.services.ingestion_service import ALLOWED_KB_EXTENSIONS, ingestion_service
from app.services.llm_client import llm_client

logger = logging.getLogger(__name__)

DEFAULT_BUILT_IN_KB = [
    {
        "source": "pricing_and_plans.txt",
        "text": (
            "Enterprise Plan includes a dedicated account manager, 99.99% uptime SLA, custom SSO/SAML, "
            "24/7 priority support, and custom AI agent workflows. Custom volume pricing starts at $499/month. "
            "Standard Pro Plan is $99/month for up to 15 team members."
        ),
    },
    {
        "source": "troubleshooting_guide.txt",
        "text": (
            "For authentication and connection timeout errors: verify your API key is valid and active in Settings, "
            "confirm network access to the service endpoint, and restart the application after updating .env values. "
            "For login issues, clear browser session cookies or trigger a password reset."
        ),
    },
    {
        "source": "refund_and_cancellation_policy.txt",
        "text": (
            "Customers may request a refund review within 30 days of subscription purchase or for damaged goods. "
            "AI support assistants log refund requests and route them to Billing & Customer Relations; "
            "final refund approvals are handled by authorized human Billing specialists."
        ),
    },
]


class ConversationalMemory:
    """SQLite-backed conversation history buffer per session."""

    def __init__(self, max_turns: int = 6):
        self.max_turns = max_turns

    def add_message(self, session_id: str, role: str, content: str, enquiry_id: Optional[str] = None):
        db_manager.add_message(session_id=session_id, role=role, content=content, enquiry_id=enquiry_id)

    def get_history(self, session_id: str) -> List[Dict[str, str]]:
        return db_manager.get_session_messages(session_id=session_id, limit=self.max_turns * 2)

    def format_history_prompt(self, session_id: str) -> str:
        history = self.get_history(session_id)
        if not history:
            return "No previous messages in this conversation."
        lines = []
        for msg in history:
            role_label = "User" if msg["role"] == "user" else "Assistant"
            lines.append(f"{role_label}: {msg['content']}")
        return "\n".join(lines)


memory_store = ConversationalMemory()


class PineconeKnowledgeBaseTool:
    """Hybrid RAG Retrieval Tool: queries Pinecone if configured, with chunked local PDF/TXT search fallback."""

    def __init__(self):
        self.settings = get_settings()

    def search(self, query: str, top_k: int = 3) -> List[Dict[str, Any]]:
        self.settings = get_settings()
        api_key = self.settings.PINECONE_API_KEY
        index_name = self.settings.PINECONE_INDEX_NAME

        if api_key and index_name and not self.settings.OFFLINE_MOCK_MODE:
            try:
                from pinecone import Pinecone

                pc = Pinecone(api_key=api_key)
                existing_indexes = [idx.name for idx in pc.list_indexes()]
                if index_name in existing_indexes:
                    index = pc.Index(index_name)
                    query_vector = llm_client.get_embedding(query, dimension=1024)
                    res = index.query(vector=query_vector, top_k=top_k, include_metadata=True)

                    matches = []
                    for m in res.matches:
                        matches.append(
                            {
                                "id": m.id,
                                "score": round(float(m.score), 3),
                                "text": m.metadata.get("text", "") if m.metadata else "",
                                "source": m.metadata.get("source", "pinecone_kb") if m.metadata else "pinecone_kb",
                            }
                        )
                    if matches:
                        return matches
            except Exception as e:
                logger.warning(f"Pinecone query error ({e}); falling back to local chunked KB search.")

        return self._local_search(query, top_k=top_k)

    def _local_search(
        self, query: str, top_k: int = 3, kb_dir: Optional[Path] = None
    ) -> List[Dict[str, Any]]:
        target_dir = kb_dir or (BASE_DIR / "data" / "knowledge_base")
        target_dir.mkdir(parents=True, exist_ok=True)

        candidate_chunks: List[Dict[str, Any]] = []

        # 1. Load & chunk all supported files (.pdf, .txt, .md, etc.) from knowledge_base/
        for file_path in sorted(target_dir.iterdir()):
            if not file_path.is_file() or file_path.suffix.lower() not in ALLOWED_KB_EXTENSIONS:
                continue
            try:
                raw_text = ingestion_service.extract_text_from_path(file_path)
                chunks = ingestion_service.chunk_text(raw_text, file_path.name, chunk_size=140, overlap=25)
                for c in chunks:
                    candidate_chunks.append(
                        {
                            "id": c.doc_id,
                            "source": c.source_name,
                            "text": c.text,
                        }
                    )
            except Exception as e:
                logger.warning(f"Could not read KB file '{file_path.name}': {e}")

        # 2. Always include built-in baseline KB docs so sample FAQ doesn't hide core answers
        for item in DEFAULT_BUILT_IN_KB:
            candidate_chunks.append(
                {
                    "id": item["source"],
                    "source": item["source"],
                    "text": item["text"],
                }
            )

        # 3. Tokenized keyword + phrase scoring (ignores common stopwords)
        stopwords = {"the", "is", "at", "which", "on", "a", "an", "and", "or", "to", "for", "of", "in", "my", "i", "we", "me"}
        tokens = [t for t in re.findall(r"[a-z0-9]+", query.lower()) if len(t) > 2 and t not in stopwords]
        if not tokens:
            tokens = re.findall(r"[a-z0-9]+", query.lower())

        scored = []
        for chunk in candidate_chunks:
            text_lower = chunk["text"].lower()
            chunk_tokens = set(re.findall(r"[a-z0-9]+", text_lower))
            exact_hits = sum(1 for t in tokens if t in chunk_tokens)
            substring_hits = sum(0.5 for t in tokens if t not in chunk_tokens and t in text_lower)
            score = (exact_hits + substring_hits) / max(len(tokens), 1)
            scored.append(
                {
                    "id": chunk["id"],
                    "score": round(min(score, 1.0), 3),
                    "text": chunk["text"],
                    "source": chunk["source"],
                }
            )

        scored.sort(key=lambda x: x["score"], reverse=True)
        return scored[:top_k]


kb_tool = PineconeKnowledgeBaseTool()


class RAGReplyGenerator:
    """Legacy/Helper RAG reply generator backed by SQLite memory and hybrid KB tool."""

    def generate_reply(self, enquiry: EnrichedEnquiry, user_message: str) -> Dict[str, Any]:
        kb_results = kb_tool.search(user_message, top_k=3)
        kb_context_text = "\n\n".join(
            [f"[Source: {k['source']}]\n{k['text']}" for k in kb_results if k["text"]]
        )
        history_text = memory_store.format_history_prompt(enquiry.session_id)

        system_prompt = f"""You are a helpful AI Customer Support Agent.
Category: {enquiry.category.value} | Priority: {enquiry.priority.value} | Sentiment: {enquiry.sentiment.value}
Follow company policy strictly:
- Do not invent prices, order details, or policies not present in the Knowledge Base Context.
- Never promise refunds or policy exceptions directly; state that Billing/Human Specialists review such requests.

Retrieved Knowledge Base Context:
{kb_context_text if kb_context_text else "No specific documents matched."}
"""
        full_prompt = f"""Conversation History:
{history_text}

Customer: {enquiry.user_name} ({enquiry.user_email})
Ticket ID: {enquiry.enquiry_id}
Customer Enquiry: {user_message}

Respond concisely and helpfully:"""

        completion = llm_client.get_completion(
            prompt=full_prompt,
            system_prompt=system_prompt,
            temperature=0.3,
        )
        reply_text = completion["text"]
        memory_store.add_message(enquiry.session_id, "user", user_message, enquiry.enquiry_id)
        memory_store.add_message(enquiry.session_id, "assistant", reply_text, enquiry.enquiry_id)

        return {
            "reply": reply_text,
            "retrieved_sources": kb_results,
            "is_mock": completion["is_mock"],
        }


rag_service = RAGReplyGenerator()
