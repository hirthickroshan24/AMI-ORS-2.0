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
        "section": "Enterprise & Pro Plans",
        "text": (
            "Enterprise Plan includes a dedicated account manager, 99.99% uptime SLA, custom SSO/SAML, "
            "24/7 priority support, and custom AI agent workflows. Custom volume pricing starts at $499/month. "
            "Standard Pro Plan is $99/month for up to 15 team members and includes standard email support."
        ),
    },
    {
        "source": "troubleshooting_guide.txt",
        "section": "Login & Account Access Recovery",
        "text": (
            "If you cannot log into your account: (1) Verify Caps Lock is off and confirm your registered email address, "
            "(2) Clear browser cache and session cookies or test in an incognito window, "
            "(3) Use 'Forgot Password' on the login screen to trigger a password reset link, and "
            "(4) Check if MFA/2FA codes are synced. If your account remains locked after 5 failed attempts, "
            "wait 15 minutes or request Technical Support assistance."
        ),
    },
    {
        "source": "troubleshooting_guide.txt",
        "section": "API Key & Authentication Timeout Errors",
        "text": (
            "For authentication and connection timeout errors: (1) Verify your API key is valid, active, and not expired or revoked, "
            "(2) Confirm outbound HTTPS access to the API endpoint, (3) Check timeout thresholds and retry configuration, "
            "and (4) Restart the application service after updating environment variables."
        ),
    },
    {
        "source": "refund_and_cancellation_policy.txt",
        "section": "30-Day Refund & Double-Charge Review",
        "text": (
            "Customers may request a refund review within 30 days of subscription purchase, for duplicate/double charges, "
            "or for damaged goods. AI support assistants log the ticket and route billing disputes to the Billing & Finance team; "
            "final refund approvals and credit adjustments are processed exclusively by authorized human Billing specialists."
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
                    seen = set()
                    for m in res.matches:
                        md = m.metadata or {}
                        text = md.get("text", "")
                        source = md.get("source", "pinecone_kb")
                        section = md.get("section")
                        page = md.get("page")
                        score = round(float(m.score), 3)
                        dedup_key = (source, section or "", text[:80])
                        if not text or score <= 0.1 or dedup_key in seen:
                            continue
                        seen.add(dedup_key)
                        matches.append(
                            {
                                "id": m.id,
                                "score": score,
                                "source": source,
                                "page": page,
                                "section": section,
                                "excerpt": text[:240] + ("..." if len(text) > 240 else ""),
                                "text": text,
                            }
                        )
                    if matches:
                        return matches[:top_k]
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
                pages = ingestion_service.extract_pages_from_path(file_path)
                chunks = ingestion_service.chunk_pages(pages, file_path.name, chunk_size=140, overlap=20)
                for c in chunks:
                    candidate_chunks.append(
                        {
                            "id": c.doc_id,
                            "source": c.source_name,
                            "page": c.metadata.get("page"),
                            "section": c.metadata.get("section"),
                            "text": c.text,
                        }
                    )
            except Exception as e:
                logger.warning(f"Could not read KB file '{file_path.name}': {e}")

        # 2. Include built-in operational KB docs (troubleshooting, plans, refunds)
        for idx, item in enumerate(DEFAULT_BUILT_IN_KB):
            candidate_chunks.append(
                {
                    "id": f"{item['source']}_{idx}",
                    "source": item["source"],
                    "page": None,
                    "section": item.get("section"),
                    "text": item["text"],
                }
            )

        # 3. Tokenized keyword + section weighting (ignores common stopwords)
        stopwords = {
            "the", "is", "at", "which", "on", "a", "an", "and", "or", "to", "for",
            "of", "in", "my", "i", "we", "me", "can", "you", "what", "how", "do",
            "this", "that", "was", "have", "been", "with", "are", "our", "your",
        }
        tokens = [t for t in re.findall(r"[a-z0-9]+", query.lower()) if len(t) > 2 and t not in stopwords]
        if not tokens:
            tokens = re.findall(r"[a-z0-9]+", query.lower())

        scored: List[Dict[str, Any]] = []
        for chunk in candidate_chunks:
            text_lower = chunk["text"].lower()
            sec_lower = (chunk.get("section") or "").lower()
            chunk_tokens = set(re.findall(r"[a-z0-9]+", text_lower + " " + sec_lower))
            exact_hits = sum(1 for t in tokens if t in chunk_tokens)
            section_bonus = sum(0.35 for t in tokens if sec_lower and t in sec_lower)
            substring_hits = sum(0.4 for t in tokens if t not in chunk_tokens and t in text_lower)
            raw_score = (exact_hits + section_bonus + substring_hits) / max(len(tokens), 1)
            score = round(min(raw_score, 1.0), 3)
            if score <= 0.0:
                continue

            excerpt = chunk["text"][:240] + ("..." if len(chunk["text"]) > 240 else "")
            scored.append(
                {
                    "id": chunk["id"],
                    "score": score,
                    "source": chunk["source"],
                    "page": chunk.get("page"),
                    "section": chunk.get("section"),
                    "excerpt": excerpt,
                    "text": chunk["text"],
                }
            )

        scored.sort(key=lambda x: x["score"], reverse=True)

        # Deduplicate redundant chunks from same source + section/prefix
        deduped: List[Dict[str, Any]] = []
        seen_keys = set()
        for item in scored:
            key = (item["source"], item.get("section") or "", item["excerpt"][:70])
            if key in seen_keys:
                continue
            seen_keys.add(key)
            deduped.append(item)
            if len(deduped) >= top_k:
                break

        return deduped


kb_tool = PineconeKnowledgeBaseTool()


class RAGReplyGenerator:
    """Helper RAG reply generator backed by SQLite memory and hybrid KB tool."""

    def generate_reply(self, enquiry: EnrichedEnquiry, user_message: str) -> Dict[str, Any]:
        kb_results = kb_tool.search(user_message, top_k=3)
        kb_context_text = "\n\n".join(
            [
                f"[Source: {k['source']}"
                + (f" | Page {k['page']}" if k.get("page") else "")
                + (f" | Section: {k['section']}" if k.get("section") else "")
                + f"]\n{k['text']}"
                for k in kb_results
                if k["text"]
            ]
        )
        history_text = memory_store.format_history_prompt(enquiry.session_id)

        system_prompt = f"""You are a helpful AI Customer Support Agent.
Category: {enquiry.category.value} | Priority: {enquiry.priority.value} | Sentiment: {enquiry.sentiment.value}
Follow company policy strictly:
- Do not invent prices, order details, or policies not present in the Knowledge Base Context.
- Never promise refunds or policy exceptions directly.

Retrieved Knowledge Base Context:
{kb_context_text if kb_context_text else "No specific documents matched."}
"""
        full_prompt = f"""Conversation History:
{history_text}

Customer: {enquiry.user_name} ({enquiry.user_email})
Ticket ID: {enquiry.enquiry_id}
Customer Enquiry: {user_message}

Respond concisely with actionable guidance:"""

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
