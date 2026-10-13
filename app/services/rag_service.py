import logging
from typing import List, Dict, Any, Optional
from app.config import get_settings
from app.models import EnrichedEnquiry
from app.services.llm_client import llm_client

logger = logging.getLogger(__name__)

class ConversationalMemory:
    """Node: Memory (conversation history buffer per session)"""
    def __init__(self, max_turns: int = 6):
        self.max_turns = max_turns
        self.sessions: Dict[str, List[Dict[str, str]]] = {}

    def add_message(self, session_id: str, role: str, content: str):
        if session_id not in self.sessions:
            self.sessions[session_id] = []
        self.sessions[session_id].append({"role": role, "content": content})
        if len(self.sessions[session_id]) > self.max_turns * 2:
            self.sessions[session_id] = self.sessions[session_id][-self.max_turns * 2:]

    def get_history(self, session_id: str) -> List[Dict[str, str]]:
        return self.sessions.get(session_id, [])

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
    """Node: Tool -> Knowledge Base (connected to Query Embeddings)"""
    def __init__(self):
        self.settings = get_settings()

    def search(self, query: str, top_k: int = 3) -> List[Dict[str, Any]]:
        self.settings = get_settings()
        api_key = self.settings.PINECONE_API_KEY
        index_name = self.settings.PINECONE_INDEX_NAME

        # If Pinecone is configured, query Pinecone index
        if api_key and index_name:
            try:
                from pinecone import Pinecone
                pc = Pinecone(api_key=api_key)
                # Check if index exists
                existing_indexes = [idx.name for idx in pc.list_indexes()]
                if index_name in existing_indexes:
                    index = pc.Index(index_name)
                    # Generate query embeddings (Node: Query Embeddings)
                    query_vector = llm_client.get_embedding(query)
                    res = index.query(vector=query_vector, top_k=top_k, include_metadata=True)
                    
                    matches = []
                    for m in res.matches:
                        matches.append({
                            "id": m.id,
                            "score": float(m.score),
                            "text": m.metadata.get("text", "") if m.metadata else "",
                            "source": m.metadata.get("source", "knowledge_base") if m.metadata else "knowledge_base"
                        })
                    if matches:
                        return matches
            except Exception as e:
                logger.warning(f"Pinecone query error: {e}. Falling back to local knowledge base.")

        # Local fallback knowledge retrieval (from local KB files)
        return self._local_search(query, top_k=top_k)

    def _local_search(self, query: str, top_k: int = 3) -> List[Dict[str, Any]]:
        from pathlib import Path
        kb_dir = Path(__file__).resolve().parent.parent.parent / "data" / "knowledge_base"
        kb_dir.mkdir(parents=True, exist_ok=True)
        
        # Look for documents in kb_dir
        docs = []
        for file in kb_dir.glob("*.txt"):
            try:
                content = file.read_text(encoding="utf-8")
                docs.append({"source": file.name, "text": content})
            except Exception:
                pass

        if not docs:
            # Default built-in knowledge base items
            docs = [
                {
                    "source": "pricing_and_plans.txt",
                    "text": "Enterprise Plan includes dedicated account manager, 99.99% SLA, custom SSO/SAML, 24/7 priority support, and custom AI agent workflows. Contact sales for custom volume pricing starting at $499/mo."
                },
                {
                    "source": "troubleshooting_guide.txt",
                    "text": "For authentication and connection errors, ensure your API keys are updated in the configuration settings. Restart the service after modifying environment variables."
                },
                {
                    "source": "refund_and_cancellation_policy.txt",
                    "text": "Customers may request a full refund within 30 days of subscription purchase. Contact customer relations or submit a complaint ticket with your account ID for priority processing."
                }
            ]

        # Simple keyword ranking
        query_words = set(query.lower().split())
        scored = []
        for d in docs:
            text_lower = d["text"].lower()
            overlap = sum(1 for w in query_words if w in text_lower)
            score = overlap / max(len(query_words), 1)
            scored.append({"id": d["source"], "score": round(score, 2), "text": d["text"], "source": d["source"]})

        scored.sort(key=lambda x: x["score"], reverse=True)
        return scored[:top_k]

kb_tool = PineconeKnowledgeBaseTool()

class RAGReplyGenerator:
    """Node: Generate Reply (connected to Reply Model, Memory, Tool: Knowledge Base)"""
    def generate_reply(self, enquiry: EnrichedEnquiry, user_message: str) -> Dict[str, Any]:
        # 1. Retrieve Knowledge Base context via Pinecone Tool & Query Embeddings
        kb_results = kb_tool.search(user_message, top_k=2)
        kb_context_text = "\n\n".join([f"[Source: {k['source']}]\n{k['text']}" for k in kb_results if k['text']])

        # 2. Get conversational memory
        history_text = memory_store.format_history_prompt(enquiry.session_id)

        # 3. Construct system prompt
        system_prompt = f"""You are an elite, highly professional AI Customer Support Agent.
Category of this enquiry: {enquiry.category.value}
Assigned Priority: {enquiry.priority.value}
Detected Customer Sentiment: {enquiry.sentiment.value}

Guidelines:
1. Provide a direct, courteous, and exceptionally helpful response.
2. If the category is Sales, enthusiastically address their interest and offer to connect them with our enterprise sales reps.
3. If the category is Support, provide clear, step-by-step guidance.
4. If the category is Complaint, offer sincere empathy, assure them the issue is logged under ticket #{enquiry.enquiry_id}, and explain that senior management has been notified.
5. Use the retrieved Knowledge Base information when relevant to answer accurately.

Retrieved Knowledge Base Context:
{kb_context_text if kb_context_text else "No specific documents matched."}
"""

        full_prompt = f"""Conversation History:
{history_text}

Customer: {enquiry.user_name} ({enquiry.user_email})
Customer Enquiry: {user_message}

Please respond to the customer:"""

        # 4. Generate completion via Reply Model
        reply_text = llm_client.get_completion(
            prompt=full_prompt,
            system_prompt=system_prompt,
            temperature=0.4
        )

        # 5. Update Memory buffer
        memory_store.add_message(enquiry.session_id, "user", user_message)
        memory_store.add_message(enquiry.session_id, "assistant", reply_text)

        return {
            "reply": reply_text,
            "retrieved_sources": kb_results
        }

rag_service = RAGReplyGenerator()
