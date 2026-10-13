import json
import logging
from app.models import ClassificationResult, CategoryEnum, PriorityEnum, SentimentEnum
from app.services.llm_client import llm_client

logger = logging.getLogger(__name__)

CLASSIFIER_SYSTEM_PROMPT = """You are an automated Customer Inquiry Classification and Email Routing Policy AI.
Follow the official corporate inquiry automation policy rules:

1. CLASSIFICATION CATEGORIES (Exact allowed values):
- Sales: Purchasing, product pricing, quotes, demo requests, evaluation, licensing, subscriptions, discounts, new customer inquiries.
- Support: Assistance with existing product/service/account, bugs, errors, login problems, technical issues, installation, how-to guides.
- Complaint: Dissatisfaction, poor service, employee behavior, damaged product, delayed service, repeated unresolved issues, escalation requests, serious service failure.
- Billing: Payment, invoices, charges, refunds, payment confirmation, tax invoices, billing info, financial transactions.
- Other: General inquiries, greetings, ambiguous messages not fitting above categories.

2. DECISION ORDER PRECEDENCE:
Incoming Message ->
- Step 1: Is it primarily a Complaint? (Where dissatisfaction or escalation is expressed, Complaint takes precedence over Support!).
- Step 2: Is it Billing? (Invoices, payments, refunds, incorrect charges).
- Step 3: Is it Sales? (Purchasing, pricing, demos, contracts).
- Step 4: Is it Support? (Technical help, bug fixing, login issues).
- Step 5: Otherwise Other.

3. MULTIPLE-INTENT RULE:
Identify the primary category and any relevant secondary category (e.g. Primary: Complaint, Secondary: Support or Billing).

4. PRIORITY & HUMAN ESCALATION RULES:
- High Priority: Serious complaint, legal threat, repeated unresolved issues, major service failure, security issue, significant financial dispute.
- Medium Priority: Normal complaint, routine product bug, billing problem, service issue.
- Low Priority: General information request, product information, routine questions.
- human_escalation_required: Set to true if confidence is low, message has conflicting intents, customer demands human rep, sensitive matter, exception to policy, or high risk.

Respond ONLY with valid JSON in this exact structure:
{
  "category": "Sales" | "Support" | "Complaint" | "Billing" | "Other",
  "secondary_category": "Support" | "Billing" | "Sales" | null,
  "confidence": 0.95,
  "summary": "Brief 1-line customer issue summary",
  "reasoning": "Explanation based on routing rules",
  "sentiment": "Positive" | "Neutral" | "Negative",
  "priority": "High" | "Medium" | "Low" | "Urgent",
  "human_escalation_required": false
}
"""

class EnquiryClassifier:
    def classify(self, message: str) -> ClassificationResult:
        prompt = f"Customer Message:\n\"\"\"{message}\"\"\"\n\nClassify according to policy rules:"
        try:
            raw_output = llm_client.get_completion(
                prompt=prompt,
                system_prompt=CLASSIFIER_SYSTEM_PROMPT,
                temperature=0.1
            )
            
            # Clean markdown codeblocks
            cleaned = raw_output.strip()
            if cleaned.startswith("```json"):
                cleaned = cleaned[7:]
            if cleaned.startswith("```"):
                cleaned = cleaned[3:]
            if cleaned.endswith("```"):
                cleaned = cleaned[:-3]
            cleaned = cleaned.strip()
            
            data = json.loads(cleaned)
            cat_str = data.get("category", "Other")
            if cat_str not in [e.value for e in CategoryEnum]:
                cat_str = "Other"

            prio_str = data.get("priority", "Medium")
            if prio_str not in [e.value for e in PriorityEnum]:
                prio_str = "Medium"

            sent_str = data.get("sentiment", "Neutral")
            if sent_str not in [e.value for e in SentimentEnum]:
                sent_str = "Neutral"

            return ClassificationResult(
                category=CategoryEnum(cat_str),
                secondary_category=data.get("secondary_category"),
                confidence=float(data.get("confidence", 0.9)),
                summary=data.get("summary", ""),
                reasoning=data.get("reasoning", "Classified by policy engine"),
                sentiment=SentimentEnum(sent_str),
                priority=PriorityEnum(prio_str),
                human_escalation_required=bool(data.get("human_escalation_required", False))
            )
        except Exception as e:
            logger.warning(f"Classification parse error ({e}), using fallback heuristic.")
            p_lower = message.lower()
            if any(k in p_lower for k in ["complaint", "angry", "terrible", "worst", "unacceptable", "sue", "legal"]):
                cat = CategoryEnum.COMPLAINT
                prio = PriorityEnum.HIGH
            elif any(k in p_lower for k in ["invoice", "refund", "charge", "billing", "receipt", "payment"]):
                cat = CategoryEnum.BILLING
                prio = PriorityEnum.MEDIUM
            elif any(k in p_lower for k in ["buy", "pricing", "cost", "enterprise", "quote", "demo", "sales"]):
                cat = CategoryEnum.SALES
                prio = PriorityEnum.HIGH
            elif any(k in p_lower for k in ["help", "bug", "error", "broken", "issue", "support", "not working", "login"]):
                cat = CategoryEnum.SUPPORT
                prio = PriorityEnum.MEDIUM
            else:
                cat = CategoryEnum.OTHER
                prio = PriorityEnum.LOW
                
            return ClassificationResult(
                category=cat,
                confidence=0.85,
                summary=message[:80],
                reasoning="Heuristic decision order fallback based on policy keywords.",
                sentiment=SentimentEnum.NEGATIVE if cat == CategoryEnum.COMPLAINT else SentimentEnum.NEUTRAL,
                priority=prio,
                human_escalation_required=(cat == CategoryEnum.COMPLAINT)
            )

classifier_service = EnquiryClassifier()
