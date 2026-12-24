import json
import logging
import re
from app.models import CategoryEnum, ClassificationResult, PriorityEnum, SentimentEnum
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
Complaint > Billing > Sales > Support > Other.
NOTE: Classify as Complaint ONLY when dissatisfaction, poor service, damaged product, repeated failure, or escalation demand is expressed. A factual login/technical issue combined with a duplicate charge without complaint language is Support + Billing.

3. MULTIPLE-INTENT RULE:
Identify primary category and any relevant secondary_category.

4. PRIORITY & ESCALATION RULES:
- High/Urgent: Serious complaint, legal threat, repeated unresolved issues, major service failure, security issue, significant financial dispute.
- Medium: Normal complaint, routine product bug, billing problem, service issue.
- Low: General info request, greetings, routine questions.
- human_escalation_required: true if confidence < 0.7, conflicting intents, demand for human manager, legal threat, or policy exception.

Respond ONLY with valid JSON:
{
  "category": "Sales" | "Support" | "Complaint" | "Billing" | "Other",
  "secondary_category": "Support" | "Billing" | "Sales" | null,
  "confidence": 0.95,
  "summary": "Brief 1-line customer issue summary",
  "reasoning": "Concise policy justification",
  "sentiment": "Positive" | "Neutral" | "Negative",
  "priority": "High" | "Medium" | "Low" | "Urgent",
  "human_escalation_required": false
}
"""


class EnquiryClassifier:
    """Classifies customer messages according to Customer Inquiry Policy v1.0."""

    @staticmethod
    def _matches_any(text: str, keywords) -> bool:
        return any(re.search(r"\b" + re.escape(k) + r"\b", text) for k in keywords)

    @staticmethod
    def heuristic_classify(message: str) -> ClassificationResult:
        p_lower = message.lower()
        secondary = None

        is_complaint = EnquiryClassifier._matches_any(
            p_lower,
            [
                "complaint", "angry", "terrible", "worst", "unacceptable",
                "sue", "legal", "lawsuit", "damaged", "disappointed", "unhappy",
                "manager", "failing all", "ignored",
            ],
        )
        is_billing = EnquiryClassifier._matches_any(
            p_lower,
            [
                "invoice", "refund", "charge", "charged", "billing",
                "receipt", "payment", "tax", "double charge", "charged twice",
            ],
        )
        is_sales = EnquiryClassifier._matches_any(
            p_lower,
            ["buy", "purchase", "pricing", "price", "cost", "enterprise", "quote", "demo", "sales", "license", "upgrade"],
        )
        is_support = EnquiryClassifier._matches_any(
            p_lower,
            [
                "help", "bug", "error", "broken", "support",
                "not working", "login", "log in", "log into", "sign in", "signin",
                "password", "forgot", "reset", "locked", "unlock", "2fa", "mfa",
                "timeout", "fix", "port",
            ],
        )

        # Precedence: Complaint > Support+Billing (factual dual issue) / Billing > Sales > Support > Other
        if is_complaint:
            cat = CategoryEnum.COMPLAINT
            prio = (
                PriorityEnum.URGENT
                if EnquiryClassifier._matches_any(p_lower, ["sue", "legal", "lawsuit", "manager", "immediately"])
                else PriorityEnum.HIGH
            )
            if is_billing:
                secondary = CategoryEnum.BILLING.value
            elif is_support:
                secondary = CategoryEnum.SUPPORT.value
        elif is_support and is_billing:
            cat = CategoryEnum.SUPPORT
            secondary = CategoryEnum.BILLING.value
            prio = PriorityEnum.MEDIUM
        elif is_billing:
            cat = CategoryEnum.BILLING
            prio = PriorityEnum.MEDIUM
        elif is_sales:
            cat = CategoryEnum.SALES
            prio = PriorityEnum.HIGH
        elif is_support:
            cat = CategoryEnum.SUPPORT
            prio = PriorityEnum.MEDIUM
        else:
            cat = CategoryEnum.OTHER
            prio = PriorityEnum.LOW

        escalation = (
            cat == CategoryEnum.COMPLAINT
            or EnquiryClassifier._matches_any(p_lower, ["manager", "human", "supervisor", "sue", "legal", "lawsuit"])
        )
        return ClassificationResult(
            category=cat,
            secondary_category=secondary,
            confidence=0.85,
            summary=message.strip()[:80],
            reasoning=f"Policy classification matched {cat.value}" + (f" + {secondary}" if secondary else ""),
            sentiment=SentimentEnum.NEGATIVE if cat == CategoryEnum.COMPLAINT else SentimentEnum.POSITIVE if cat == CategoryEnum.SALES else SentimentEnum.NEUTRAL,
            priority=prio,
            human_escalation_required=escalation,
        )

    def classify(self, message: str) -> ClassificationResult:
        if not llm_client.is_live_gemini_available():
            res = self.heuristic_classify(message)
            res.reasoning = f"[OFFLINE MOCK] {res.reasoning}"
            return res

        prompt = f'Customer Message:\n"""{message}"""\n\nClassify according to policy rules:'
        try:
            completion = llm_client.get_completion(
                prompt=prompt,
                system_prompt=CLASSIFIER_SYSTEM_PROMPT,
                temperature=0.1,
            )
            if completion.get("is_mock"):
                res = self.heuristic_classify(message)
                res.reasoning = f"[OFFLINE MOCK] {res.reasoning}"
                return res

            cleaned = completion["text"].strip()
            if cleaned.startswith("```json"):
                cleaned = cleaned[7:]
            if cleaned.startswith("```"):
                cleaned = cleaned[3:]
            if cleaned.endswith("```"):
                cleaned = cleaned[:-3]
            data = json.loads(cleaned.strip())

            cat_str = data.get("category", "Other")
            if cat_str not in [e.value for e in CategoryEnum]:
                cat_str = "Other"

            sec_str = data.get("secondary_category")
            if sec_str and sec_str not in [e.value for e in CategoryEnum]:
                sec_str = None

            prio_str = data.get("priority", "Medium")
            if prio_str not in [e.value for e in PriorityEnum]:
                prio_str = "Medium"

            sent_str = data.get("sentiment", "Neutral")
            if sent_str not in [e.value for e in SentimentEnum]:
                sent_str = "Neutral"

            return ClassificationResult(
                category=CategoryEnum(cat_str),
                secondary_category=sec_str,
                confidence=float(data.get("confidence", 0.9)),
                summary=data.get("summary", message[:80]),
                reasoning=data.get("reasoning", "Classified by policy engine"),
                sentiment=SentimentEnum(sent_str),
                priority=PriorityEnum(prio_str),
                human_escalation_required=bool(data.get("human_escalation_required", False)),
            )
        except Exception as e:
            logger.warning(f"Classification parse error ({e}), using policy heuristic.")
            return self.heuristic_classify(message)


classifier_service = EnquiryClassifier()
